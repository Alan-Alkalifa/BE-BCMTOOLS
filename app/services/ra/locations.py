import re
from collections import Counter
from datetime import UTC, datetime

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaCallTreeEntry,
    RaContact,
    RaLocation,
    RaLocationCounter,
    RaOccupantUnit,
    RaRecoveryTeamMember,
    User,
)
from ...models.ra import LOCATION_CODE_PREFIXES
from ...schemas.ra import (
    CallTreeEntryIn,
    ContactIn,
    LocationCreate,
    LocationUpdate,
    OccupantIn,
    RecoveryTeamMemberIn,
)
from ..common import blank
from . import activity, approvals, divisions, emergency_places, organization, regions
from .access import APPROVE, is_manager
from .formula import active_version


class LocationInUse(Exception):
    """The location has assessments, so it can only be deactivated."""


def location_query(
    kind: str | None,
    q: str | None = None,
    active: bool | None = None,
    region: str | None = None,
    approval: str | None = None,
    province: str | None = None,
    in_service: bool | None = None,
    assessable: bool | None = None,
):
    """Locations of one kind (None: head office buildings and branches together), not deleted.
    `approval`: pending (waiting for approval), rejected or approved. `in_service`: active and
    approved (True), or inactive, waiting for approval as a new building or rejected (False);
    `active` is the building's own switch only (the pickers)."""
    query = db.select(RaLocation).where(RaLocation.deleted_at.is_(None))
    if kind:
        query = query.where(RaLocation.kind == kind)
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaLocation.address.ilike(term)
            | RaLocation.region.ilike(term)
            | RaLocation.city.ilike(term)
            | RaLocation.province.ilike(term)
        )
    if active is not None:
        query = query.where(RaLocation.is_active == active)
    if region:
        query = query.where(RaLocation.region == region)
    if approval:
        query = query.where(RaLocation.approval_status == approval)
    if province:
        query = query.where(RaLocation.province == province)
    if in_service is not None:
        query = query.where(RaLocation.in_service if in_service else ~RaLocation.in_service)
    if assessable is not None:
        query = query.where(RaLocation.assessable if assessable else ~RaLocation.assessable)
    return query


# The Buildings register's sortable columns (`sort`), newest change first by default.
SORTS = ("updated_at", "name", "code", "kind", "province", "city", "district", "assessments")
DEFAULT_SORT = ("updated_at", "desc")


def _ordered(query, sort: str | None, direction: str | None):
    """`sort` one of SORTS, `direction` asc or desc; ties by name. Without a sort: by name."""
    if sort not in SORTS:
        return query.order_by(RaLocation.name, RaLocation.kind, RaLocation.id)
    if sort == "assessments":
        column = (
            db.select(db.func.count(RaAssessment.id))
            .where(RaAssessment.location_id == RaLocation.id)
            .scalar_subquery()
        )
    else:
        column = getattr(RaLocation, sort)
    first = column.desc() if direction == "desc" else column.asc()
    return query.order_by(first, RaLocation.name, RaLocation.id)


def list_locations(
    kind: str | None,
    q: str | None = None,
    active: bool | None = None,
    region: str | None = None,
    approval: str | None = None,
    province: str | None = None,
    in_service: bool | None = None,
    sort: str | None = None,
    direction: str | None = None,
    assessable: bool | None = None,
) -> list[RaLocation]:
    query = location_query(kind, q, active, region, approval, province, in_service, assessable)
    return list(db.session.scalars(_ordered(query, sort, direction)))


def page_locations(
    kind, q, active, region, approval, province, page: int, per_page: int,
    sort: str | None = None, direction: str | None = None, in_service: bool | None = None,
    assessable: bool | None = None,
):  # fmt: skip
    if sort not in SORTS:
        sort, direction = DEFAULT_SORT
    query = location_query(kind, q, active, region, approval, province, in_service, assessable)
    return db.paginate(
        _ordered(query, sort, direction),
        page=page,
        per_page=per_page,
        max_per_page=100,
        error_out=False,
    )


def provinces(kind: str | None) -> list[str]:
    """The provinces of the buildings (of a kind), for the Buildings filter."""
    query = (
        db.select(RaLocation.province)
        .where(RaLocation.province.is_not(None), RaLocation.deleted_at.is_(None))
        .distinct()
    )
    if kind:
        query = query.where(RaLocation.kind == kind)
    return sorted({value for value in db.session.scalars(query) if value and value.strip()})


def next_code(kind: str) -> str:
    """The next building ID of `kind`: HO-0001, HO-0002, … (BR-… for branches). A
    counter per kind keeps the last number given, so a deleted building's ID is never reused."""
    counter = db.session.scalars(
        db.select(RaLocationCounter).filter_by(kind=kind).with_for_update()
    ).first()
    if counter is None:
        counter = RaLocationCounter(kind=kind, last_number=0)
        db.session.add(counter)
    counter.last_number = (counter.last_number or 0) + 1
    return f"{LOCATION_CODE_PREFIXES[kind]}-{counter.last_number:04d}"


def create(
    data: LocationCreate,
    user: User | None,
    notify: bool = True,
    commit: bool = True,
    require_organization: bool = True,
) -> RaLocation:
    """`notify=False`: no email to the approvers (seeded dummy data, approved right away).
    `commit=False`: only flushed, and no email (the caller commits, then notifies).
    `require_organization=False`: a head office building brought in from a signed historical
    workbook, which names no Sub Directorate or Group (they are asked on its next save)."""
    _check_name(data.kind, data.name)
    _check_pin(data.latitude, data.longitude)
    location = RaLocation(**data.model_dump(), created_by=user, updated_by=user)
    _check_capacity(location)
    _check_hyspace(location)
    # A branch's region and area come from the region directory (regions.py).
    regions.apply(location, data.model_fields_set, required=True)
    organization.apply(location, data.model_fields_set)
    if require_organization:
        organization.require(location)
    location.code = next_code(data.kind)
    # A new building waits for someone else's approval (four-eyes).
    _request(location, "register", user)
    db.session.add(location)
    _audit(location, "ra.building_approval_requested", user)
    if not commit:
        db.session.flush()
        return location
    db.session.commit()
    if notify:
        approvals.building_requested(location)
    return location


# Each place name and the code that goes with it.
PLACE_CODES = {"province": "province_code", "city": "regency_code", "district": "district_code"}


def _stale_codes(location: RaLocation, data: LocationUpdate, fields: set[str]) -> list[str]:
    """The codes a change leaves wrong: a province, city or district renamed without its code
    (an import, an older client) no longer is the place the code names."""
    return [
        code
        for name, code in PLACE_CODES.items()
        if name in fields and code not in fields and getattr(data, name) != getattr(location, name)
    ]


FLOOR_WORD = "Lantai"
FLOOR_LIMIT = 32
_FLOOR_PREFIX = re.compile(rf"^{FLOOR_WORD}\s*", re.IGNORECASE)


def normalise_floor(value: str | None) -> str | None:
    """A Hyspace floor as it is stored: "Lantai 12". The text the user types is the floor ("12",
    "B1"); "Lantai", in any case and with or without a space ("lantai12"), is taken off the
    front and put back once. Empty stays empty (None)."""
    floor = _FLOOR_PREFIX.sub("", (value or "").strip(), count=1).strip()
    return f"{FLOOR_WORD} {floor}" if floor else None


def _check_capacity(location: RaLocation) -> None:
    """The on-site capacity and the evacuees it can receive are never empty: 0 until someone
    says (an older client sends null). The evacuees it can receive are never more than the
    on-site capacity, once that is set (above 0)."""
    if location.onsite_capacity is None:
        location.onsite_capacity = 0
    if location.evacuee_allowance is None:
        location.evacuee_allowance = 0
    allowance, capacity = location.evacuee_allowance, location.onsite_capacity
    if capacity and allowance > capacity:
        raise ValidationFailed(
            {"evacuee_allowance": f"Can't be more than the on-site capacity ({capacity})."}
        )


def _check_hyspace(location: RaLocation, floor_sent: bool = True) -> None:
    """With a Hyspace its floor and capacity are required; without one they are cleared. A floor
    that was sent is stored as "Lantai 12" (normalise_floor), at most 32 characters in all; one
    that was not (an update of other fields) is left as it was saved."""
    if not location.hyspace_available:
        location.hyspace_available = False
        location.hyspace_floor = location.hyspace_capacity = None
        return
    errors = {}
    if floor_sent:
        location.hyspace_floor = normalise_floor(location.hyspace_floor)
    if not (location.hyspace_floor or "").strip():
        errors["hyspace_floor"] = "Enter the Hyspace floor."
    elif len(location.hyspace_floor or "") > FLOOR_LIMIT:
        errors["hyspace_floor"] = f'At most {FLOOR_LIMIT} characters, "{FLOOR_WORD} " included.'
    if not location.hyspace_capacity:
        errors["hyspace_capacity"] = "Enter the Hyspace capacity, 1 or more."
    if errors:
        raise ValidationFailed(errors)


def update(location: RaLocation, data: LocationUpdate, user: User | None) -> RaLocation:
    if "name" in data.model_fields_set:
        _check_name(location.kind, data.name, exclude_id=location.id)
    pin = data.model_fields_set & {"latitude", "longitude"}
    if pin:
        if pin != {"latitude", "longitude"}:
            raise ValidationFailed({"latitude": "Send latitude and longitude together."})
        _check_pin(data.latitude, data.longitude)
    fields = set(data.model_fields_set)
    stale = _stale_codes(location, data, fields)
    org_before = (location.sub_directorate, location.directorate)
    before = {field: getattr(location, field) for field in fields}
    requested = False
    if (
        "is_active" in fields
        and data.is_active is False
        and location.is_active
        and location.approval_status == "approved"
    ):
        # Making an approved building inactive waits for approval; the rest saves now.
        fields.discard("is_active")
        if location.approval_action != "deactivate":
            _request(location, "deactivate", user)
            _audit(location, "ra.building_approval_requested", user)
            requested = True
    elif "is_active" in fields and data.is_active and location.approval_action == "deactivate":
        # Kept active: the deactivation request is withdrawn.
        _clear_request(location)
        _audit(location, "ra.building_approval_withdrawn", user, action="deactivate")
    for field in fields:
        setattr(location, field, getattr(data, field))
    for field in stale:
        setattr(location, field, None)
    _check_capacity(location)
    _check_hyspace(location, "hyspace_floor" in fields or "hyspace_available" in fields)
    regions.apply(location, fields, required=False)
    organization.apply(location, fields, org_before)
    # Only a request that gives them: a map pin or another single field still saves on a
    # building from before they were required.
    if fields & {"sub_directorate", "org_group"}:
        organization.require(location)
    after = {field: getattr(location, field) for field in before}
    if edited := activity.changed(before, after):
        activity.record("building_updated", user, location, fields=edited)
    saved = _save(location, user)
    if requested:
        approvals.building_requested(location)
    return saved


# --- Approval (four-eyes, like publishing an RA configuration version) ----------------------


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _request(location: RaLocation, action: str, user: User | None) -> None:
    location.approval_status = "pending"
    location.approval_action = action
    location.requested_by = user
    location.requested_at = _now()
    location.decided_by = None
    location.decided_at = None
    location.decision_note = None
    location.approval_reminders_sent = 0
    location.approval_reminded_at = None
    location.approval_escalated_at = None


def _audit(location: RaLocation, event: str, user: User | None, **extra) -> None:
    activity.record(
        event.removeprefix("ra."), user, location, action=location.approval_action, **extra
    )


def _clear_request(location: RaLocation) -> None:
    location.approval_status = "approved"
    location.approval_action = None
    location.requested_by = None
    location.requested_at = None


def is_registered(location: RaLocation) -> bool:
    """Approved as a building (a pending deactivation still counts): its RAs can be
    submitted for sign-off."""
    return location.approval_status == "approved" or location.approval_action == "deactivate"


def approval_actions(location: RaLocation, user: User | None, permissions) -> dict[str, bool]:
    """What the user can do with the building's approval."""
    pending = location.approval_status == "pending"
    own = user is not None and location.requested_by_id == user.id
    approver = APPROVE in (permissions or ())
    decide = pending and approver and (not own or may_decide_own(permissions))
    return {
        "approve": decide,
        "reject": decide,
        "withdraw": pending and location.approval_action == "deactivate" and (own or approver),
        "resubmit": location.approval_status == "rejected",
        # The user asked for it and someone else must decide (four-eyes).
        "own": pending and own and not decide,
    }


def may_decide_own(permissions) -> bool:
    """The Administrator and BCM admin (ra.manage) may approve or reject what they asked for
    themselves; anyone else needs a second person."""
    return is_manager(permissions)


def _check_decider(location: RaLocation, user: User | None, permissions) -> None:
    if location.approval_status != "pending":
        raise Conflict("This building is not waiting for approval.")
    own = user is not None and location.requested_by_id == user.id
    if own and not may_decide_own(permissions):
        raise Forbidden("This request requires approval by another user with approval rights.")


def approve(
    location: RaLocation, note: str | None, user: User | None, permissions=None
) -> RaLocation:
    _check_decider(location, user, permissions)
    _approved(location, note, user)
    return _save(location, user)


def _approved(location: RaLocation, note: str | None, user: User | None, **extra) -> None:
    _audit(location, "ra.building_approved", user, note=note, **extra)
    if location.approval_action == "deactivate":
        location.is_active = False
    location.approval_status = "approved"
    location.approval_action = None
    location.decided_by = user
    location.decided_at = _now()
    location.decision_note = note
    location.updated_by = user


def approve_by_signoff(location: RaLocation, user: User | None, note: str, **extra) -> bool:
    """The RA's building approver signed: a new building still waiting for approval is
    approved by that signature (and becomes active). The caller commits. Returns whether it
    was approved."""
    if location.approval_status != "pending" or location.approval_action == "deactivate":
        return False
    location.is_active = True
    _approved(location, note, user, **extra)
    return True


def reject(location: RaLocation, note: str, user: User | None, permissions=None) -> RaLocation:
    _check_decider(location, user, permissions)
    _audit(location, "ra.building_rejected", user, note=note)
    # A rejected deactivation leaves the building approved and active; a rejected new
    # building stays rejected until it is fixed and submitted again.
    location.approval_status = (
        "approved" if location.approval_action == "deactivate" else "rejected"
    )
    if location.approval_action == "deactivate":
        location.approval_action = None
    location.decided_by = user
    location.decided_at = _now()
    location.decision_note = note
    return _save(location, user)


def withdraw(location: RaLocation, user: User | None, permissions) -> RaLocation:
    """Keep the building active: who asked for the deactivation, or an approver."""
    if location.approval_status != "pending" or location.approval_action != "deactivate":
        raise Conflict("There is no deactivation request to withdraw.")
    if not approval_actions(location, user, permissions)["withdraw"]:
        raise Forbidden("Only who asked for it, or an approver, can withdraw this request.")
    _audit(location, "ra.building_approval_withdrawn", user)
    _clear_request(location)
    return _save(location, user)


def resubmit(location: RaLocation, user: User | None) -> RaLocation:
    if location.approval_status != "rejected":
        raise Conflict("Only a rejected building can be submitted again.")
    _request(location, "register", user)
    _audit(location, "ra.building_approval_requested", user, again=True)
    saved = _save(location, user)
    approvals.building_requested(location)
    return saved


def set_contacts(
    location: RaLocation, items: list[ContactIn], user: User | None, commit: bool = True
):
    errors = {}
    for index, item in enumerate(items):
        needed = ("group_name", "floor") if item.kind == "floor_warden" else ("address",)
        for field in needed:
            if blank(getattr(item, field)):
                errors[f"contacts.{index}.{field}"] = "Required."
    if errors:
        raise ValidationFailed(errors)
    places = _linked_texts(location, items)
    seq = Counter()
    rows = []
    for item in items:
        seq[item.kind] += 1
        values = item.model_dump()
        if not _still_the_place(values, places.get(values.get("osm_ref") or "")):
            values["osm_ref"] = None
        rows.append(RaContact(seq=seq[item.kind], **values))
    _profile(location, "contacts", rows, user)
    location.contacts = rows
    return _save(location, user, commit)


def _same_text(left: str | None, right: str | None) -> bool:
    """Equal once trimmed, ignoring case and repeated spaces."""
    return " ".join((left or "").split()).casefold() == " ".join((right or "").split()).casefold()


def _linked_texts(location: RaLocation, items: list[ContactIn]) -> dict[str, list[tuple[str, str]]]:
    """The names and addresses each linked place goes by: the place as the pickers show it, and
    the contact as it was saved with the link (so a place BCM corrects later doesn't unlink a
    contact nobody changed)."""
    refs = sorted({item.osm_ref for item in items if item.osm_ref})
    if not refs:
        return {}
    found: dict[str, list[tuple[str, str]]] = {ref: [] for ref in refs}
    for place in emergency_places.by_refs(refs):
        shown = emergency_places.shown(place)
        found[place.osm_ref].append((shown["name"], shown["address"]))
    for row in location.contacts:
        if row.osm_ref in found:
            found[row.osm_ref].append((row.name, row.address or ""))
    return found


def _still_the_place(values: dict, texts: list[tuple[str, str]] | None) -> bool:
    """A contact stays linked to its nearby place only while its name and address are the
    place's own (BCM, Dec 2026): changed by the user, it is their own contact and the place
    no longer counts as used. A phone number added to it keeps the link. A place that can't be
    looked up (not kept, never saved) keeps the link as sent."""
    if not values.get("osm_ref"):
        return False
    if not texts:
        return True
    return any(
        _same_text(values.get("name"), name) and _same_text(values.get("address"), address)
        for name, address in texts
    )


def set_occupants(
    location: RaLocation, items: list[OccupantIn], user: User | None, commit: bool = True
):
    errors = {}
    used = {row.division_id for row in location.occupants if row.division_id}
    # A unit saved before divisions had a directorate keeps its own until its division is
    # chosen again (the screen then sends the division's).
    kept = {
        (row.division_id, row.directorate)
        for row in location.occupants
        if row.division_id and row.directorate
    }
    live = active_version(location.kind)
    rows = []
    for index, item in enumerate(items):
        values = item.model_dump()
        if item.division_id is not None:
            # The unit is a division from the list: its name, directorate and MTD follow it.
            field = f"occupants.{index}.division_id"
            division = divisions.find(live, item.division_id)
            if division is None:
                errors[field] = "No such division. Pick one from the list."
            else:
                if not division.is_active and division.ref not in used:
                    errors[field] = "This division is no longer used. Pick another one."
                values["unit_name"], values["mtd"] = division.name, division.mtd
                values["legacy_division_id"] = divisions.legacy_id(division.ref)
                if division.directorate and (division.ref, item.directorate) not in kept:
                    values["directorate"] = division.directorate
        elif blank(item.unit_name):
            errors[f"occupants.{index}.unit_name"] = "Pick the division."
        rows.append(RaOccupantUnit(seq=index + 1, **values))
    if errors:
        raise ValidationFailed(errors)
    _profile(location, "occupants", rows, user)
    location.occupants = rows
    return _save(location, user, commit)


def _filled(values: dict) -> dict:
    """Blank optional texts are stored as NULL."""
    return {
        key: (None if isinstance(value, str) and not value else value)
        for key, value in values.items()
    }


def set_recovery_team(
    location: RaLocation, items: list[RecoveryTeamMemberIn], user: User | None, commit: bool = True
):
    _check_users(items, "members")
    rows = [
        RaRecoveryTeamMember(seq=index + 1, **_filled(item.model_dump()))
        for index, item in enumerate(items)
    ]
    _profile(location, "recovery_team", rows, user)
    location.recovery_team = rows
    return _save(location, user, commit)


def set_call_tree(
    location: RaLocation, items: list[CallTreeEntryIn], user: User | None, commit: bool = True
):
    _check_users(items, "entries")
    seq = Counter()
    rows = []
    for item in items:
        seq[item.level] += 1
        rows.append(RaCallTreeEntry(seq=seq[item.level], **_filled(item.model_dump())))
    _profile(location, "call_tree", rows, user)
    location.call_tree = rows
    return _save(location, user, commit)


def _check_users(items, name: str) -> None:
    """A row's `user_id` must be a BCM Tools user (422 on that row)."""
    asked = {item.user_id for item in items if item.user_id is not None}
    if not asked:
        return
    known = set(db.session.scalars(db.select(User.id).where(User.id.in_(asked))))
    errors = {
        f"{name}.{index}.user_id": "This user is no longer in BCM Tools. Pick them again."
        for index, item in enumerate(items)
        if item.user_id is not None and item.user_id not in known
    }
    if errors:
        raise ValidationFailed(errors)


PROFILE_FIELDS = {
    "contacts": ("kind", "name", "phone", "group_name", "floor", "address", "osm_ref"),
    "occupants": (
        "division_id", "floor", "directorate", "unit_name", "company", "employee_count",
        "shift_work", "shift_times", "mtd", "has_bcp", "alternate_site", "remarks",
    ),
    "recovery_team": ("team", "role", "name", "mobile", "home_phone", "user_id"),
    "call_tree": (
        "level", "caller", "contact_name", "division", "mobile", "home_phone", "user_id",
    ),
}  # fmt: skip


PROFILE_PARTS = ("contacts", "occupants", "recovery_team", "call_tree")


def profile_snapshot(location: RaLocation, when: datetime | None = None) -> dict:
    """The building's profile as plain data, kept on an RA at its final approval."""
    snapshot: dict = {"taken_at": (when or _now()).isoformat(timespec="seconds")}
    for part in PROFILE_PARTS:
        snapshot[part] = [
            {"seq": row.seq, **{field: getattr(row, field, None) for field in PROFILE_FIELDS[part]}}
            for row in getattr(location, part)
        ]
    return snapshot


def snapshot_rows(snapshot: dict | None, part: str) -> list | None:
    """A part of a kept profile as objects with the rows' attributes (None: nothing kept)."""
    if not snapshot or part not in snapshot:
        return None
    from types import SimpleNamespace

    fields = ("seq", *PROFILE_FIELDS[part])
    return [
        SimpleNamespace(**{field: row.get(field) for field in fields}) for row in snapshot[part]
    ]


def _rows(rows, part: str) -> list[tuple]:
    return [tuple(getattr(row, field, None) for field in PROFILE_FIELDS[part]) for row in rows]


def _profile(location: RaLocation, part: str, rows, user: User | None) -> None:
    """RA activity for a building profile section that changed: how many rows before and
    after (e.g. "Call tree saved: 4 → 5 contacts")."""
    old = list(getattr(location, part))
    if _rows(old, part) == _rows(rows, part):
        return
    activity.record(f"building_{part}_saved", user, location, rows=len(rows), before=len(old))


def occupant_summary(location: RaLocation) -> dict:
    rows = location.occupants

    def total(field: str) -> int:
        return sum(getattr(row, field) or 0 for row in rows)

    return {
        "units": len(rows),
        "employees": total("employee_count"),
        "with_bcp": sum(row.has_bcp is True for row in rows),
        "with_alternate_site": sum(row.alternate_site is True for row in rows),
    }


def _save(location: RaLocation, user: User | None, commit: bool = True) -> RaLocation:
    location.updated_by = user
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return location


def can_delete(location: RaLocation, user: User | None, permissions) -> bool:
    """Its creator, or a BCM admin of its side (ra.manage or ra_branch.manage). Only while it
    has no assessments."""
    if user is None:
        return False
    return is_manager(permissions, location.kind) or location.created_by_id == user.id


def delete(location: RaLocation, user: User | None = None) -> None:
    """Soft delete: the building is kept (with its ID, never reused) but hidden everywhere.
    One with assessments can only be made inactive."""
    if location.assessments:
        raise LocationInUse
    location.deleted_at = datetime.now(UTC).replace(tzinfo=None)
    location.deleted_by = user
    location.is_active = False
    activity.record("building_deleted", user, location, name=location.name)
    db.session.commit()


def _check_name(kind: str, name: str, exclude_id: int | None = None) -> None:
    query = db.select(RaLocation.id).where(
        RaLocation.kind == kind,
        db.func.lower(RaLocation.name) == name.lower(),
        RaLocation.deleted_at.is_(None),
    )
    if exclude_id is not None:
        query = query.where(RaLocation.id != exclude_id)
    if db.session.scalar(query) is not None:
        noun = "branch" if kind == "branch" else "building"
        raise ValidationFailed({"name": f"A {noun} with this name already exists."})


def _check_pin(latitude: float | None, longitude: float | None) -> None:
    if (latitude is None) != (longitude is None):
        field = "longitude" if longitude is None else "latitude"
        raise ValidationFailed({field: "Set both latitude and longitude, or neither."})
