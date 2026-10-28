"""The division list (RA configuration > Divisions): the units that work in buildings, each with
its MTD band and critical rating.

A building's occupants pick a division; its name and MTD follow the division, so renaming a
division or changing its MTD here updates every building it works in. Anyone who edits RA can
add a division while adding a unit to a building (its MTD and rating are set then, once); BCM
changes them later in RA configuration.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaDivision, RaOccupantUnit, User
from ...schemas.ra import DivisionIn, DivisionUpdate
from ..admin import audit


def list_divisions(active: bool | None = True) -> list[RaDivision]:
    query = db.select(RaDivision).order_by(RaDivision.name)
    if active is not None:
        query = query.where(RaDivision.is_active.is_(active))
    return list(db.session.scalars(query))


def usage() -> dict[int, int]:
    """How many building units use each division."""
    rows = db.session.execute(
        db.select(RaOccupantUnit.division_id, db.func.count())
        .where(RaOccupantUnit.division_id.is_not(None))
        .group_by(RaOccupantUnit.division_id)
    ).all()
    return dict(rows)


def view(division: RaDivision, used_by: int | None = None) -> dict:
    return {
        "id": division.id,
        "name": division.name,
        "mtd": division.mtd,
        "critical_rating": division.critical_rating,
        "is_active": division.is_active,
        **({"used_by": used_by} if used_by is not None else {}),
    }


def get(division_id: int) -> RaDivision:
    return db.get_or_404(RaDivision, division_id)


def _check_name(name: str, exclude_id: int | None = None) -> None:
    query = db.select(RaDivision.id).where(db.func.lower(RaDivision.name) == name.lower())
    if exclude_id is not None:
        query = query.where(RaDivision.id != exclude_id)
    if db.session.scalar(query) is not None:
        raise ValidationFailed({"name": "A division with this name already exists."})


def create(data: DivisionIn, actor: User | None) -> RaDivision:
    _check_name(data.name)
    division = RaDivision(**data.model_dump(), created_by=actor)
    db.session.add(division)
    db.session.flush()
    audit.record("ra.division_created", actor, target=division, detail=data.model_dump())
    db.session.commit()
    return division


def update(division: RaDivision, data: DivisionUpdate, actor: User | None) -> RaDivision:
    changes = {}
    for field in data.model_fields_set:
        value = getattr(data, field)
        if value is None:
            continue
        if field == "name":
            _check_name(value, exclude_id=division.id)
        if getattr(division, field) != value:
            changes[field] = {"from": getattr(division, field), "to": value}
            setattr(division, field, value)
    if changes:
        # The buildings' units follow their division.
        follow = {"name": "unit_name", "mtd": "mtd"}
        values = {follow[key]: getattr(division, key) for key in changes if key in follow}
        if values:
            db.session.execute(
                db.update(RaOccupantUnit)
                .where(RaOccupantUnit.division_id == division.id)
                .values(**values)
            )
        audit.record("ra.division_changed", actor, target=division, detail={"changes": changes})
    db.session.commit()
    return division


def delete(division: RaDivision, actor: User | None) -> None:
    if usage().get(division.id):
        raise Conflict("Buildings list this division, so it can only be made inactive.")
    audit.record("ra.division_deleted", actor, target=division, detail={"name": division.name})
    db.session.delete(division)
    db.session.commit()


def resolve(division_id: int, field: str) -> RaDivision:
    """The division a building unit picks; an unknown one is a validation error."""
    division = db.session.get(RaDivision, division_id)
    if division is None:
        raise ValidationFailed({field: "Unknown division."})
    return division
