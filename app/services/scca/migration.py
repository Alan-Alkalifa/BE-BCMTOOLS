"""Administration > SCCA migration: signed SCCA workbooks brought into BCM Tools in one run.

A run takes the workbooks (.xlsx, or .zip files of them) and an optional *manifest*: one sheet,
one row per workbook, with what a workbook doesn't say (application code, reason, the day it
was approved, renewal date, final or draft; for a workbook of an older form also the final
category, RTO and RPO). `plan` reads everything and says, per workbook, what will happen and
why, without saving. `run` saves the ready ones, each on its own (one failure doesn't stop the
others), oldest first, in three passes: applications, SCCAs, then the interdependency links
(their category, RTO, RPO and DR capacity come from each linked application's final SCCA, which
may be in the same run).

What a workbook becomes:
- **final** when it is complete (18 ratings with justifications, the required recovery blocks)
  and has an approved-on day: status Final with the tag Migrated, its sign-off steps holding
  the workbook's names and "Approved outside BCM Tools", the workbook attached. The application
  gets its category, RTO and RPO as from any final SCCA.
- **draft** otherwise (or when the manifest says draft), owned by the assessor when the name is
  one user, else by the administrator: it goes through approval in BCM Tools.
- **record** for a workbook of an older form (other questions): no ratings, the category, RTO
  and RPO of the manifest, the workbook attached.

Unlike the forms: old assessment dates are allowed, the reason and access scope rules aren't
applied, a value that can't be read is left out and listed, no emails are sent. A run can be
undone for `UNDO_DAYS` days while none of its SCCAs was changed, renewed or linked to.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Application,
    SccaAssessment,
    SccaAttachment,
    SccaInterdependency,
    SccaMigrationRun,
    SccaRecoveryValue,
    SccaSignoff,
    User,
)
from ...models.scca import CATEGORIES
from ...schemas.scca.assessment import AnswerIn, AssessmentCreate
from ..admin import applications, audit
from ..auth import users as user_directory
from . import approval, assessments, imports
from . import config as scca_config
from .calculator import missing_codes
from .formula import load_config

MAX_FILES = 200
UNDO_DAYS = 7
OUTSIDE = "Approved outside BCM Tools"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MANIFEST_SHEET = "Manifest"
MANIFEST_COLUMNS = (
    ("file", "File name", "Exactly as uploaded, e.g. SCCA_CC-Omni.xlsx"),
    ("application_code", "Application code", "Required unless the name matches one application"),
    ("application_name", "Application name", "Only to name a new application differently"),
    ("assessment_reason", "Reason", "New application / Annual review / System change"),
    ("assessment_date", "Assessment date", "Only when the workbook has none"),
    ("approved_on", "Approved on", "The day the last signer signed. Empty: imported as a draft"),
    ("due_date", "Renewal date", "Empty: the standard period after the assessment date"),
    ("status", "Status", "final or draft. Empty: final when complete and approved"),
    ("final_category", "Final category", "Older forms only: " + ", ".join(CATEGORIES)),
    ("rto", "RTO (hours)", "Older forms only"),
    ("rpo", "RPO", "Older forms only"),
)
REQUIRED_KINDS = approval.REQUIRED_RECOVERY_KINDS


@dataclass
class Item:
    """One workbook of a run: what it is, and what will happen to it."""

    file: str
    data: bytes = b""
    state: str = "ready"  # ready | blocked | skipped | unreadable
    outcome: str | None = None  # final | draft | record
    message: str | None = None
    reasons: list[str] = field(default_factory=list)  # why a draft and not final
    parsed: imports.Workbook | None = None
    review: dict | None = None
    manifest: dict = field(default_factory=dict)
    application: Application | None = None
    new_application: dict | None = None
    assessment_date: date | None = None
    approved_on: date | None = None
    due_date: date | None = None
    reason: str | None = None
    assessor: User | None = None
    assessor_name: str | None = None
    people: list[dict] = field(default_factory=list)
    record: dict = field(default_factory=dict)

    @property
    def category(self) -> str | None:
        result = (self.review or {}).get("result")
        return result["final_category"] if result else self.record.get("final_category")

    def view(self) -> dict:
        application = self.application
        return {
            "file": self.file,
            "state": self.state,
            "outcome": self.outcome,
            "message": self.message,
            "reasons": self.reasons,
            "application": (
                {
                    "id": application.id,
                    "application_code": application.application_code,
                    "application_name": application.application_name,
                    "new": False,
                }
                if application
                else ({**self.new_application, "id": None, "new": True})
                if self.new_application
                else None
            ),
            "assessment_date": _iso(self.assessment_date),
            "approved_on": _iso(self.approved_on),
            "due_date": _iso(self.due_date),
            "assessment_reason": self.reason,
            "assessor": {
                "name": self.assessor_name,
                "user": _person(self.assessor),
            },
            "people": self.people,
            "record": self.record or None,
            "category": self.category,
            "ratings": (self.review or {}).get("ratings"),
            "interdependencies": (self.review or {}).get("interdependencies", []),
            "problems": (self.review or {}).get("problems", []),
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
            "Only File name is always needed; fill the rest where the workbook doesn't say it.",
            "Dates: a date cell, or text like 16-Sep-2026.",
            "A workbook that isn't listed is still read, with the defaults.",
            "Reason, empty: New application for an application's first SCCA, then Annual review.",
            "Approved on, empty: the SCCA is imported as a draft and approved in BCM Tools.",
            "Older forms (other questions than the current SCCA Tools): give Final category,"
            " RTO and RPO; the SCCA is kept as a record with the workbook attached.",
        ),
        start=1,
    ):
        notes.cell(row=row, column=1, value=line)
    notes.column_dimensions["A"].width = 110
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def read_manifest(data: bytes | None, cfg) -> dict[str, dict]:
    """File name (lower case) -> the row's values. Unknown columns are ignored."""
    if not data:
        return {}
    book = imports.open_book(data)
    sheet = book[MANIFEST_SHEET] if MANIFEST_SHEET in book.sheetnames else book.worksheets[0]
    titles = {title.lower(): key for key, title, _hint in MANIFEST_COLUMNS}
    columns: dict[int, str] = {}
    for cell in sheet[1]:
        key = titles.get((imports._text(cell.value) or "").lower())
        if key:
            columns[cell.column] = key
    if "file" not in columns.values():
        raise ValidationFailed(
            {"manifest": 'This isn\'t the manifest: its first row needs a "File name" column.'}
        )
    hints = {hint for _key, _title, hint in MANIFEST_COLUMNS}
    rows: dict[str, dict] = {}
    for line in sheet.iter_rows(min_row=2):
        raw = {columns[cell.column]: cell.value for cell in line if cell.column in columns}
        name = imports._text(raw.get("file"))
        if not name or name in hints:
            continue
        row: dict = {"problems": []}
        for key in ("application_code", "application_name", "final_category"):
            row[key] = imports._text(raw.get(key))
        for key in ("assessment_date", "approved_on", "due_date"):
            row[key] = imports._date(raw.get(key))
            if row[key] is None and imports._text(raw.get(key)):
                row["problems"].append(f'Manifest: "{imports._text(raw.get(key))}" is not a date.')
        status = (imports._text(raw.get("status")) or "").lower()
        if status and status not in {"final", "draft"}:
            row["problems"].append('Manifest: Status is "final" or "draft".')
        row["status"] = status if status in {"final", "draft"} else None
        reason = imports._text(raw.get("assessment_reason"))
        found = imports._item(cfg, "assessment_reason", reason) if reason else None
        if reason and found is None:
            row["problems"].append(f'Manifest: "{reason}" is not a reason for assessment.')
        row["assessment_reason"] = found.code if found else None
        if row["final_category"]:
            category = next(
                (c for c in CATEGORIES if c.lower() == row["final_category"].lower()), None
            )
            if category is None:
                row["problems"].append(f'Manifest: "{row["final_category"]}" is not a category.')
            row["final_category"] = category
        for key, name_of_list in (("rto", "hours"), ("rpo", "rpo")):
            code, problem = imports._choice(cfg, name_of_list, raw.get(key))
            if problem:
                row["problems"].append(f"Manifest {key.upper()}: {problem}")
            row[key] = code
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
            {"files": f"{len(out)} workbooks: a run takes up to {MAX_FILES}. Split them."}
        )
    return out


def _one_user(name: str | None) -> User | None:
    """The single active user a workbook's name means (exact name or email), else nobody."""
    if not name:
        return None
    wanted = name.split(" - ")[-1].strip().lower()
    found = user_directory.search(wanted, limit=8)
    exact = [
        user
        for user in found
        if (user.display_name or "").strip().lower() == wanted or user.email.lower() == wanted
    ]
    return exact[0] if len(exact) == 1 else None


def _recovery_missing(parsed: imports.Workbook) -> list[str]:
    from ...models.scca import RECOVERY_KIND_FIELDS

    rows = {row["kind"]: row for row in parsed.recovery}
    missing = []
    for kind in REQUIRED_KINDS:
        if kind == "cimbn_standard":
            continue
        empty = [
            imports.RECOVERY_LABELS[name]
            for name in RECOVERY_KIND_FIELDS[kind]
            if rows.get(kind, {}).get(name) in (None, "")
        ]
        if empty:
            missing.append(f"{imports.KIND_LABELS[kind]}: {', '.join(empty)}")
    return missing


def plan(
    files: list[tuple[str, bytes]],
    manifest_data: bytes | None,
    actor: User | None,
    options: dict | None = None,
) -> list[Item]:
    """What a run would do with each workbook. Saves nothing."""
    from .formula import active_version

    options = options or {}
    version = active_version()
    cfg = scca_config.for_version(version)
    config = load_config(version)
    manifest = read_manifest(manifest_data, cfg)
    skip = {name.lower() for name in options.get("skip", [])}
    as_draft = {name.lower() for name in options.get("draft", [])}
    items: list[Item] = []
    seen_files: set[str] = set()
    # (application key, assessment date) already taken in this run.
    taken: set[tuple[str, date]] = set()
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
            parsed = imports.read_workbook(data, version)
        except ValidationFailed as error:
            item.state, item.message = "unreadable", next(iter(error.details.values()))
            continue
        # A signed workbook is a record: what can't be read is left out, not refused.
        for note in parsed.notes:
            if note.level == "error":
                note.level, note.message = "warning", f"Left out. {note.message}"
        item.parsed = parsed
        row = item.manifest
        blockers = list(row.get("problems", []))

        code = row.get("application_code") or parsed.application_code
        workbook_name = parsed.header.get("application_name")
        item.application = imports.match_application(workbook_name, code)
        if item.application is None:
            if code and (row.get("application_name") or workbook_name):
                item.new_application = {
                    "application_code": applications.normalise_code(code),
                    "application_name": row.get("application_name") or workbook_name,
                }
            else:
                blockers.append(
                    "No application: the name"
                    + (f' "{workbook_name}"' if workbook_name else "")
                    + " matches none (or several) in the application list. Give its "
                    "application code in the manifest."
                )
        item.assessment_date = parsed.header.get("assessment_date") or row.get("assessment_date")
        if item.assessment_date is None:
            blockers.append("No assessment date in the workbook: give it in the manifest.")
        elif item.assessment_date > assessments.local_today():
            blockers.append("The assessment date is in the future.")
        item.approved_on = row.get("approved_on")
        if item.approved_on and item.assessment_date and item.approved_on < item.assessment_date:
            blockers.append("Approved on is before the assessment date.")
        item.due_date = row.get("due_date") or parsed.due_date
        if item.due_date and item.assessment_date and item.due_date < item.assessment_date:
            blockers.append("The renewal date is before the assessment date.")
        item.reason = row.get("assessment_reason") or parsed.assessment_reason
        item.assessor_name = parsed.header.get("assessor") or parsed.header.get("application_owner")
        item.assessor = _one_user(item.assessor_name)

        if not parsed.layout_ok:
            item.outcome = "record"
            item.record = {
                "final_category": row.get("final_category"),
                "rto": row.get("rto"),
                "rpo": row.get("rpo"),
            }
            if not row.get("final_category"):
                blockers.append(
                    f"Not the {version.code} form ({parsed.layout_problem}) It can be kept as a "
                    "record: give its Final category (and RTO, RPO) in the manifest."
                )
            item.approved_on = item.approved_on or item.assessment_date
        else:
            item.review = imports.review(
                parsed,
                name,
                len(data),
                version,
                application=item.application,
                check_date=False,
                need_final_links=False,
            )
            ratings = {answer["code"]: answer["rating"] for answer in parsed.answers}
            missing = missing_codes(config, ratings)
            if missing:
                item.reasons.append(f"{len(missing)} of 18 questions not rated.")
            unjustified = [a["code"] for a in parsed.answers if not a["justification"]]
            if unjustified:
                item.reasons.append("Justification missing: " + ", ".join(unjustified) + ".")
            item.reasons += _recovery_missing(parsed)
            if item.approved_on is None:
                item.reasons.append("No approved-on day in the manifest.")
            if row.get("status") == "draft" or name.lower() in as_draft:
                item.reasons.insert(0, "Imported as a draft, as chosen.")
            item.outcome = "draft" if item.reasons else "final"
            item.people = [
                {
                    "box": signer.box,
                    "name": signer.name,
                    "designation": signer.designation,
                    "user": _person(_one_user(signer.name)),
                }
                for signer in parsed.signers
            ]

        if blockers:
            item.state, item.message = "blocked", " ".join(blockers)
            continue
        key = (
            f"id:{item.application.id}"
            if item.application
            else f"code:{item.new_application['application_code']}"
        )
        if (key, item.assessment_date) in taken:
            item.state = "skipped"
            item.message = "Another workbook of this run is the same application and date."
            continue
        existing = (
            db.session.scalars(
                db.select(SccaAssessment).where(
                    SccaAssessment.application_id == item.application.id,
                    SccaAssessment.assessment_date == item.assessment_date,
                )
            ).first()
            if item.application
            else None
        )
        if existing is not None:
            item.state = "skipped"
            item.message = f"Already in BCM Tools: {existing.ref_no}, same application and date."
            continue
        taken.add((key, item.assessment_date))
    return items


def summary(items: list[Item]) -> dict:
    ready = [item for item in items if item.state == "ready"]
    return {
        "items": [item.view() for item in items],
        "counts": {
            "total": len(items),
            "ready": len(ready),
            "final": sum(1 for item in ready if item.outcome == "final"),
            "draft": sum(1 for item in ready if item.outcome == "draft"),
            "record": sum(1 for item in ready if item.outcome == "record"),
            "blocked": sum(1 for item in items if item.state == "blocked"),
            "skipped": sum(1 for item in items if item.state == "skipped"),
            "unreadable": sum(1 for item in items if item.state == "unreadable"),
            "new_applications": len(
                {item.new_application["application_code"] for item in ready if item.new_application}
            ),
        },
        "limits": {"files": MAX_FILES, "megabytes": imports.MAX_BYTES // (1024 * 1024)},
    }


def report(items: list[Item]) -> bytes:
    """The review as a workbook, to share before anything is saved."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Dry run"
    titles = (
        "File",
        "Result",
        "Becomes",
        "Application",
        "New application",
        "Assessment date",
        "Approved on",
        "Category",
        "Ratings",
        "Why / what to fix",
    )
    for index, title in enumerate(titles, start=1):
        sheet.cell(row=1, column=index, value=title).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(index)].width = 22
    sheet.column_dimensions["J"].width = 90
    detail = book.create_sheet("Notes per workbook")
    for index, title in enumerate(("File", "Level", "Sheet", "Cell", "Note"), start=1):
        detail.cell(row=1, column=index, value=title).font = Font(bold=True)
    detail.column_dimensions["A"].width = 36
    detail.column_dimensions["E"].width = 110
    line = 2
    for row, item in enumerate(items, start=2):
        view = item.view()
        application = view["application"] or {}
        ratings = view["ratings"] or {}
        values = (
            item.file,
            item.state,
            item.outcome if item.state == "ready" else "",
            " ".join(
                part
                for part in (
                    application.get("application_code"),
                    application.get("application_name"),
                )
                if part
            ),
            "yes" if application.get("new") else "",
            view["assessment_date"],
            view["approved_on"],
            view["category"],
            f"{ratings.get('read')}/{ratings.get('total')}" if ratings else "",
            " ".join(part for part in (item.message, *item.reasons) if part),
        )
        for column, value in enumerate(values, start=1):
            sheet.cell(row=row, column=column, value=value)
        for problem in view["problems"]:
            for column, value in enumerate(
                (
                    item.file,
                    problem["level"],
                    problem["sheet"],
                    problem["cell"],
                    problem["message"],
                ),
                start=1,
            ):
                detail.cell(row=line, column=column, value=value)
            line += 1
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# --- the run ---------------------------------------------------------------------------------


def _moment(day: date) -> datetime:
    """Noon WIB of `day`, in UTC as the timestamps are stored."""
    return datetime.combine(day, time(5, 0))


def _ensure_application(item: Item, actor: User | None, cfg) -> tuple[Application, bool]:
    if item.application is not None:
        return item.application, False
    code = item.new_application["application_code"]
    existing = applications.by_code(code)
    if existing is not None:  # created earlier in this run
        return existing, False
    parsed = item.parsed
    application = Application(
        application_code=code,
        application_name=item.new_application["application_name"],
        description=parsed.header.get("application_description") if parsed else None,
        is_active=True,
        created_by=actor,
        updated_by=actor,
    )
    db.session.add(application)
    db.session.flush()
    audit.record(
        "application.created",
        actor,
        target=application,
        detail={"code": code, "name": application.application_name, "by": "scca_migration"},
    )
    return application, True


def _default_reason(application: Application, cfg) -> str:
    has_one = db.session.scalar(
        db.select(db.func.count(SccaAssessment.id)).where(
            SccaAssessment.application_id == application.id
        )
    )
    renewal = assessments.renewal_reason(cfg)
    return renewal if has_one and renewal else applications.NEW_APPLICATION


def _attach(assessment: SccaAssessment, item: Item, actor: User | None) -> None:
    attachment = SccaAttachment(
        purpose="migration_source",
        filename=item.file[-255:],
        content_type=XLSX,
        size=len(item.data),
        sha256=hashlib.sha256(item.data).hexdigest(),
        data=item.data,
        uploaded_by=actor,
        created_at=_now(),
    )
    attachment.assessment_id = assessment.id
    db.session.add(attachment)


def _finalise_outside(assessment: SccaAssessment, item: Item, actor: User | None, cfg) -> None:
    """Final as signed on paper: the steps hold the workbook's names (a user only when the
    name is exactly one), approved on the approved-on day; a step nobody signed is skipped."""
    when = _moment(item.approved_on)
    signed = {signer.box: signer for signer in (item.parsed.signers if item.parsed else [])}
    rows = {row.role: row for row in assessment.signoffs}
    for step in cfg.steps:
        row = rows.get(step.code)
        if row is None:
            row = SccaSignoff(role=step.code)
            assessment.signoffs.append(row)
        signer = signed.get(step.excel_box) if step.excel_box else None
        row.pending_since = None
        if signer is None:
            row.user, row.name, row.designation, row.sub_dir = None, None, None, None
            row.status, row.decided_at, row.decision_note = None, None, None
            row.skipped = True
            continue
        row.user = _one_user(signer.name)
        row.name, row.designation, row.sub_dir = signer.name, signer.designation, signer.sub_dir
        row.status, row.decided_at, row.decision_note = "approved", when, OUTSIDE
        row.skipped = False
    assessment.status = "final"
    assessment.pending_role = None
    assessment.submitted_at = assessment.finalised_at = when
    assessment.approved_outside_on = item.approved_on
    approval._event(assessment, "finalised", actor, note="Migrated from the signed workbook.")
    latest = applications.latest_final(assessment.application)
    if (
        latest is None
        or latest.id == assessment.id
        or ((latest.finalised_at or datetime.min) <= when)
    ):
        applications.apply_final(assessment, actor)


def _create(item: Item, run: SccaMigrationRun, actor: User | None, version, cfg) -> dict:
    application, created = _ensure_application(item, actor, cfg)
    parsed = item.parsed
    reason = item.reason or _default_reason(application, cfg)
    creator = item.assessor or actor
    fields = {
        "application_name": application.application_name,
        "application_code": application.application_code,
        "assessment_reason": reason,
        "assessment_date": item.assessment_date,
        "due_date": item.due_date,
    }
    answers, recovery = [], []
    if item.outcome != "record":
        fields.update(imports.header_values(parsed))
        fields.update(imports.override_values(parsed))
        answers = [AnswerIn(**row) for row in parsed.answers]
        recovery = imports.recovery_items(parsed)
    elif parsed is not None and parsed.header.get("application_description"):
        fields["application_description"] = parsed.header["application_description"]
    payload = AssessmentCreate(**fields, answers=answers, recovery_values=recovery)
    assessment = assessments.create(
        payload,
        version,
        creator,
        check_date=False,
        require_final_links=False,
        migrate_to=application,
        commit=False,
    )
    # The people as the workbook names them, when they aren't users of BCM Tools.
    if item.assessor is None and parsed is not None:
        assessment.application_owner = parsed.header.get("application_owner") or (
            assessment.application_owner
        )
        assessment.application_owner_user = None
        assessment.assessor = item.assessor_name or assessment.assessor
    if parsed is not None and parsed.header.get("it_support"):
        contributor = _one_user(parsed.header["it_support"])
        same = contributor is not None and creator is not None and contributor.id == creator.id
        if contributor is not None and not same and item.outcome == "draft":
            assessment.contributor = contributor
            assessment.it_support = assessments.person_label(contributor)
        else:
            assessment.it_support = parsed.header["it_support"]
    previous = applications.latest_final(application)
    if previous is not None and previous.id != assessment.id:
        if (previous.assessment_date or date.min) < item.assessment_date:
            assessment.renewal_of = previous
    assessment.migrated_at = _now()
    assessment.migration_run_id = run.id
    if item.outcome == "record":
        assessment.record_only = True
        assessment.final_category = item.record["final_category"]
        if item.record.get("rto") or item.record.get("rpo"):
            assessment.recovery_values.append(
                SccaRecoveryValue(kind="final", rto=item.record["rto"], rpo=item.record["rpo"])
            )
    if item.outcome in {"final", "record"}:
        _finalise_outside(assessment, item, actor, cfg)
    db.session.flush()
    _attach(assessment, item, actor)
    audit.record(
        "scca.migrated",
        actor,
        target=assessment,
        detail={
            "ref_no": assessment.ref_no,
            "file": item.file,
            "as": item.outcome,
            "application": application.application_code,
            "run": run.id,
        },
    )
    return {
        "file": item.file,
        "state": "imported",
        "outcome": item.outcome,
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "application_id": application.id,
        "application_code": application.application_code,
        "application_created": created,
        "category": assessment.final_category,
        "reasons": item.reasons,
    }


def start(actor: User | None) -> SccaMigrationRun:
    record = SccaMigrationRun(created_by=actor, created_at=_now(), result=[])
    db.session.add(record)
    db.session.commit()
    return record


def _open_run(record: SccaMigrationRun) -> None:
    if record.undone_at is not None or record.finished:
        raise ValidationFailed({"run": "This run is finished. Start a new one."})


def add(
    record: SccaMigrationRun,
    files: list[tuple[str, bytes]],
    manifest_data: bytes | None,
    actor: User | None,
    options: dict | None = None,
) -> list[dict]:
    """Save the ready workbooks of `files` into the run, oldest first, each on its own. The
    interdependency links wait for `finish`. Returns the rows added to the run's result."""
    from .formula import active_version

    _open_run(record)
    run_id = record.id
    items = plan(files, manifest_data, actor, options)
    version = active_version()
    cfg = scca_config.for_version(version)
    rows: list[dict] = []
    ready = sorted(
        (item for item in items if item.state == "ready"),
        key=lambda item: (item.assessment_date, item.file),
    )
    for item in ready:
        try:
            row = _create(item, record, actor, version, cfg)
            db.session.commit()
        except ValidationFailed as error:
            db.session.rollback()
            message = " ".join(f"{key}: {value}" for key, value in error.details.items())
            rows.append({"file": item.file, "state": "failed", "message": message})
            continue
        except Exception as error:  # noqa: BLE001 (one workbook must not stop the run)
            db.session.rollback()
            rows.append({"file": item.file, "state": "failed", "message": str(error)[:300]})
            continue
        if item.parsed is not None and item.parsed.interdependencies:
            row["pending_links"] = item.parsed.interdependencies
        rows.append(row)
    for item in items:
        if item.state != "ready":
            rows.append({"file": item.file, "state": item.state, "message": item.message})
    record = db.session.get(SccaMigrationRun, run_id)
    record.result = [*(record.result or []), *rows]
    db.session.commit()
    return rows


def finish(record: SccaMigrationRun, actor: User | None) -> SccaMigrationRun:
    """The links, last: each takes its category, RTO, RPO and DR capacity from the linked
    application's final SCCA, which may have come in with this run. Then the run's totals."""
    _open_run(record)
    run_id = record.id
    rows = [dict(row) for row in (record.result or [])]
    for row in rows:
        pending = row.pop("pending_links", None)
        if row["state"] != "imported" or not pending:
            continue
        assessment = db.session.get(SccaAssessment, row["id"])
        cfg = scca_config.for_assessment(assessment)
        try:
            links, view = imports.link_items(pending, assessment.application, cfg, need_final=False)
            assessments.set_interdependencies(assessment, links, actor, require_final=False)
            row["links"] = {
                "saved": len(links),
                "left_out": [
                    f"{link['name']}: {link['reason']}"
                    for link in view
                    if link["status"] != "ready"
                ],
                "without_final": [
                    link.system_name
                    for link in assessment.interdependencies
                    if not link.source_assessment_id
                ],
            }
        except ValidationFailed as error:
            db.session.rollback()
            row["links"] = {
                "saved": 0,
                "left_out": [f"{key}: {value}" for key, value in error.details.items()],
                "without_final": [],
            }
    for row in rows:
        if row["state"] == "imported":
            saved = db.session.get(SccaAssessment, row["id"])
            db.session.refresh(saved)
            row["stamp"] = saved.updated_at.isoformat() if saved.updated_at else None
            row["status"] = saved.status
    record = db.session.get(SccaMigrationRun, run_id)
    record.result = rows
    record.imported = sum(1 for row in rows if row["state"] == "imported")
    record.failed = sum(1 for row in rows if row["state"] == "failed")
    record.skipped = len(rows) - record.imported - record.failed
    record.finished = True
    audit.record(
        "scca.migration_run",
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
) -> SccaMigrationRun:
    """A whole run in one call: start, every workbook, finish."""
    record = start(actor)
    add(record, files, manifest_data, actor, options)
    return finish(db.session.get(SccaMigrationRun, record.id), actor)


# --- undo ------------------------------------------------------------------------------------


def undo_problems(record: SccaMigrationRun) -> list[str]:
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
        assessment = db.session.get(SccaAssessment, row["id"])
        if assessment is None:
            continue
        stamp = assessment.updated_at.isoformat() if assessment.updated_at else None
        if assessment.status != row.get("status") or stamp != row.get("stamp"):
            problems.append(f"{assessment.ref_no} was changed after the run.")
        renewal = db.session.scalars(
            db.select(SccaAssessment).where(
                SccaAssessment.renewal_of_id == assessment.id, SccaAssessment.id.not_in(ids)
            )
        ).first()
        if renewal is not None:
            problems.append(f"{assessment.ref_no} was renewed by {renewal.ref_no}.")
        linked = db.session.scalars(
            db.select(SccaInterdependency).where(
                SccaInterdependency.source_assessment_id == assessment.id,
                SccaInterdependency.assessment_id.not_in(ids),
            )
        ).first()
        if linked is not None:
            problems.append(f"{assessment.ref_no} gives its values to another SCCA's A3 row.")
    return problems


def undo(record: SccaMigrationRun, actor: User | None) -> SccaMigrationRun:
    problems = undo_problems(record)
    if problems:
        raise ValidationFailed({"run": " ".join(problems[:6])})
    rows = [row for row in (record.result or []) if row["state"] == "imported"]
    touched: dict[int, bool] = {}
    for row in rows:
        touched[row["application_id"]] = touched.get(row["application_id"], False) or bool(
            row.get("application_created")
        )
    for application_id in touched:
        application = db.session.get(Application, application_id)
        if application is not None:
            application.final_assessment = None
    db.session.flush()
    for row in rows:
        assessment = db.session.get(SccaAssessment, row["id"])
        if assessment is None:
            continue
        db.session.execute(
            db.update(SccaAssessment)
            .where(SccaAssessment.renewal_of_id == assessment.id)
            .values(renewal_of_id=None)
        )
        db.session.execute(
            db.update(SccaInterdependency)
            .where(SccaInterdependency.source_assessment_id == assessment.id)
            .values(source_assessment_id=None)
        )
        db.session.execute(
            db.delete(SccaAttachment).where(SccaAttachment.assessment_id == assessment.id)
        )
        db.session.delete(assessment)
    db.session.flush()
    for application_id, created in touched.items():
        application = db.session.get(Application, application_id)
        if application is None:
            continue
        latest = applications.latest_final(application)
        if latest is not None:
            applications.apply_final(latest, actor)
            continue
        remaining = db.session.scalar(
            db.select(db.func.count(SccaAssessment.id)).where(
                SccaAssessment.application_id == application.id
            )
        )
        if created and not remaining and not applications.in_use(application):
            db.session.delete(application)
        else:
            application.category = application.rto_hours = application.rpo = None
    record.undone_at, record.undone_by = _now(), actor
    audit.record("scca.migration_undone", actor, target=record, detail={"removed": len(rows)})
    db.session.commit()
    return record


def run_view(record: SccaMigrationRun) -> dict:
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
        "items": [
            {key: value for key, value in row.items() if key != "pending_links"}
            for row in (record.result or [])
        ],
    }
