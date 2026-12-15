"""The divisions (RA configuration > Divisions): the units that work in buildings, each with its
MTD band and critical rating. They belong to a configuration version of each module (RA HO and
RA Branch): added, changed and removed in the draft, and live once it is published.

A building's occupants pick a division of their module's active version (RaOccupantUnit.
division_id holds the division's `ref`, the same in every version). Its name and MTD follow the
division: publishing a version updates the units of the module's buildings.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaDivision,
    RaFormulaVersion,
    RaLocation,
    RaOccupantUnit,
    RaVersionDivision,
    User,
)
from ...schemas.ra import DivisionIn, DivisionUpdate
from .formula import active_version

# The old (unversioned) routes still answer reads; a change goes through a draft.
DRAFT_ONLY = "This setting is now changed in a draft version."


def of_version(version: RaFormulaVersion | None, active: bool | None = None) -> list:
    """The version's divisions by name; `active`: only those (not) in use."""
    if version is None:
        return []
    rows = sorted(version.divisions, key=lambda row: row.name.casefold())
    return [row for row in rows if active is None or row.is_active == active]


def list_divisions(kind: str = "head_office", active: bool | None = True) -> list:
    """The divisions of the module's active version."""
    return of_version(active_version(kind), active)


def find(version: RaFormulaVersion | None, ref: int | None) -> RaVersionDivision | None:
    if version is None or ref is None:
        return None
    return next((row for row in version.divisions if row.ref == ref), None)


def usage(kind: str) -> dict[int, int]:
    """How many units of the module's buildings use each division."""
    rows = db.session.execute(
        db.select(RaOccupantUnit.division_id, db.func.count())
        .join(RaLocation, RaOccupantUnit.location_id == RaLocation.id)
        .where(RaOccupantUnit.division_id.is_not(None), RaLocation.kind == kind)
        .group_by(RaOccupantUnit.division_id)
    ).all()
    return dict(rows)


def view(division: RaVersionDivision, used_by: int | None = None) -> dict:
    return {
        "id": division.ref,
        "name": division.name,
        "directorate": division.directorate,
        "mtd": division.mtd,
        "critical_rating": division.critical_rating,
        "is_active": division.is_active,
        **({"used_by": used_by} if used_by is not None else {}),
    }


def directorate_options() -> list[str]:
    """The directorates a division picks from: the user directory's, the list SCCA's access
    rules offer too."""
    names = db.session.scalars(
        db.select(User.directorate).where(User.directorate.is_not(None)).distinct()
    )
    return sorted({name.strip() for name in names if name and name.strip()}, key=str.casefold)


def views(version: RaFormulaVersion) -> list[dict]:
    used = usage(version.kind)
    return [view(row, used.get(row.ref, 0)) for row in of_version(version)]


def get(version: RaFormulaVersion, ref: int) -> RaVersionDivision:
    row = find(version, ref)
    if row is None:
        raise NotFound("No such division in this version.")
    return row


def _check_name(version: RaFormulaVersion, name: str, own: int | None = None) -> None:
    if any(row.name.casefold() == name.casefold() and row.ref != own for row in version.divisions):
        raise ValidationFailed({"name": "A division with this name already exists."})


def _next_ref() -> int:
    """A number no division of any version, nor of the old list, has."""
    highest = max(
        db.session.scalar(db.select(db.func.max(RaVersionDivision.ref))) or 0,
        db.session.scalar(db.select(db.func.max(RaDivision.id))) or 0,
    )
    return highest + 1


def ref_for(version: RaFormulaVersion, name: str) -> int:
    """The number of a new division: that of a division with this name in any version (RA and
    RA Branch share it) unless this version already uses it, else the next free one."""
    known = db.session.scalar(
        db.select(RaVersionDivision.ref)
        .where(db.func.lower(RaVersionDivision.name) == name.lower())
        .order_by(RaVersionDivision.ref)
        .limit(1)
    )
    if known is not None and find(version, known) is None:
        return known
    return _next_ref()


def add(version: RaFormulaVersion, data: DivisionIn) -> RaVersionDivision:
    """Add a division to a version (no draft check, audit or commit: the configuration service
    and the seeds do those)."""
    _check_name(version, data.name)
    row = RaVersionDivision(ref=ref_for(version, data.name), **data.model_dump())
    version.divisions.append(row)
    db.session.flush()
    return row


def change(version: RaFormulaVersion, ref: int, data: DivisionUpdate) -> dict:
    """Change a division of a version; returns what changed."""
    row = get(version, ref)
    changes = {}
    for field in data.model_fields_set:
        value = getattr(data, field)
        if value is None:
            continue
        if field == "name":
            _check_name(version, value, own=ref)
        if getattr(row, field) != value:
            changes[field] = {"from": getattr(row, field), "to": value}
            setattr(row, field, value)
    db.session.flush()
    return changes


def remove(version: RaFormulaVersion, ref: int) -> str:
    row = get(version, ref)
    if usage(version.kind).get(ref):
        raise Conflict("Buildings list this division, so it can only be made inactive.")
    name = row.name
    version.divisions.remove(row)
    db.session.flush()
    return name


def follow(version: RaFormulaVersion) -> None:
    """On publish: the units of the module's buildings take their division's name and MTD."""
    locations = db.select(RaLocation.id).where(RaLocation.kind == version.kind)
    for row in version.divisions:
        db.session.execute(
            db.update(RaOccupantUnit)
            .where(
                RaOccupantUnit.division_id == row.ref,
                RaOccupantUnit.location_id.in_(locations),
            )
            .values(unit_name=row.name, mtd=row.mtd)
        )


def legacy_id(ref: int | None) -> int | None:
    """`ref` when the old division table has it (what an older release reads)."""
    if ref is None or db.session.get(RaDivision, ref) is None:
        return None
    return ref
