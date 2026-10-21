"""RA locations: head office buildings and branches, with their profile (contacts, occupants,
recovery team, call tree) and map pin."""

from flask import abort, jsonify, request

from ...auth import current_user, require_permission
from ...schemas.ra import (
    CallTreeIn,
    ContactsIn,
    LocationCreate,
    LocationUpdate,
    OccupantsIn,
    RecoveryTeamIn,
)
from ...services.ra import locations
from ...services.ra.access import ACCESS, EDIT, MANAGE
from .. import api_bp
from .common import body, can_delete, get_location, kind_arg, location_detail, location_summary


@api_bp.get("/ra/locations")
@require_permission(ACCESS)
def ra_list_locations():
    active = request.args.get("active")
    rows = locations.list_locations(
        kind=kind_arg(),
        q=request.args.get("q", "").strip() or None,
        active=None if active in (None, "") else active.lower() in ("1", "true", "yes"),
    )
    return jsonify(items=[location_summary(row) for row in rows])


@api_bp.post("/ra/locations")
@require_permission(EDIT)
def ra_create_location():
    location = locations.create(body(LocationCreate), current_user())
    return jsonify(location_detail(location)), 201


@api_bp.get("/ra/locations/<int:location_id>")
@require_permission(ACCESS)
def ra_get_location(location_id: int):
    return jsonify(location_detail(get_location(location_id)))


@api_bp.put("/ra/locations/<int:location_id>")
@require_permission(EDIT)
def ra_update_location(location_id: int):
    location = locations.update(get_location(location_id), body(LocationUpdate), current_user())
    return jsonify(location_detail(location))


@api_bp.put("/ra/locations/<int:location_id>/contacts")
@require_permission(EDIT)
def ra_set_location_contacts(location_id: int):
    location = get_location(location_id)
    data = body(ContactsIn)
    return jsonify(location_detail(locations.set_contacts(location, data.contacts, current_user())))


@api_bp.put("/ra/locations/<int:location_id>/occupants")
@require_permission(EDIT)
def ra_set_location_occupants(location_id: int):
    location = get_location(location_id)
    data = body(OccupantsIn)
    updated = locations.set_occupants(location, data.occupants, current_user())
    return jsonify(location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/recovery-team")
@require_permission(EDIT)
def ra_set_location_recovery_team(location_id: int):
    location = get_location(location_id)
    data = body(RecoveryTeamIn)
    updated = locations.set_recovery_team(location, data.members, current_user())
    return jsonify(location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/call-tree")
@require_permission(EDIT)
def ra_set_location_call_tree(location_id: int):
    location = get_location(location_id)
    data = body(CallTreeIn)
    updated = locations.set_call_tree(location, data.entries, current_user())
    return jsonify(location_detail(updated))


@api_bp.delete("/ra/locations/<int:location_id>")
@require_permission(EDIT, MANAGE)
def ra_delete_location(location_id: int):
    location = get_location(location_id)
    if not can_delete(location, locations):
        abort(403)
    try:
        locations.delete(location)
    except locations.LocationInUse:
        abort(409)
    return "", 204
