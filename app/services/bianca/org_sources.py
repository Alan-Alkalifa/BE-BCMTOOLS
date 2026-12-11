"""Administration > Organization structure: the directory (LDAP) and HR data (D94, D97, D98).

The directory is the primary source of where each person works; the HR data is only compared
with it, because the directory can be late. Until the LDAP connection exists both arrive as an
export file with the HR columns (D98 Q14), of which only NIP, Emp Name, Directorate, Sub
Directorate and Group are read. Each upload keeps a copy per person (`OrgSourcePerson`); the
latest upload of a source is the one in use.

- **Where a person works** (`placements`): the directory's unit, or the HR unit when a BCM Admin
  chose "Use HR data" for them (`OrgUnitOverride`). That choice needs a reason and ends by itself
  once the directory shows the same unit.
- **Changes to review**: a directory upload compares where people work with the structure and
  proposes unit changes (`plan`), stored as `OrganizationDetected` rows that a person confirms
  or dismisses. The structure never changes by itself (D98 Q17).
- **Unit check**: the people the directory and the HR data place in different units (D97).

Spec: docs/dev-plan/specs/2026-12-10-struktur-organisasi-fase-2.md.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime

from werkzeug.exceptions import Conflict, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    OrganizationDetected,
    OrgSourcePerson,
    OrgSourceUpload,
    OrgUnitOverride,
    User,
)
from ..admin import audit
from ..auth.hr_import import read_table
from ..sanitize import clean_filename, clean_text
from ..scca.workdays import now_utc
from . import organization
from .organization import FIELDS, KEPT_FROM_IMPORTS, depth, key

SOURCES = ("directory", "hr")
MAX_PEOPLE = 20_000
# HR column → field read; every other column of the HR file is ignored here.
COLUMNS = {
    "nip": "nip",
    "emp name": "name",
    "directorate": "directorate",
    "sub directorate": "sub_directorate",
    "group": "org_group",
}
# More closings than this share of the available units stops the proposals (D98 Q20).
SAFEGUARD_PERCENT = 10

# (directorate, sub_directorate, org_group), "" for a level not named.
Path = tuple[str, ...]


def now() -> datetime:
    return now_utc()


# --- Reading a file -------------------------------------------------------------------------


def _header(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(clean_text(str(value)).split())


def _refuse(message: str):
    raise ValidationFailed({"file": message})


def parse(file_name: str, data: bytes) -> list[dict]:
    """[{nip, name, path}] of the file: one row per person, a NIP and a Directorate each."""
    table = [row for row in read_table(file_name, data) if any(_cell(cell) for cell in row)]
    if not table:
        _refuse("The file is empty.")
    header = [_header(cell) for cell in table[0]]
    if "nip" not in header or "directorate" not in header:
        _refuse("The file needs the HR columns, at least NIP and Directorate.")
    index = {field: header.index(name) for name, field in COLUMNS.items() if name in header}
    people: list[dict] = []
    seen: dict[str, int] = {}
    for line, row in enumerate(table[1:], start=2):
        values = {field: _cell(row[at]) if at < len(row) else "" for field, at in index.items()}
        nip, directorate = values.get("nip", "")[:64], values.get("directorate", "")[:255]
        if not nip or not directorate:
            continue  # not a person of the structure (an empty or a contractor's row)
        sub_directorate = values.get("sub_directorate", "")[:255]
        org_group = values.get("org_group", "")[:255]
        if org_group and not sub_directorate:
            _refuse(f"Line {line}: Group needs a Sub Directorate.")
        if nip.casefold() in seen:
            _refuse(f"Line {line}: NIP {nip} repeats line {seen[nip.casefold()]}.")
        seen[nip.casefold()] = line
        people.append(
            {
                "nip": nip,
                "name": values.get("name", "")[:255] or None,
                "path": (directorate, sub_directorate, org_group),
            }
        )
    if not people:
        _refuse("The file has no person with a NIP and a Directorate.")
    if len(people) > MAX_PEOPLE:
        _refuse(f"Upload at most {MAX_PEOPLE:,} people at a time.")
    return people


# --- The copies in use ----------------------------------------------------------------------


def latest(source: str) -> OrgSourceUpload | None:
    return db.session.scalar(
        db.select(OrgSourceUpload)
        .where(OrgSourceUpload.source == source)
        .order_by(OrgSourceUpload.id.desc())
        .limit(1)
    )


def people_of(upload: OrgSourceUpload | None) -> dict[str, tuple[Path, str | None]]:
    """{nip: (path, name)} of an upload; empty for none."""
    if upload is None:
        return {}
    rows = db.session.execute(
        db.select(
            OrgSourcePerson.nip,
            OrgSourcePerson.name,
            OrgSourcePerson.directorate,
            OrgSourcePerson.sub_directorate,
            OrgSourcePerson.org_group,
        ).where(OrgSourcePerson.upload_id == upload.id)
    )
    return {row[0]: ((row[2], row[3], row[4]), row[1]) for row in rows}


def active_overrides() -> dict[str, OrgUnitOverride]:
    rows = db.session.scalars(db.select(OrgUnitOverride).where(OrgUnitOverride.ended_at.is_(None)))
    return {row.nip: row for row in rows}


def _path(row) -> Path:
    return (row.directorate or "", row.sub_directorate or "", row.org_group or "")


def placements() -> dict[str, Path] | None:
    """{nip: the unit the app places the person in}; None before any directory upload."""
    upload = latest("directory")
    if upload is None:
        return None
    placed = {nip: path for nip, (path, _) in people_of(upload).items()}
    for nip, override in active_overrides().items():
        if nip in placed:
            placed[nip] = _path(override)
    return placed


def _profiles() -> dict[str, Path]:
    """{NIP: unit} from the users' profiles: where people were before the first directory."""
    rows = db.session.execute(
        db.select(User.employee_id, User.directorate, User.sub_directorate, User.org_group).where(
            User.is_active.is_(True), User.employee_id.is_not(None), User.directorate != ""
        )
    )
    return {row[0]: (row[1] or "", row[2] or "", row[3] or "") for row in rows}


# --- Proposed unit changes ------------------------------------------------------------------


def _cut(path: Path, size: int) -> Path:
    return (*path[:size], *("",) * (3 - size))


def plan(before: dict[str, Path], after: dict[str, Path], structure: dict[Path, str]) -> list[dict]:
    """The unit changes that would bring the structure (`{path: origin}` of its available
    units) in line with where people work now (`after`), knowing where they worked before
    (`before`). Pure: no database. Levels are compared from the Directorate down.

    - A unit with nobody in it now, more than half of whose people are now in one unit the
      structure does not have, was renamed (same parent) or moved there. The units under it
      take the new name, so they are compared under it.
    - A unit with nobody in it and no such successor is closed, unless a person or the BIA made
      it (`KEPT_FROM_IMPORTS`). The units under a closed unit are not listed.
    - A unit people work in that the structure does not have is new; only the deepest is listed,
      since making it makes its parents.
    """
    renames: dict[tuple, Path] = {}
    closed: set[tuple] = set()
    targets: set[tuple] = set()
    proposals: list[dict] = []

    def translate(path: Path) -> Path:
        result = path
        for size in range(1, depth(path) + 1):
            moved = renames.get(key(_cut(path, size)))
            if moved is not None:
                result = (*moved[:size], *result[size:])
        return result

    now_at: dict[int, Counter] = {size: Counter() for size in (1, 2, 3)}
    names: dict[tuple, Path] = {}
    for path in after.values():
        for size in range(1, depth(path) + 1):
            unit = _cut(path, size)
            now_at[size][key(unit)] += 1
            names.setdefault(key(unit), unit)

    for size in (1, 2, 3):
        units = sorted((p for p in structure if depth(p) == size), key=key)
        current = {key(translate(p)) for p in structure}
        for unit in units:
            if any(key(_cut(unit, above)) in closed for above in range(1, size)):
                continue
            moved_unit = translate(unit)
            if now_at[size][key(moved_unit)]:
                continue
            were_here = [
                nip
                for nip, path in before.items()
                if depth(path) >= size and key(_cut(path, size)) == key(unit)
            ]
            went = Counter(
                key(_cut(after[nip], size))
                for nip in were_here
                if nip in after and depth(after[nip]) >= size
            )
            successor = None
            if went:
                top, count = went.most_common(1)[0]
                if count * 2 > len(were_here) and top not in current and top not in targets:
                    successor = names[top]
                    renames[key(unit)] = successor
                    targets.add(top)
                    parent_same = key(_cut(moved_unit, size - 1)) == key(_cut(successor, size - 1))
                    proposals.append(
                        {
                            "kind": "rename" if size == 1 or parent_same else "move",
                            "level": FIELDS[size - 1],
                            "previous": moved_unit,
                            "current": successor,
                            "people_moved": count,
                            "people_total": len(were_here),
                        }
                    )
            if successor is None and structure[unit] not in KEPT_FROM_IMPORTS:
                closed.add(key(unit))
                proposals.append(
                    {
                        "kind": "closed",
                        "level": FIELDS[size - 1],
                        "previous": moved_unit,
                        "current": ("", "", ""),
                        "people_moved": 0,
                        "people_total": len(were_here),
                    }
                )

    current = {key(translate(p)) for p in structure}
    new = [
        names[k]
        for size in (1, 2, 3)
        for k in now_at[size]
        if k not in current and k not in targets
    ]
    for path in sorted(new, key=key):
        size = depth(path)
        if any(depth(other) > size and key(_cut(other, size)) == key(path) for other in new):
            continue  # making the deeper unit makes this one too
        proposals.append(
            {
                "kind": "new",
                "level": FIELDS[size - 1],
                "previous": ("", "", ""),
                "current": path,
                "people_moved": now_at[size][key(path)],
                "people_total": now_at[size][key(path)],
            }
        )
    return proposals


def _propose(upload: OrgSourceUpload, before: dict[str, Path], after: dict[str, Path]) -> int:
    """Replace the pending proposals of earlier directory uploads with this one's."""
    db.session.execute(
        db.delete(OrganizationDetected).where(
            OrganizationDetected.source_upload_id.is_not(None),
            OrganizationDetected.status == "pending",
        )
    )
    units = organization.available_units()
    proposals = plan(before, after, {path: row.origin for path, row in units.items()})
    closing = sum(1 for row in proposals if row["kind"] == "closed")
    if units and closing * 100 > len(units) * SAFEGUARD_PERCENT:
        upload.warning = (
            f"{closing} of {len(units)} units would close, more than {SAFEGUARD_PERCENT}%."
            " No changes were proposed: check the directory data."
        )
        return 0
    for row in proposals:
        db.session.add(
            OrganizationDetected(
                kind=row["kind"],
                level=row["level"],
                **{f"prev_{f}": v for f, v in zip(FIELDS, row["previous"], strict=True)},
                **dict(zip(FIELDS, row["current"], strict=True)),
                people_moved=row["people_moved"],
                people_total=row["people_total"],
                import_file=upload.file_name,
                source_upload_id=upload.id,
            )
        )
    return len(proposals)


def check_still_applies(row: OrganizationDetected) -> None:
    """409 when the structure changed since a directory proposal was made."""
    available = organization.available_keys()
    previous = tuple(getattr(row, f"prev_{field}") for field in FIELDS)
    current = tuple(getattr(row, field) for field in FIELDS)
    if row.kind != "new" and key(previous) not in available:
        raise Conflict(
            "The unit is no longer in the structure as proposed. Confirm the change of the unit"
            " above it first, or upload the directory data again."
        )
    if row.kind != "closed" and key(current) in available:
        raise Conflict("The structure already has this unit. Upload the directory data again.")


# --- Uploading ------------------------------------------------------------------------------


def _end(override: OrgUnitOverride, reason: str, actor: User | None) -> None:
    override.ended_at = now()
    override.ended_by_id = actor.id if actor else None
    override.end_reason = reason


def upload(source: str, file_name: str, data: bytes, actor: User | None) -> OrgSourceUpload:
    """Keep a new copy of the directory or HR data. Does not commit.

    A directory upload also ends the "Use HR data" choices the directory caught up with and
    proposes the unit changes."""
    if source not in SOURCES:
        raise NotFound("Unknown data source.")
    people = parse(file_name, data)
    previous = latest("directory")
    before = placements() if previous is not None else _profiles()
    row = OrgSourceUpload(
        source=source,
        file_name=clean_filename(file_name) or "upload",
        people=len(people),
        uploaded_by_id=actor.id if actor else None,
    )
    db.session.add(row)
    db.session.flush()
    db.session.execute(
        db.insert(OrgSourcePerson),
        [
            {
                "upload_id": row.id,
                "nip": person["nip"],
                "name": person["name"],
                **dict(zip(FIELDS, person["path"], strict=True)),
            }
            for person in people
        ],
    )
    proposed = 0
    ended = []
    if source == "directory":
        directory = {person["nip"]: person["path"] for person in people}
        for nip, override in active_overrides().items():
            if nip in directory and key(directory[nip]) == key(_path(override)):
                _end(override, "caught_up", actor)
                ended.append(nip)
                audit.record(
                    "admin.organization.hr_unit_ended",
                    actor,
                    target=override,
                    detail={"nip": nip, "reason": "The directory shows the same unit."},
                )
        db.session.flush()
        proposed = _propose(row, before or {}, placements() or {})
    db.session.flush()
    audit.record(
        "admin.organization.source_uploaded",
        actor,
        target=row,
        detail={
            "source": source,
            "file": row.file_name,
            "people": row.people,
            "proposed": proposed,
            "hr_choices_ended": len(ended),
            "warning": row.warning,
        },
    )
    return row


def _person(user_id: int | None) -> dict | None:
    user = db.session.get(User, user_id) if user_id else None
    return {"id": user.id, "name": user.display_name or user.username} if user else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def serialize_upload(row: OrgSourceUpload | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "source": row.source,
        "file_name": row.file_name,
        "people": row.people,
        "warning": row.warning,
        "uploaded_by": _person(row.uploaded_by_id),
        "uploaded_at": _iso(row.uploaded_at),
    }


def status() -> dict:
    """What the Data sources panel shows: the copy in use of each source."""
    pending = db.session.scalar(
        db.select(db.func.count()).where(
            OrganizationDetected.source_upload_id.is_not(None),
            OrganizationDetected.status == "pending",
        )
    )
    return {
        "directory": serialize_upload(latest("directory")),
        "hr": serialize_upload(latest("hr")),
        "proposals_pending": pending or 0,
        "hr_choices": len(active_overrides()),
    }


# --- Unit check -----------------------------------------------------------------------------


def _unit(path: Path) -> dict:
    return dict(zip(FIELDS, path, strict=True))


def _serialize_override(row: OrgUnitOverride | None) -> dict | None:
    if row is None:
        return None
    return {
        "unit": _unit(_path(row)),
        "reason": row.reason,
        "set_by": _person(row.set_by_id),
        "set_at": _iso(row.set_at),
    }


def differences() -> list[dict]:
    """One row per person both sources have, in different units (D97: only the unit)."""
    directory = people_of(latest("directory"))
    hr = people_of(latest("hr"))
    overrides = active_overrides()
    rows = []
    for nip, (path, name) in directory.items():
        if nip not in hr:
            continue
        hr_path, hr_name = hr[nip]
        if key(path) == key(hr_path):
            continue
        level = next(i for i in range(3) if key(path)[i] != key(hr_path)[i])
        override = overrides.get(nip)
        rows.append(
            {
                "nip": nip,
                "name": name or hr_name,
                "level": FIELDS[level],
                "directory": _unit(path),
                "hr": _unit(hr_path),
                "used": "hr" if override else "directory",
                "used_unit": _unit(_path(override) if override else path),
                "override": _serialize_override(override),
            }
        )
    return sorted(rows, key=lambda row: ((row["name"] or "").casefold(), row["nip"]))


def unit_check(filters: dict) -> dict:
    rows = differences()
    if filters.get("level") in FIELDS:
        rows = [row for row in rows if row["level"] == filters["level"]]
    if filters.get("using_hr"):
        rows = [row for row in rows if row["used"] == "hr"]
    term = (filters.get("q") or "").strip().casefold()
    if term:
        rows = [row for row in rows if term in f"{row['nip']} {row['name'] or ''}".casefold()]
    meta = {
        "directory": serialize_upload(latest("directory")),
        "hr": serialize_upload(latest("hr")),
    }
    if filters.get("view") == "unit":
        # Per unit the app places the people in now, as the Group summary of the Unit check.
        people: Counter = Counter()
        using_hr: Counter = Counter()
        for row in rows:
            unit = tuple(row["used_unit"][field] for field in FIELDS)
            people[unit] += 1
            using_hr[unit] += row["used"] == "hr"
        items = [
            {**_unit(unit), "people": people[unit], "using_hr": using_hr[unit]}
            for unit in sorted(people, key=key)
        ]
        return {"items": items, "total": len(items), **meta}
    return {"items": rows, "total": len(rows), **meta}


def _difference(nip: str) -> dict:
    row = next((row for row in differences() if row["nip"] == nip), None)
    if row is None:
        raise NotFound("The directory and the HR data place this person in the same unit.")
    return row


def use_hr(nip: str, reason: str, actor: User | None) -> dict:
    """Place the person in their HR unit instead of the directory's. Does not commit."""
    row = _difference(nip)
    if row["used"] == "hr":
        raise Conflict("The app already uses the HR data for this person.")
    reason = clean_text(reason or "").strip()
    if not reason:
        raise ValidationFailed({"reason": "Say why the HR data is right for this person."})
    override = OrgUnitOverride(
        nip=nip,
        **row["hr"],
        reason=reason,
        set_by_id=actor.id if actor else None,
    )
    db.session.add(override)
    db.session.flush()
    audit.record(
        "admin.organization.hr_unit_used",
        actor,
        target=override,
        detail={"nip": nip, "directory": row["directory"], "hr": row["hr"], "reason": reason},
    )
    return _difference(nip)


def stop_hr(nip: str, actor: User | None) -> dict:
    """Go back to the directory's unit for the person. Does not commit."""
    override = active_overrides().get(nip)
    if override is None:
        raise Conflict("The app already uses the directory for this person.")
    _end(override, "stopped", actor)
    db.session.flush()
    audit.record(
        "admin.organization.hr_unit_stopped",
        actor,
        target=override,
        detail={"nip": nip, "unit": _unit(_path(override))},
    )
    return next(
        (row for row in differences() if row["nip"] == nip), {"nip": nip, "used": "directory"}
    )
