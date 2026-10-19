from collections import Counter

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaCallTreeEntry,
    RaContact,
    RaLocation,
    RaOccupantUnit,
    RaRecoveryTeamMember,
    User,
)
from ...schemas.ra import (
    CallTreeEntryIn,
    ContactIn,
    LocationCreate,
    LocationUpdate,
    OccupantIn,
    RecoveryTeamMemberIn,
)

ADMIN_ROLE = "BCM.Admin"


class LocationInUse(Exception):
    """The location has assessments, so it can only be deactivated."""


def list_locations(q: str | None, active: bool | None) -> list[RaLocation]:
    query = db.select(RaLocation).order_by(RaLocation.name)
    if q:
        term = f"%{q}%"
        query = query.where(RaLocation.name.ilike(term) | RaLocation.address.ilike(term))
    if active is not None:
        query = query.where(RaLocation.is_active == active)
    return list(db.session.scalars(query))


def create(data: LocationCreate, user: User | None) -> RaLocation:
    _check_name(data.name)
    location = RaLocation(**data.model_dump(), created_by=user, updated_by=user)
    db.session.add(location)
    db.session.commit()
    return location


def update(location: RaLocation, data: LocationUpdate, user: User | None) -> RaLocation:
    if "name" in data.model_fields_set:
        _check_name(data.name, exclude_id=location.id)
    for field in data.model_fields_set:
        setattr(location, field, getattr(data, field))
    return _save(location, user)


def set_contacts(location: RaLocation, items: list[ContactIn], user: User | None):
    seq = Counter()
    rows = []
    for item in items:
        seq[item.kind] += 1
        rows.append(RaContact(seq=seq[item.kind], **item.model_dump()))
    location.contacts = rows
    return _save(location, user)


def set_occupants(location: RaLocation, items: list[OccupantIn], user: User | None):
    errors = {}
    for index, item in enumerate(items):
        for field in ("disabled_count", "pregnant_count"):
            value = getattr(item, field)
            if (
                value is not None
                and item.employee_count is not None
                and value > item.employee_count
            ):
                errors[f"occupants.{index}.{field}"] = (
                    "Cannot be more than the number of employees."
                )
    if errors:
        raise ValidationFailed(errors)
    location.occupants = [
        RaOccupantUnit(seq=index + 1, **item.model_dump()) for index, item in enumerate(items)
    ]
    return _save(location, user)


def set_recovery_team(location: RaLocation, items: list[RecoveryTeamMemberIn], user: User | None):
    location.recovery_team = [
        RaRecoveryTeamMember(seq=index + 1, **item.model_dump()) for index, item in enumerate(items)
    ]
    return _save(location, user)


def set_call_tree(location: RaLocation, items: list[CallTreeEntryIn], user: User | None):
    seq = Counter()
    rows = []
    for item in items:
        seq[item.level] += 1
        rows.append(RaCallTreeEntry(seq=seq[item.level], **item.model_dump()))
    location.call_tree = rows
    return _save(location, user)


def occupant_summary(location: RaLocation) -> dict:
    rows = location.occupants

    def total(field: str) -> int:
        return sum(getattr(row, field) or 0 for row in rows)

    return {
        "units": len(rows),
        "employees": total("employee_count"),
        "disabled": total("disabled_count"),
        "pregnant": total("pregnant_count"),
        "with_bcp": sum(row.has_bcp is True for row in rows),
        "with_alternate_site": sum(row.alternate_site is True for row in rows),
    }


def _save(location: RaLocation, user: User | None) -> RaLocation:
    location.updated_by = user
    db.session.commit()
    return location


def can_delete(location: RaLocation, entra_oid: str, roles: list[str]) -> bool:
    creator = location.created_by
    return ADMIN_ROLE in roles or (creator is not None and creator.entra_oid == entra_oid)


def delete(location: RaLocation) -> None:
    if location.assessments:
        raise LocationInUse
    db.session.delete(location)
    db.session.commit()


def _check_name(name: str, exclude_id: int | None = None) -> None:
    query = db.select(RaLocation.id).where(db.func.lower(RaLocation.name) == name.lower())
    if exclude_id is not None:
        query = query.where(RaLocation.id != exclude_id)
    if db.session.scalar(query) is not None:
        raise ValidationFailed({"name": "A location with this name already exists."})
