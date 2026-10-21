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
from ..common import blank
from .access import is_manager


class LocationInUse(Exception):
    """The location has assessments, so it can only be deactivated."""


def list_locations(kind: str, q: str | None, active: bool | None) -> list[RaLocation]:
    query = db.select(RaLocation).where(RaLocation.kind == kind).order_by(RaLocation.name)
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.address.ilike(term)
            | RaLocation.region.ilike(term)
        )
    if active is not None:
        query = query.where(RaLocation.is_active == active)
    return list(db.session.scalars(query))


def create(data: LocationCreate, user: User | None) -> RaLocation:
    _check_name(data.kind, data.name)
    _check_region(data.kind, data.region)
    _check_pin(data.latitude, data.longitude)
    location = RaLocation(**data.model_dump(), created_by=user, updated_by=user)
    db.session.add(location)
    db.session.commit()
    return location


def update(location: RaLocation, data: LocationUpdate, user: User | None) -> RaLocation:
    if "name" in data.model_fields_set:
        _check_name(location.kind, data.name, exclude_id=location.id)
    if "region" in data.model_fields_set:
        _check_region(location.kind, data.region)
    pin = data.model_fields_set & {"latitude", "longitude"}
    if pin:
        if pin != {"latitude", "longitude"}:
            raise ValidationFailed({"latitude": "Send latitude and longitude together."})
        _check_pin(data.latitude, data.longitude)
    for field in data.model_fields_set:
        setattr(location, field, getattr(data, field))
    return _save(location, user)


def check_has_lcp(location: RaLocation) -> None:
    """The LCP sheets (occupants, recovery team, call tree) are only in the HO workbook."""
    if location.kind != "head_office":
        raise ValidationFailed({"location": "Branches have no LCP profile."})


def set_contacts(location: RaLocation, items: list[ContactIn], user: User | None):
    seq = Counter()
    rows = []
    for item in items:
        seq[item.kind] += 1
        rows.append(RaContact(seq=seq[item.kind], **item.model_dump()))
    location.contacts = rows
    return _save(location, user)


def set_occupants(location: RaLocation, items: list[OccupantIn], user: User | None):
    check_has_lcp(location)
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
    check_has_lcp(location)
    location.recovery_team = [
        RaRecoveryTeamMember(seq=index + 1, **item.model_dump()) for index, item in enumerate(items)
    ]
    return _save(location, user)


def set_call_tree(location: RaLocation, items: list[CallTreeEntryIn], user: User | None):
    check_has_lcp(location)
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


def can_delete(location: RaLocation, user: User | None, permissions) -> bool:
    """Its creator, or a BCM admin (ra.manage). Only while it has no assessments."""
    if user is None:
        return False
    return is_manager(permissions) or location.created_by_id == user.id


def delete(location: RaLocation) -> None:
    if location.assessments:
        raise LocationInUse
    db.session.delete(location)
    db.session.commit()


def _check_name(kind: str, name: str, exclude_id: int | None = None) -> None:
    query = db.select(RaLocation.id).where(
        RaLocation.kind == kind, db.func.lower(RaLocation.name) == name.lower()
    )
    if exclude_id is not None:
        query = query.where(RaLocation.id != exclude_id)
    if db.session.scalar(query) is not None:
        noun = "branch" if kind == "branch" else "location"
        raise ValidationFailed({"name": f"A {noun} with this name already exists."})


def _check_pin(latitude: float | None, longitude: float | None) -> None:
    if (latitude is None) != (longitude is None):
        field = "longitude" if longitude is None else "latitude"
        raise ValidationFailed({field: "Set both latitude and longitude, or neither."})


def _check_region(kind: str, region: str | None) -> None:
    # Section A of the branch workbook: Nama Region Cabang.
    if kind == "branch" and blank(region):
        raise ValidationFailed({"region": "Required."})
