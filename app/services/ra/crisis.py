"""Events on the location map.

An event is a hazard (H01-H33) happening at a point, normally a location's pin, with the
radius of the affected area. Every active, pinned location (head office building or branch)
inside the radius is affected; for each of them the event shows BCM's guidebook steps, the
location's own RA data for that hazard, its contacts and call tree, and the nearest places
outside the area to move to. Open events show on the map for everyone until they are closed;
every change is kept in the event history.

Each hazard is a disaster or an incident (`hazard_types`, a live setting), so an event is a
disaster or an incident by its hazard; each has its own menu (Monitoring, Manage, Approval).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from math import asin, cos, radians, sin, sqrt

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaCrisisEvent,
    RaCrisisUpdate,
    RaEarthquake,
    RaFormulaVersion,
    RaHazard,
    RaHazardType,
    RaLocation,
    RaRating,
    User,
)
from ...models.ra import ALTERNATE_COUNT, DISASTER_CATEGORY, KINDS
from ...schemas.ra import CrisisCreate, CrisisUpdate, HazardTypesIn
from ..admin import audit
from ..common import next_ref_no
from . import activity
from .access import APPROVE, is_manager
from .formula import active_version

EARTH_RADIUS_M = 6_371_008.8
LOCKED = "This {noun} is closed. Reopen it to change it."
PENDING = "This {noun} is waiting for approval. It can be closed once it is approved."
REJECTED = "This {noun} was rejected, so it can't be updated."
NOTE_REQUIRED = "Write the update: what is happening now, or why it changed."
# Each type has its own reference numbers: DS-2026-0001 for disasters, IC-2026-0001 for incidents.
REF_PREFIX = {"disaster": "DS", "incident": "IC"}


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle (straight-line) distance in metres (haversine)."""
    p1, p2 = radians(lat1), radians(lat2)
    dp, dl = p2 - p1, radians(lng2 - lng1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * asin(min(1.0, sqrt(a)))


def pin(row) -> tuple[float, float] | None:
    if row.latitude is None or row.longitude is None:
        return None
    return float(row.latitude), float(row.longitude)


def hazards() -> dict[str, RaHazard]:
    """The hazards by code, named as in the active head office workbook (the branch workbook
    uses the same codes with shorter names)."""
    found: dict[str, RaHazard] = {}
    for kind in reversed(KINDS):
        version = active_version(kind)
        if version is not None:
            found.update({hazard.code: hazard for hazard in version.hazards})
    return dict(sorted(found.items(), key=lambda item: item[1].no))


def default_type(hazard: RaHazard) -> str:
    return "disaster" if hazard.category.code == DISASTER_CATEGORY else "incident"


def hazard_types(known: dict[str, RaHazard] | None = None) -> dict[str, str]:
    """Each hazard's type, disaster or incident, by code: the setting, else a hazard in Natural
    disasters is a disaster and any other an incident."""
    known = known if known is not None else hazards()
    stored = dict(db.session.execute(db.select(RaHazardType.hazard_code, RaHazardType.type)).all())
    return {code: stored.get(code) or default_type(hazard) for code, hazard in known.items()}


def type_of(code: str, types: dict[str, str] | None = None) -> str:
    """A hazard code's type; a code no workbook knows is an incident."""
    return (types if types is not None else hazard_types()).get(code, "incident")


def noun(event: RaCrisisEvent, types: dict[str, str] | None = None) -> str:
    """ "disaster" or "incident", for messages and emails."""
    return type_of(event.hazard_code, types)


def _of_type(type_: str):
    """The condition for the events of `type_` (an unknown hazard code is an incident)."""
    disasters = [code for code, value in hazard_types().items() if value == "disaster"]
    column = RaCrisisEvent.hazard_code
    return column.in_(disasters) if type_ == "disaster" else column.not_in(disasters)


def set_hazard_types(data: HazardTypesIn, actor: User | None) -> dict[str, str]:
    """Administration > Sites configuration > Disaster or incident: the type of each hazard sent.
    Audited with what changed."""
    known = hazards()
    unknown = sorted(set(data.types) - set(known))
    if unknown:
        raise ValidationFailed({"types": f"Unknown hazard: {', '.join(unknown)}."})
    before = hazard_types(known)
    rows = {row.hazard_code: row for row in db.session.scalars(db.select(RaHazardType))}
    changed = {}
    for code, value in data.types.items():
        if before[code] != value:
            changed[code] = {"from": before[code], "to": value}
        row = rows.get(code)
        if row is None:
            db.session.add(RaHazardType(hazard_code=code, type=value, updated_by=actor))
        elif row.type != value:
            row.type, row.updated_by = value, actor
    if changed:
        audit.record("ra.hazard_types_updated", actor, detail={"changed": changed})
    db.session.commit()
    return hazard_types(known)


def version_hazard_types(version: RaFormulaVersion) -> dict[str, str]:
    """The type of each hazard of a configuration version (a draft's new hazards too): the
    setting, else its group's default."""
    stored = dict(db.session.execute(db.select(RaHazardType.hazard_code, RaHazardType.type)).all())
    return {
        hazard.code: stored.get(hazard.code) or default_type(hazard) for hazard in version.hazards
    }


def set_hazard_type(code: str, type_: str, actor: User | None) -> str:
    """RA configuration > Hazards: one hazard's type, disaster or incident, live (not part of a
    version, so it applies to the active version at once). The hazard may be new in a draft.
    Audited as the Sites configuration setting is (`ra.hazard_types_updated`)."""
    hazard = db.session.scalars(
        db.select(RaHazard).filter_by(code=code).order_by(RaHazard.id.desc())
    ).first()
    if hazard is None:
        raise ValidationFailed({"code": "This hazard isn't in any RA configuration version."})
    row = db.session.scalars(db.select(RaHazardType).filter_by(hazard_code=code)).first()
    before = (row.type if row else None) or default_type(hazard)
    if row is None:
        db.session.add(RaHazardType(hazard_code=code, type=type_, updated_by=actor))
    elif row.type != type_:
        row.type, row.updated_by = type_, actor
    if before != type_:
        audit.record(
            "ra.hazard_types_updated",
            actor,
            detail={"changed": {code: {"from": before, "to": type_}}},
        )
    db.session.commit()
    return type_


def hazard_types_updated() -> tuple[datetime | None, User | None]:
    """When the setting last changed, and by whom."""
    row = db.session.scalars(
        db.select(RaHazardType).order_by(RaHazardType.updated_at.desc(), RaHazardType.id.desc())
    ).first()
    return (row.updated_at, row.updated_by) if row else (None, None)


def hazard_label(code: str, known: dict[str, RaHazard] | None = None) -> str:
    hazard = (known if known is not None else hazards()).get(code)
    return hazard.short_name if hazard else code


def pinned_locations(include_inactive: bool = False) -> list[RaLocation]:
    """The pinned buildings and branches in service (active and approved): the ones an
    disaster or an earthquake can affect. `include_inactive`: every pinned one not deleted,
    for the building map (inactive, waiting for approval as new, or rejected)."""
    conditions = [] if include_inactive else [RaLocation.in_service]
    return list(
        db.session.scalars(
            db.select(RaLocation)
            .where(
                *conditions,
                RaLocation.deleted_at.is_(None),
                RaLocation.latitude.is_not(None),
                RaLocation.longitude.is_not(None),
            )
            .order_by(RaLocation.kind, RaLocation.name)
        )
    )


def list_events(
    status: str | None,
    q: str | None,
    page: int,
    per_page: int,
    type_: str | None = None,
    decided: bool = False,
):
    """`decided`: the ones approved or rejected (Approval > Decided), last decided first."""
    query = db.select(RaCrisisEvent).where(RaCrisisEvent.deleted_at.is_(None))
    if type_:
        query = query.where(_of_type(type_))
    if status:
        query = query.where(RaCrisisEvent.status == status)
    if decided:
        query = query.where(RaCrisisEvent.decided_at.is_not(None))
    if q:
        term = f"%{q}%"
        codes = [code for code, h in hazards().items() if q.lower() in h.short_name.lower()]
        query = query.outerjoin(RaCrisisEvent.location).where(
            RaCrisisEvent.ref_no.ilike(term)
            | RaCrisisEvent.description.ilike(term)
            | RaLocation.name.ilike(term)
            | RaCrisisEvent.hazard_code.in_(codes)
        )
    order = (RaCrisisEvent.decided_at.desc(),) if decided else ()
    query = query.order_by(*order, RaCrisisEvent.started_at.desc(), RaCrisisEvent.id.desc())
    return db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)


def open_events(type_: str | None = None) -> list[RaCrisisEvent]:
    """Open disasters and incidents and the ones waiting for approval (the map flags those)."""
    conditions = [_of_type(type_)] if type_ else []
    return list(
        db.session.scalars(
            db.select(RaCrisisEvent)
            .where(
                RaCrisisEvent.status.in_(("pending", "open")),
                RaCrisisEvent.deleted_at.is_(None),
                *conditions,
            )
            .order_by(RaCrisisEvent.started_at.desc(), RaCrisisEvent.id.desc())
        )
    )


def monitoring(type_: str, year: int, places: list[RaLocation] | None = None) -> dict:
    """Disaster (or Incident) > Monitoring: the events of `type_` started in `year` by status,
    month and hazard (every hazard of the type, with zeros), the places affected now by the
    open ones, and the years that have any."""
    known = hazards()
    types = hazard_types(known)
    rows = list(
        db.session.scalars(
            db.select(RaCrisisEvent).where(RaCrisisEvent.deleted_at.is_(None), _of_type(type_))
        )
    )
    in_year = [row for row in rows if row.started_at.year == year]
    statuses = ("pending", "open", "closed", "rejected")
    by_hazard = {
        code: dict.fromkeys(("total", *statuses), 0)
        for code, value in types.items()
        if value == type_
    }
    for row in in_year:
        counts = by_hazard.setdefault(row.hazard_code, dict.fromkeys(("total", *statuses), 0))
        counts["total"] += 1
        counts[row.status] += 1
    by_month = [0] * 12
    for row in in_year:
        by_month[row.started_at.month - 1] += 1
    places = places if places is not None else pinned_locations()
    affected_now = {
        item.location.id for row in rows if row.status == "open" for item in affected(row, places)
    }
    return {
        "type": type_,
        "year": year,
        "years": sorted({row.started_at.year for row in rows} | {year}, reverse=True),
        "counts": {
            "total": len(in_year),
            **{status: sum(row.status == status for row in in_year) for status in statuses},
            # Now, whenever they started.
            "open_now": sum(row.status == "open" for row in rows),
            "pending_now": sum(row.status == "pending" for row in rows),
        },
        "affected_now": len(affected_now),
        "by_month": by_month,
        "by_hazard": [
            {"code": code, **counts}
            for code, counts in sorted(
                by_hazard.items(), key=lambda item: known[item[0]].no if item[0] in known else 99
            )
        ],
    }


def _check_hazard(code: str) -> None:
    if code not in hazards():
        raise ValidationFailed({"hazard_code": "Choose one of the RA hazards."})


QUAKE_HAZARD = "A disaster from a BMKG earthquake is an earthquake. Its hazard can't be changed."


def _check_quake_hazard(code: str) -> None:
    """A disaster declared from a BMKG earthquake keeps the earthquake hazard."""
    from . import bmkg

    if code != bmkg.earthquake_hazard_code():
        raise ValidationFailed({"hazard_code": QUAKE_HAZARD})


def _resolve_point(event: RaCrisisEvent, data: CrisisUpdate, fields: set[str]) -> None:
    """Set the location and the point from what was sent."""
    if "location_id" in fields:
        location = None
        if data.location_id is not None:
            location = db.session.get(RaLocation, data.location_id)
            if location is None or location.deleted_at is not None:
                raise ValidationFailed({"location_id": "Choose a location."})
        event.location = location
    if data.latitude is not None:
        event.latitude = Decimal(str(round(data.latitude, 6)))
        event.longitude = Decimal(str(round(data.longitude, 6)))
    elif "location_id" in fields and event.location is not None:
        point = pin(event.location)
        if point is None:
            raise ValidationFailed(
                {
                    "location_id": "This location has no map pin. Pin it on its Map tab, or "
                    "enter the coordinates."
                }
            )
        event.latitude = Decimal(str(point[0]))
        event.longitude = Decimal(str(point[1]))
    if event.latitude is None:
        raise ValidationFailed({"location_id": "Choose a location or enter the coordinates."})


def _log(event: RaCrisisEvent, action: str, note: str | None, user: User | None) -> None:
    event.updates.append(RaCrisisUpdate(action=action, note=note, user=user, created_at=now()))


def _check_type(code: str, type_: str) -> None:
    if type_of(code) != type_:
        raise ValidationFailed({"hazard_code": f"Choose one of the {type_} hazards."})


def create(data: CrisisCreate, user: User | None) -> RaCrisisEvent:
    """`data.type` (declared from the Disaster or Incident menu): the hazard must be of it."""
    _check_hazard(data.hazard_code)
    if data.type is not None:
        _check_type(data.hazard_code, data.type)
    if data.earthquake_id is not None and db.session.get(RaEarthquake, data.earthquake_id) is None:
        raise ValidationFailed({"earthquake_id": "This earthquake is not in BCM Tools."})
    if data.earthquake_id is not None:
        _check_quake_hazard(data.hazard_code)
    fields = (data.model_fields_set - {"earthquake_id", "type"}) | {"location_id"}
    event = RaCrisisEvent(
        hazard_code=data.hazard_code,
        radius_m=data.radius_m,
        description=data.description,
        started_at=_naive(data.started_at) or now(),
        # Waits for someone else's approval (four-eyes) before it is open.
        status="pending",
        declared_by=user,
        updated_by=user,
        earthquake_id=data.earthquake_id,
    )
    with db.session.no_autoflush:
        _resolve_point(event, data, fields)
    started = event.started_at
    prefix = REF_PREFIX[type_of(event.hazard_code)]
    event.ref_no = next_ref_no(RaCrisisEvent.ref_no, f"{prefix}-{started.year}-")
    _log(event, "declared", data.note, user)
    db.session.add(event)
    activity.record(
        "incident_declared",
        user,
        event,
        radius_m=event.radius_m,
        earthquake_id=data.earthquake_id,
    )
    db.session.commit()
    from . import approvals

    approvals.incident_declared(event)
    return event


def _naive(value: datetime | None) -> datetime | None:
    """Stored in UTC without a time zone, like every other timestamp."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _km(metres: int) -> str:
    km = metres / 1000
    return f"{km:g} km".replace(".", ",")


def approval_actions(event: RaCrisisEvent, user: User | None, permissions) -> dict[str, bool]:
    pending = event.status == "pending"
    own = user is not None and event.declared_by_id == user.id
    approver = APPROVE in (permissions or ())
    decide = pending and approver and (not own or is_manager(permissions))
    return {
        "approve": decide,
        "reject": decide,
        # The user declared it and someone else must decide (four-eyes).
        "own": pending and own and not decide,
    }


def _check_decider(event: RaCrisisEvent, user: User | None, permissions) -> None:
    """The Administrator and BCM admin (ra.manage) may decide on a disaster they declared
    themselves; anyone else needs a second person."""
    if event.status != "pending":
        raise Conflict(f"This {noun(event)} is not waiting for approval.")
    if user is not None and event.declared_by_id == user.id and not is_manager(permissions):
        raise Forbidden("This request requires approval by another user with approval rights.")


def approve(
    event: RaCrisisEvent, note: str | None, user: User | None, permissions=None
) -> RaCrisisEvent:
    """The disaster is confirmed: it is open, and can be updated and closed."""
    _check_decider(event, user, permissions)
    event.status = "open"
    event.decided_by, event.decided_at, event.decision_note = user, now(), note
    event.updated_by = user
    _log(event, "approved", note, user)
    activity.record("incident_approved", user, event, note=note)
    db.session.commit()
    return event


def reject(event: RaCrisisEvent, note: str, user: User | None, permissions=None) -> RaCrisisEvent:
    """Declared by mistake or not confirmed: off the map, kept in the list with the reason."""
    _check_decider(event, user, permissions)
    event.status = "rejected"
    event.decided_by, event.decided_at, event.decision_note = user, now(), note
    event.updated_by = user
    _log(event, "rejected", note, user)
    activity.record("incident_rejected", user, event, note=note)
    db.session.commit()
    return event


def update(event: RaCrisisEvent, data: CrisisUpdate, user: User | None) -> RaCrisisEvent:
    """An update of an open disaster, or of one still waiting for approval (its approver then
    approves it as it stands): the hazard, place, radius, start or description, with the update
    itself (`note`, required: what is happening now, or why it changed), kept in the history
    with what changed. A closed disaster is reopened first; a rejected one stays as it was."""
    if event.status == "rejected":
        raise ValidationFailed({"status": REJECTED.format(noun=noun(event))})
    if event.status not in {"open", "pending"}:
        raise ValidationFailed({"status": LOCKED.format(noun=noun(event))})
    if not (data.note or "").strip():
        raise ValidationFailed({"note": NOTE_REQUIRED})
    fields = data.model_fields_set
    known = hazards()
    changes = []
    if "hazard_code" in fields and data.hazard_code != event.hazard_code:
        _check_hazard(data.hazard_code)
        if event.earthquake_id is not None:
            _check_quake_hazard(data.hazard_code)
        # A disaster stays a disaster, an incident an incident.
        _check_type(data.hazard_code, noun(event))
        changes.append(
            f"Hazard: {hazard_label(event.hazard_code, known)} → "
            f"{hazard_label(data.hazard_code, known)}"
        )
        event.hazard_code = data.hazard_code
    before = (event.location_id, event.latitude, event.longitude)
    with db.session.no_autoflush:
        _resolve_point(event, data, fields)
    if (event.location.id if event.location else None, event.latitude, event.longitude) != before:
        changes.append(f"Place: {event.location.name if event.location else 'map point'}")
    if "radius_m" in fields and data.radius_m != event.radius_m:
        changes.append(f"Radius: {_km(event.radius_m)} → {_km(data.radius_m)}")
        event.radius_m = data.radius_m
    if "started_at" in fields and _naive(data.started_at) != event.started_at:
        event.started_at = _naive(data.started_at)
        changes.append("Start time changed")
    if "description" in fields and data.description != event.description:
        event.description = data.description
        changes.append("Description changed")
    note = ". ".join([*changes, data.note.strip()])
    event.updated_by = user
    _log(event, "updated", note, user)
    activity.record(
        "incident_updated", user, event, changes=changes or None, note=data.note.strip()
    )
    db.session.commit()
    return event


def add_note(event: RaCrisisEvent, note: str, user: User | None) -> RaCrisisEvent:
    _log(event, "note", note, user)
    event.updated_by = user
    activity.record("incident_note_added", user, event, note=note)
    db.session.commit()
    return event


def close(event: RaCrisisEvent, note: str | None, user: User | None) -> RaCrisisEvent:
    if event.status == "pending":
        raise ValidationFailed({"status": PENDING.format(noun=noun(event))})
    if event.status != "open":
        raise ValidationFailed({"status": f"This {noun(event)} is already closed."})
    event.status = "closed"
    event.closed_at = now()
    event.closed_by = user
    event.closing_note = note
    event.updated_by = user
    _log(event, "closed", note, user)
    activity.record("incident_closed", user, event, note=note)
    db.session.commit()
    return event


def reopen(event: RaCrisisEvent, note: str | None, user: User | None) -> RaCrisisEvent:
    if event.status != "closed":
        raise ValidationFailed({"status": f"This {noun(event)} is open."})
    event.status = "open"
    event.closed_at = event.closed_by = event.closing_note = None
    event.updated_by = user
    _log(event, "reopened", note, user)
    activity.record("incident_reopened", user, event, note=note)
    db.session.commit()
    return event


def delete(event: RaCrisisEvent, user: User | None = None) -> None:
    """Soft delete, for a disaster declared by mistake: kept, but hidden everywhere."""
    event.deleted_at = datetime.now(UTC).replace(tzinfo=None)
    event.deleted_by = user
    activity.record("incident_deleted", user, event, status=event.status)
    db.session.commit()


@dataclass(frozen=True)
class Nearby:
    location: RaLocation
    distance_m: float


def affected(event: RaCrisisEvent, places: list[RaLocation] | None = None) -> list[Nearby]:
    """Active pinned locations within the radius, nearest first. The event's own location is
    always affected, even without a pin."""
    lat, lng = float(event.latitude), float(event.longitude)
    found = {}
    for location in places if places is not None else pinned_locations():
        point = pin(location)
        distance = distance_m(lat, lng, *point)
        if distance <= event.radius_m:
            found[location.id] = Nearby(location, distance)
    if event.location is not None and event.location.id not in found:
        point = pin(event.location)
        distance = distance_m(lat, lng, *point) if point else 0.0
        found[event.location.id] = Nearby(event.location, distance)
    return sorted(found.values(), key=lambda item: (item.distance_m, item.location.name))


def alternates(
    location: RaLocation, event: RaCrisisEvent, places: list[RaLocation]
) -> list[Nearby]:
    """The nearest active places outside the affected area, measured from `location`."""
    origin = pin(location) or (float(event.latitude), float(event.longitude))
    lat, lng = float(event.latitude), float(event.longitude)
    found = []
    for place in places:
        if place.id == location.id:
            continue
        point = pin(place)
        if distance_m(lat, lng, *point) <= event.radius_m:
            continue
        found.append(Nearby(place, distance_m(*origin, *point)))
    found.sort(key=lambda item: (item.distance_m, item.location.name))
    return found[:ALTERNATE_COUNT]


def latest_assessment(location: RaLocation) -> RaAssessment | None:
    """The latest approved assessment, else the latest one."""
    approved = [row for row in location.assessments if row.status == "approved"]
    return (approved or location.assessments or [None])[0]


def rating_for(assessment: RaAssessment, code: str) -> RaRating | None:
    return next((row for row in assessment.ratings if row.hazard.code == code), None)


def latest_levels(locations: list[RaLocation]) -> dict[int, RaAssessment]:
    """Each location's latest assessment, in one query (for the map)."""
    if not locations:
        return {}
    rows = db.session.scalars(
        db.select(RaAssessment)
        .where(RaAssessment.location_id.in_([row.id for row in locations]))
        .order_by(RaAssessment.period_year.desc(), RaAssessment.id.desc())
    )
    latest: dict[int, RaAssessment] = {}
    for row in rows:
        latest.setdefault(row.location_id, row)
    return latest
