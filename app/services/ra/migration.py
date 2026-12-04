"""Administration > RA migration: signed RA and RA Branch workbooks brought into BCM Tools in one
run, with the same mechanics as SCCA migration (`services/scca/migration.py`).

A run takes the workbooks (.xlsx, or .zip files of them, the HO and Cabang workbooks mixed) and
an optional *manifest*: one sheet, one row per workbook, with what a workbook doesn't say (the
building ID, a new building's address parts, the reason, the day it was approved, the renewal
date, final or draft, the LICOM). `plan` reads everything and says, per workbook, what will
happen and why, without saving. `add` saves the ready ones, each on its own (one failure doesn't
stop the others), oldest first, so a building's later RA renews its earlier one.

What a workbook becomes:
- **final** when every hazard is rated and it has an approved-on day (the manifest's, else the
  latest date in its sign-off boxes): status Approved, its sign-off steps holding the
  workbook's names and "Approved outside BCM Tools", the workbook attached, the profile it
  holds kept on the RA.
- **draft** otherwise (or when the manifest says draft), made by its LIC when the name is one
  user, else by the administrator: it goes through sign-off in BCM Tools.

The building is the one with the manifest's building ID, else the one of the workbook's name,
else a new one (approved at once, with the workbook's profile). An existing building's profile
is left as it is. Unlike the forms: old assessment dates are allowed, the reason and access
scope rules aren't applied, a value that can't be read is left out and listed, no emails are
sent. A run can be undone for `UNDO_DAYS` days while none of its RAs was changed or renewed and
none of its new buildings got another RA.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaAttachment,
    RaLocation,
    RaMigrationRun,
    RaRating,
    RaSignoff,
    User,
)
from ...models.ra import CUSTOM_DUE_REASON, FIRST_REASON, REASONS, REF_PREFIXES, RENEWAL_REASON
from ...schemas.ra import LocationCreate
from ..admin import audit
from ..auth import users as user_directory
from ..common import add_years, next_ref_no
from ..sanitize import clean_filename
from ..scca.workdays import local_today
from . import activity, assessments, imports, locations, regions, signoff, texts
from .formula import active_version

MAX_FILES = 200
UNDO_DAYS = 7
OUTSIDE = "Approved outside BCM Tools"
SOURCE = "migration_source"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MANIFEST_SHEET = "Manifest"
MANIFEST_COLUMNS = (
    ("file", "File name", "Exactly as uploaded, e.g. RA_Griya Niaga 2.xlsx"),
    ("building_code", "Building ID", "HO-0001 or BR-0001. Empty means the building of its name"),
    ("building_name", "Building name", "Only to name a new building differently"),
    ("province", "Province", "A new building only"),
    ("city", "City", "A new building only"),
    ("district", "District", "A new building only"),
    ("zip_code", "Zip code", "A new building only. Empty means the end of the address"),
    ("region", "Region", "A new branch only. Empty means the workbook's region"),
    ("area", "Area", "A new branch only, when its region has areas"),
    ("reason", "Reason", "New building, Annual review or Structural change"),
    ("assessment_date", "Assessment date", "Empty means the earliest sign-off date"),
    ("approved_on", "Approved on", "Empty means the latest sign-off date, else a draft"),
    ("due_date", "Renewal date", "Needed for a Structural change"),
    ("status", "Status", "final or draft. Empty means final when complete and approved"),
    ("licom", "LICOM email", "When the workbook's LICOM name matches no single user"),
)
NEW_BUILDING_FIELDS = ("province", "city", "district")


@dataclass
class Item:
    """One workbook of a run: what it is, and what will happen to it."""

    file: str
    data: bytes = b""
    state: str = "ready"  # ready | blocked | skipped | unreadable
    outcome: str | None = None  # final | draft
    message: str | None = None
    reasons: list[str] = field(default_factory=list)  # why a draft and not final
    parsed: imports.Workbook | None = None
    review: dict | None = None
    manifest: dict = field(default_factory=dict)
    location: RaLocation | None = None
    new_location: dict | None = None
    assessment_date: date | None = None
    approved_on: date | None = None
    due_date: date | None = None
    reason: str | None = None
    lic_user: User | None = None
    licom_user: User | None = None
    people: list[dict] = field(default_factory=list)

    @property
    def kind(self) -> str | None:
        return self.parsed.kind if self.parsed else None

    @property
    def building_key(self) -> str | None:
        if self.location is not None:
            return f"id:{self.location.id}"
        if self.new_location is not None:
            return f"new:{self.kind}:{self.new_location['name'].strip().lower()}"
        return None

    def view(self) -> dict:
        parsed, review = self.parsed, self.review or {}
        location = self.location
        if location is not None:
            building = {
                "id": location.id,
                "code": location.code,
                "name": location.name,
                "kind": location.kind,
                "new": False,
            }
        elif self.new_location is not None:
            building = {**self.new_location, "id": None, "code": None, "kind": self.kind}
            building["new"] = True
        else:
            building = None
        return {
            "file": self.file,
            "state": self.state,
            "outcome": self.outcome,
            "message": self.message,
            "reasons": self.reasons,
            "kind": self.kind,
            "kind_label": imports.KIND_LABELS.get(self.kind) if self.kind else None,
            "template": imports.TEMPLATES.get(self.kind) if self.kind else None,
            "building": building,
            "assessment_date": _iso(self.assessment_date),
            "approved_on": _iso(self.approved_on),
            "due_date": _iso(self.due_date),
            "period_year": self.assessment_date.year if self.assessment_date else None,
            "reason": self.reason,
            "lic": {
                "name": parsed.lic.name if parsed and parsed.lic else None,
                "user": _person(self.lic_user),
            },
            "licom": {
                "name": parsed.licom.name if parsed and parsed.licom else None,
                "user": _person(self.licom_user),
            },
            "people": self.people,
            "ratings": review.get("ratings")
            and {key: review["ratings"][key] for key in ("total", "rated", "counts")},
            "problems": review.get("warnings", []),
        }


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _person(user: User | None) -> dict | None:
    if user is None:
        return None
    return {"id": user.id, "display_name": user.display_name, "email": user.email}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --- the manifest ----------------------------------------------------------------------------


def manifest_template(files: list[str] = ()) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = MANIFEST_SHEET
    for index, (_key, title, hint) in enumerate(MANIFEST_COLUMNS, start=1):
        sheet.cell(row=1, column=index, value=title).font = Font(bold=True)
        sheet.cell(row=2, column=index, value=hint).font = Font(italic=True, color="666666")
        sheet.column_dimensions[get_column_letter(index)].width = max(18, len(title) + 4)
    for offset, name in enumerate(files):
        sheet.cell(row=3 + offset, column=1, value=name)
    sheet.freeze_panes = "A3"
    notes = book.create_sheet("How to fill")
    for row, line in enumerate(
        (
            "One row per workbook. Row 2 (the hints) is ignored.",
            "Only File name is always needed. Fill the rest where the workbook doesn't say it.",
            "Dates are a date cell, or text like 16-Sep-2026.",
            "A workbook that isn't listed is still read, with the defaults.",
            "The building is the one with the Building ID, else the one of the workbook's name,"
            " else a new one. A new building needs its Province, City and District.",
            "Reason, empty, means New building for a building's first RA, then Annual review.",
            "Approved on, empty, takes the latest date in the sign-off boxes. Without one the RA"
            " is imported as a draft and signed in BCM Tools.",
        ),
        start=1,
    ):
        notes.cell(row=row, column=1, value=line)
    notes.column_dimensions["A"].width = 110
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _cell_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return imports._date(imports._text(value))


def _reason_code(text: str | None) -> str | None:
    wanted = (text or "").strip().lower().replace("_", " ")
    return next(
        (
            code
            for code, label in REASONS.items()
            if wanted in (label.lower(), code.replace("_", " "))
        ),
        None,
    )


def read_manifest(data: bytes | None) -> dict[str, dict]:
    """File name (lower case) -> the row's values. Unknown columns are ignored."""
    if not data:
        return {}
    book = imports._open(data)
    sheet = book[MANIFEST_SHEET] if MANIFEST_SHEET in book.sheetnames else book.worksheets[0]
    titles = {title.lower(): key for key, title, _hint in MANIFEST_COLUMNS}
    columns: dict[int, str] = {}
    for cell in sheet[1]:
        key = titles.get((imports._text(cell.value) or "").lower())
        if key:
            columns[cell.column] = key
    if "file" not in columns.values():
        raise ValidationFailed(
            {"manifest": 'This isn\'t the manifest. Its first row needs a "File name" column.'}
        )
    hints = {hint for _key, _title, hint in MANIFEST_COLUMNS}
    rows: dict[str, dict] = {}
    for line in sheet.iter_rows(min_row=2):
        raw = {columns[cell.column]: cell.value for cell in line if cell.column in columns}
        name = imports._text(raw.get("file"))
        if not name or name in hints:
            continue
        row: dict = {"problems": []}
        for key in ("building_code", "building_name", "licom", *NEW_BUILDING_FIELDS):
            row[key] = imports._text(raw.get(key))
        for key in ("zip_code", "region", "area"):
            row[key] = imports._text(raw.get(key))
        for key in ("assessment_date", "approved_on", "due_date"):
            row[key] = _cell_date(raw.get(key))
            if row[key] is None and imports._text(raw.get(key)):
                row["problems"].append(
                    f'In the manifest, "{imports._text(raw.get(key))}" is not a date.'
                )
        status = (imports._text(raw.get("status")) or "").lower()
        if status and status not in {"final", "draft"}:
            row["problems"].append('In the manifest, Status is "final" or "draft".')
        row["status"] = status if status in {"final", "draft"} else None
        reason = imports._text(raw.get("reason"))
        row["reason"] = _reason_code(reason)
        if reason and row["reason"] is None:
            row["problems"].append(f'In the manifest, "{reason}" is not a reason for assessment.')
        rows[name.lower()] = row
    return rows


# --- reading the upload ----------------------------------------------------------------------


def expand(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """The workbooks of an upload: .xlsx files as they are, .zip files opened."""
    out: list[tuple[str, bytes]] = []
    for name, data in files:
        if name.lower().endswith(".zip") and zipfile.is_zipfile(io.BytesIO(data)):
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in archive.infolist():
                    base = member.filename.rsplit("/", 1)[-1]
                    if member.is_dir() or not base.lower().endswith(".xlsx"):
                        continue
                    if base.startswith(("~$", ".")) or member.file_size > imports.MAX_BYTES:
                        continue
                    out.append((base, archive.read(member)))
        else:
            out.append((name.replace("\\", "/").rsplit("/", 1)[-1], data))
    if not out:
        raise ValidationFailed({"files": "Choose the workbooks (.xlsx, or a .zip of them)."})
    if len(out) > MAX_FILES:
        raise ValidationFailed(
            {"files": f"{len(out)} workbooks. A run takes up to {MAX_FILES}, so split them."}
        )
    return out


def _one_user(name: str | None) -> User | None:
    """The single active user a workbook's name means (exact name or email), else nobody."""
    if not name:
        return None
    wanted = name.strip().lower()
    found = user_directory.search(wanted, limit=8)
    exact = [
        user
        for user in found
        if (user.display_name or "").strip().lower() == wanted or user.email.lower() == wanted
    ]
    return exact[0] if len(exact) == 1 else None


def _by_code(code: str) -> RaLocation | None:
    return db.session.scalars(
        db.select(RaLocation).where(
            db.func.upper(RaLocation.code) == code.strip().upper(),
            RaLocation.deleted_at.is_(None),
        )
    ).first()


def _new_location(item: Item, row: dict, blockers: list[str]) -> dict | None:
    parsed = item.parsed
    name = row.get("building_name") or parsed.name
    if not name:
        blockers.append("No building name in the workbook. Give it in the manifest.")
        return None
    values = {
        "name": name,
        "address": parsed.address,
        "province": row.get("province"),
        "city": row.get("city"),
        "district": row.get("district"),
        "zip_code": row.get("zip_code") or imports.postal_code(parsed.address),
    }
    missing = [key.replace("_", " ") for key in NEW_BUILDING_FIELDS if not values[key]]
    if not values["address"]:
        missing.insert(0, "address")
    if not values["zip_code"]:
        missing.append("zip code")
    if missing:
        blockers.append(
            f"{name} isn't in BCM Tools yet. A new building needs its {', '.join(missing)} in "
            "the manifest (or give its Building ID)."
        )
    if parsed.kind == "branch":
        values["region_description"] = parsed.region
        tree = {node["region"]: node for node in regions.tree()}
        region = row.get("region") or (imports.match_region(parsed.region) if tree else None)
        if tree:
            node = tree.get(region or "")
            if node is None:
                blockers.append(
                    "A new branch needs its Region from the region directory in the manifest."
                )
            else:
                areas = {area["area"] for area in node["areas"]}
                if areas and row.get("area") not in areas:
                    blockers.append(f"A new branch of {region} needs its Area in the manifest.")
        else:
            region = region or parsed.region
        values["region"] = region
        values["area"] = row.get("area")
    return values


def _signed_on(parsed: imports.Workbook) -> date | None:
    """The latest sign-off date, when every box with a name has a date."""
    named = [signer for signer in parsed.signers if signer.name]
    if not named or any(signer.signed_on is None for signer in named):
        return None
    return max(signer.signed_on for signer in named)


def _open_ra(location: RaLocation | None) -> RaAssessment | None:
    if location is None:
        return None
    return next((row for row in location.assessments if row.status != "approved"), None)


def plan(
    files: list[tuple[str, bytes]],
    manifest_data: bytes | None,
    actor: User | None,
    options: dict | None = None,
) -> list[Item]:
    """What a run would do with each workbook. Saves nothing."""
    options = options or {}
    manifest = read_manifest(manifest_data)
    skip = {name.lower() for name in options.get("skip", [])}
    as_draft = {name.lower() for name in options.get("draft", [])}
    items: list[Item] = []
    seen_files: set[str] = set()
    for name, data in expand(files):
        item = Item(file=name, data=data, manifest=manifest.get(name.lower(), {}))
        items.append(item)
        if name.lower() in seen_files:
            item.state, item.message = "skipped", "The same file name is in this upload twice."
            continue
        seen_files.add(name.lower())
        if name.lower() in skip:
            item.state, item.message = "skipped", "Left out of this run."
            continue
        try:
            parsed = imports.read_workbook(data)
            if active_version(parsed.kind) is None:
                raise ValidationFailed(
                    {"file": "RA configuration has no active version for this kind."}
                )
            review = imports.preview(data, name, actor)
        except ValidationFailed as error:
            item.state, item.message = "unreadable", next(iter(error.details.values()))
            continue
        item.parsed, item.review = parsed, review
        row = item.manifest
        blockers = list(row.get("problems", []))

        code = row.get("building_code")
        if code:
            found = _by_code(code)
            if found is None:
                blockers.append(f"No building has the ID {code}.")
            elif found.kind != parsed.kind:
                noun = imports.KIND_LABELS[parsed.kind].lower()
                blockers.append(f"{code} isn't a {noun}, and this is the {noun} workbook.")
            else:
                item.location = found
        else:
            item.location = imports.match_location(parsed.kind, parsed.name)
            if item.location is None:
                item.new_location = _new_location(item, row, blockers)
        if item.location is not None and not item.location.assessable:
            state = "rejected" if item.location.approval_status == "rejected" else "inactive"
            blockers.append(f"{item.location.name} ({item.location.code}) is {state}.")

        item.assessment_date = row.get("assessment_date") or parsed.assessment_date
        if item.assessment_date is None:
            blockers.append(
                "No date in the sign-off boxes. Give the assessment date in the manifest."
            )
        elif item.assessment_date > local_today():
            blockers.append("The assessment date is in the future.")
        item.approved_on = row.get("approved_on") or _signed_on(parsed)
        if item.approved_on and item.assessment_date and item.approved_on < item.assessment_date:
            blockers.append("Approved on is before the assessment date.")
        item.reason = row.get("reason")
        item.due_date = row.get("due_date")
        if item.assessment_date:
            if item.reason == CUSTOM_DUE_REASON:
                if item.due_date is None:
                    blockers.append("A Structural change needs its renewal date in the manifest.")
                elif not (
                    item.assessment_date <= item.due_date <= add_years(item.assessment_date, 1)
                ):
                    blockers.append(
                        "The renewal date is from the assessment date to one year after it."
                    )
            else:
                item.due_date = add_years(item.assessment_date, 1)

        item.lic_user = _one_user(parsed.lic.name if parsed.lic else None)
        licom_email = row.get("licom")
        if licom_email:
            item.licom_user = user_directory.get_by_username(licom_email)
            if item.licom_user is None:
                blockers.append(f"No BCM Tools user has the email {licom_email}.")
        else:
            item.licom_user = _one_user(parsed.licom.name if parsed.licom else None)
        item.people = [
            {
                "box": signer.box,
                "heading": signer.heading,
                "name": signer.name,
                "designation": signer.designation,
                "signed_on": _iso(signer.signed_on),
                "user": _person(_one_user(signer.name)),
            }
            for signer in parsed.signers
            if signer.name
        ]

        ratings = review["ratings"]
        if ratings["rated"] < ratings["total"]:
            item.reasons.append(f"{ratings['total'] - ratings['rated']} of {ratings['total']} "
                                "hazards not rated.")  # fmt: skip
        if item.approved_on is None:
            item.reasons.append("No approved-on day in the manifest or the sign-off boxes.")
        if row.get("status") == "draft" or name.lower() in as_draft:
            item.reasons.insert(0, "Imported as a draft, as chosen.")
        item.outcome = "draft" if item.reasons else "final"
        if item.outcome == "draft" and (open_ := _open_ra(item.location)) is not None:
            blockers.append(
                f"{item.location.name} already has an RA in progress ({open_.ref_no}). Import "
                "this workbook as final, or finish that RA first."
            )
        if blockers:
            item.state, item.message = "blocked", " ".join(blockers)
            continue
        if item.location is not None:
            year = item.assessment_date.year
            same = next(
                (
                    row
                    for row in item.location.assessments
                    if row.period_year == year
                    and (item.reason != CUSTOM_DUE_REASON or row.status != "approved")
                ),
                None,
            )
            if same is not None:
                item.state = "skipped"
                item.message = f"Already in BCM Tools as {same.ref_no}, same building and year."
    _settle_run(items)
    return items


def _settle_run(items: list[Item]) -> None:
    """Across the run, oldest first per building: a second workbook of the same building and
    year (or a second draft) is skipped, and an empty reason becomes New building for the
    building's first RA, Annual review after."""
    ready = sorted(
        (item for item in items if item.state == "ready"),
        key=lambda item: (item.assessment_date, item.file),
    )
    seen: dict[str, list[Item]] = {}
    for item in ready:
        earlier = seen.setdefault(item.building_key, [])
        clash = next(
            (
                other
                for other in earlier
                if other.assessment_date.year == item.assessment_date.year
                and item.reason != CUSTOM_DUE_REASON
            ),
            None,
        )
        if clash is not None:
            item.state = "skipped"
            item.message = f"Same building and year as {clash.file}."
            continue
        if item.outcome == "draft" and any(other.outcome == "draft" for other in earlier):
            item.state = "skipped"
            item.message = "Another workbook of this run is a draft of the same building."
            continue
        if item.reason is None:
            had = bool(earlier) or bool(item.location and item.location.assessments)
            item.reason = RENEWAL_REASON if had else FIRST_REASON
        earlier.append(item)


def summary(items: list[Item]) -> dict:
    ready = [item for item in items if item.state == "ready"]
    return {
        "items": [item.view() for item in items],
        "counts": {
            "total": len(items),
            "ready": len(ready),
            "final": sum(1 for item in ready if item.outcome == "final"),
            "draft": sum(1 for item in ready if item.outcome == "draft"),
            "blocked": sum(1 for item in items if item.state == "blocked"),
            "skipped": sum(1 for item in items if item.state == "skipped"),
            "unreadable": sum(1 for item in items if item.state == "unreadable"),
            "new_buildings": len({item.building_key for item in ready if item.new_location}),
        },
        "limits": {"files": MAX_FILES, "megabytes": imports.MAX_BYTES // (1024 * 1024)},
    }


# --- the run ---------------------------------------------------------------------------------


def _moment(day: date) -> datetime:
    """Noon WIB of `day`, in UTC as the timestamps are stored."""
    return datetime.combine(day, time(5, 0))


def _ensure_location(item: Item, actor: User | None) -> tuple[RaLocation, bool]:
    """The workbook's building, or a new one: approved at once (it is in use, its RA signed on
    paper), with the workbook's profile."""
    if item.location is not None:
        return item.location, False
    existing = imports.match_location(item.kind, item.new_location["name"])
    if existing is not None:  # created earlier in this run
        return existing, False
    body = {key: value for key, value in item.new_location.items() if value}
    try:
        create = LocationCreate.model_validate({"kind": item.kind, **body})
    except ValidationError as error:
        raise ValidationFailed(
            {f"location.{'.'.join(map(str, e['loc']))}": e["msg"] for e in error.errors()}
        ) from error
    location = locations.create(
        create, actor, notify=False, commit=False, require_organization=False
    )
    locations.approve_by_signoff(location, actor, "Migrated from the signed RA workbook.")
    profile = imports._profile_items(item.parsed)
    parts = locations.PROFILE_PARTS if item.parsed.has_lcp else ("contacts",)
    setters = {
        "contacts": locations.set_contacts,
        "occupants": locations.set_occupants,
        "recovery_team": locations.set_recovery_team,
        "call_tree": locations.set_call_tree,
    }
    for part in parts:
        if profile[part]:
            setters[part](location, profile[part], actor, commit=False)
    return location, True


def _snapshot(parsed: imports.Workbook, when: datetime) -> dict:
    """The profile the workbook holds, as an approved RA keeps it (`locations.profile_snapshot`
    shape)."""
    profile = imports._profile_items(parsed)
    snapshot: dict = {"taken_at": when.isoformat(timespec="seconds")}
    for part in locations.PROFILE_PARTS:
        counter: Counter = Counter()
        rows = []
        for item in profile[part] if (parsed.has_lcp or part == "contacts") else []:
            values = item.model_dump()
            group = values.get("kind") or values.get("level") or ""
            counter[group] += 1
            rows.append(
                {
                    "seq": counter[group],
                    **{name: values.get(name) for name in locations.PROFILE_FIELDS[part]},
                }
            )
        snapshot[part] = rows
    return snapshot


def _finalise_outside(assessment: RaAssessment, item: Item) -> None:
    """Approved as signed on paper: each step whose box the workbook signed holds that name (a
    user only when the name is exactly one), approved on the box's date (else the approved-on
    day). A step nobody signed has no signer, so it isn't in the signing order."""
    when = _moment(item.approved_on)
    signed = {signer.box: signer for signer in item.parsed.signers if signer.name}
    for step in texts.steps_when(assessment.formula_version, False):
        signer = signed.get(step.report_box) if step.report_box else None
        if signer is None:
            continue
        row = signoff.signoff(assessment, step.code)
        if row is None:
            row = RaSignoff(role=step.code)
            assessment.signoffs.append(row)
        user = _one_user(signer.name)
        row.signer = user
        row.name = signer.name
        row.designation = signer.designation
        day = signer.signed_on or item.approved_on
        row.signed_on = day
        row.approved_at = _moment(day)
        row.approved_by = user
        row.comment = OUTSIDE
    assessment.status = "approved"
    assessment.current_signoff_role = None
    assessment.submitted_at = assessment.approved_at = when
    assessment.approved_outside_on = item.approved_on
    assessment.profile_snapshot = _snapshot(item.parsed, when)


def _create(item: Item, run: RaMigrationRun, actor: User | None) -> dict:
    location, created = _ensure_location(item, actor)
    parsed = item.parsed
    version = active_version(item.kind)
    creator = item.lic_user or actor
    year = item.assessment_date.year
    assessment = RaAssessment(
        formula_version=version,
        status="draft",
        created_by=creator,
        updated_by=creator,
        period_year=year,
        assessment_date=item.assessment_date,
        due_date=item.due_date,
        reason=item.reason,
    )
    lic, licom = parsed.lic, parsed.licom
    final = item.outcome == "final"
    # A final RA keeps the people as the workbook names them; a draft is its creator's.
    lic_user = item.lic_user if final else creator
    assessment.lic_user = lic_user
    assessment.lic_name = (lic.name if final and lic and lic.name else None) or (
        (lic_user.display_name or lic_user.email) if lic_user else None
    )
    assessment.lic_phone = (lic.phone if lic else None) or (
        lic_user.mobile_phone if lic_user else None
    )
    assessment.licom_user = item.licom_user
    assessment.licom_name = (licom.name if licom and licom.name else None) or (
        (item.licom_user.display_name or item.licom_user.email) if item.licom_user else None
    )
    assessment.licom_phone = (licom.phone if licom else None) or (
        item.licom_user.mobile_phone if item.licom_user else None
    )
    assessment.ref_no = next_ref_no(RaAssessment.ref_no, f"{REF_PREFIXES[item.kind]}-{year}-")
    if item.reason == RENEWAL_REASON:
        finals = [
            row
            for row in location.assessments
            if row.status == "approved"
            and row.assessment_date
            and row.assessment_date < item.assessment_date
        ]
        assessment.renewal_of = max(
            finals, key=lambda row: (row.assessment_date, row.id), default=None
        )
    hazards = {hazard.code: hazard for hazard in version.hazards}
    for rating in imports.rating_items(parsed):
        row = RaRating(hazard=hazards[rating.code])
        for name in rating.model_fields_set - {"code"}:
            value = getattr(rating, name)
            stored = assessments.to_stored(value) if name in assessments.RATING_INPUTS else value
            setattr(row, name, stored)
        assessment.ratings.append(row)
    assessments.recompute(assessment)
    assessment.migrated_at = _now()
    assessment.migration_run_id = run.id
    with db.session.no_autoflush:
        assessment.location = location
        if final:
            _finalise_outside(assessment, item)
        else:
            signoff.prefill(assessment)
            signoff.follow_team(assessment)
    db.session.add(assessment)
    db.session.flush()
    db.session.add(
        RaAttachment(
            assessment_id=assessment.id,
            purpose=SOURCE,
            filename=clean_filename(item.file)[-255:],
            content_type=XLSX,
            size=len(item.data),
            sha256=hashlib.sha256(item.data).hexdigest(),
            data=item.data,
            uploaded_by=actor,
            created_at=_now(),
        )
    )
    activity.record(
        "migrated",
        actor,
        assessment,
        file=clean_filename(item.file),
        outcome=item.outcome,
        run=run.id,
        new_building=created or None,
    )
    return {
        "file": item.file,
        "state": "imported",
        "outcome": item.outcome,
        "id": assessment.id,
        "kind": item.kind,
        "ref_no": assessment.ref_no,
        "location_id": location.id,
        "location_code": location.code,
        "location_name": location.name,
        "location_created": created,
        "reasons": item.reasons,
    }


def start(actor: User | None) -> RaMigrationRun:
    record = RaMigrationRun(created_by=actor, created_at=_now(), result=[])
    db.session.add(record)
    db.session.commit()
    return record


def _open_run(record: RaMigrationRun) -> None:
    if record.undone_at is not None or record.finished:
        raise ValidationFailed({"run": "This run is finished. Start a new one."})


def add(
    record: RaMigrationRun,
    files: list[tuple[str, bytes]],
    manifest_data: bytes | None,
    actor: User | None,
    options: dict | None = None,
) -> list[dict]:
    """Save the ready workbooks of `files` into the run, oldest first, each on its own.
    Returns the rows added to the run's result."""
    _open_run(record)
    run_id = record.id
    items = plan(files, manifest_data, actor, options)
    rows: list[dict] = []
    ready = sorted(
        (item for item in items if item.state == "ready"),
        key=lambda item: (item.assessment_date, item.file),
    )
    for item in ready:
        try:
            row = _create(item, record, actor)
            db.session.commit()
        except ValidationFailed as error:
            db.session.rollback()
            message = " ".join(str(value) for value in error.details.values())
            rows.append({"file": item.file, "state": "failed", "message": message})
            continue
        except Exception as error:  # noqa: BLE001 (one workbook must not stop the run)
            db.session.rollback()
            rows.append({"file": item.file, "state": "failed", "message": str(error)[:300]})
            continue
        rows.append(row)
    for item in items:
        if item.state != "ready":
            rows.append({"file": item.file, "state": item.state, "message": item.message})
    record = db.session.get(RaMigrationRun, run_id)
    record.result = [*(record.result or []), *rows]
    db.session.commit()
    return rows


def finish(record: RaMigrationRun, actor: User | None) -> RaMigrationRun:
    """The run's totals, and a stamp per RA so undo can tell whether it was changed since."""
    _open_run(record)
    rows = [dict(row) for row in (record.result or [])]
    for row in rows:
        if row["state"] == "imported":
            saved = db.session.get(RaAssessment, row["id"])
            if saved is None:
                continue
            db.session.refresh(saved)
            row["stamp"] = saved.updated_at.isoformat() if saved.updated_at else None
            row["status"] = saved.status
    record.result = rows
    record.imported = sum(1 for row in rows if row["state"] == "imported")
    record.failed = sum(1 for row in rows if row["state"] == "failed")
    record.skipped = len(rows) - record.imported - record.failed
    record.finished = True
    audit.record(
        "ra.migration_run",
        actor,
        target=record,
        detail={"imported": record.imported, "skipped": record.skipped, "failed": record.failed},
    )
    db.session.commit()
    return record


def run(
    files: list[tuple[str, bytes]],
    manifest_data: bytes | None,
    actor: User | None,
    options: dict | None = None,
) -> RaMigrationRun:
    """A whole run in one call: start, every workbook, finish."""
    record = start(actor)
    add(record, files, manifest_data, actor, options)
    return finish(db.session.get(RaMigrationRun, record.id), actor)


# --- undo ------------------------------------------------------------------------------------


def undo_problems(record: RaMigrationRun) -> list[str]:
    if record.undone_at is not None:
        return ["This run was already undone."]
    if not record.finished:
        return []
    if record.created_at and _now() - record.created_at > timedelta(days=UNDO_DAYS):
        return [f"A run can be undone for {UNDO_DAYS} days."]
    rows = [row for row in (record.result or []) if row["state"] == "imported"]
    ids = {row["id"] for row in rows}
    problems = []
    for row in rows:
        assessment = db.session.get(RaAssessment, row["id"])
        if assessment is None:
            continue
        stamp = assessment.updated_at.isoformat() if assessment.updated_at else None
        if assessment.status != row.get("status") or stamp != row.get("stamp"):
            problems.append(f"{assessment.ref_no} was changed after the run.")
        renewal = db.session.scalars(
            db.select(RaAssessment).where(
                RaAssessment.renewal_of_id == assessment.id, RaAssessment.id.not_in(ids)
            )
        ).first()
        if renewal is not None:
            problems.append(f"{assessment.ref_no} was renewed by {renewal.ref_no}.")
    for location_id in {row["location_id"] for row in rows if row.get("location_created")}:
        other = db.session.scalars(
            db.select(RaAssessment).where(
                RaAssessment.location_id == location_id, RaAssessment.id.not_in(ids)
            )
        ).first()
        if other is not None:
            problems.append(f"{other.location.name} got another RA after the run ({other.ref_no}).")
    return problems


def undo(record: RaMigrationRun, actor: User | None) -> RaMigrationRun:
    problems = undo_problems(record)
    if problems:
        raise ValidationFailed({"run": " ".join(problems[:6])})
    rows = [row for row in (record.result or []) if row["state"] == "imported"]
    for row in rows:
        assessment = db.session.get(RaAssessment, row["id"])
        if assessment is None:
            continue
        db.session.execute(
            db.update(RaAssessment)
            .where(RaAssessment.renewal_of_id == assessment.id)
            .values(renewal_of_id=None)
        )
        db.session.execute(
            db.delete(RaAttachment).where(RaAttachment.assessment_id == assessment.id)
        )
        db.session.delete(assessment)
    db.session.flush()
    for location_id in {row["location_id"] for row in rows if row.get("location_created")}:
        location = db.session.get(RaLocation, location_id)
        if location is not None:
            db.session.delete(location)
    record.undone_at, record.undone_by = _now(), actor
    audit.record("ra.migration_undone", actor, target=record, detail={"removed": len(rows)})
    db.session.commit()
    return record


def run_view(record: RaMigrationRun) -> dict:
    return {
        "id": record.id,
        "created_at": record.created_at.isoformat() + "Z" if record.created_at else None,
        "created_by": _person(record.created_by),
        "imported": record.imported,
        "skipped": record.skipped,
        "failed": record.failed,
        "undone_at": record.undone_at.isoformat() + "Z" if record.undone_at else None,
        "undone_by": _person(record.undone_by),
        "finished": bool(record.finished),
        "can_undo": not undo_problems(record),
        "undo_until": (
            (record.created_at + timedelta(days=UNDO_DAYS)).isoformat() + "Z"
            if record.created_at
            else None
        ),
        "items": list(record.result or []),
    }
