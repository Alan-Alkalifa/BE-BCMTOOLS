"""The emergency places (hospitals, police stations, fire stations) of the RA review: a place's
shown values, and a BCM Administrator's correction of it (services/ra/emergency_places.py).

Reading the places of some contacts needs the location read permissions; correcting one needs
ra.manage or ra_branch.manage (BCM Admin by default): the API checks the permission, not the
role. A correction changes the place only: the RA and a building's contacts stay as they are."""

from flask import abort, jsonify, request

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...schemas.ra import EmergencyPlaceIn
from ...services.ra import emergency_places, nearby
from ...services.ra.access import LOCATION_READ
from .. import api_bp
from .common import body

CORRECT = ("ra.manage", "ra_branch.manage")
MAX_REFS = 50


def _place(place_id: int):
    row = emergency_places.get_place(place_id)
    if row is None:
        abort(404)
    return row


@api_bp.get("/ra/emergency-places")
@require_permission(*LOCATION_READ)
def ra_emergency_places_by_ref():
    """The places a building's contacts were picked from, by `osm_ref` (repeat the parameter, up
    to 50): what each shows now, so the form can offer "Update from place"."""
    refs = [ref.strip() for ref in request.args.getlist("osm_ref") if ref.strip()]
    if not refs:
        raise ValidationFailed({"osm_ref": "Give at least one place."})
    if len(refs) > MAX_REFS:
        raise ValidationFailed({"osm_ref": f"Give at most {MAX_REFS} places."})
    source = nearby.source_in_use()
    return jsonify(
        places=[emergency_places.view(row) for row in emergency_places.by_refs(refs)],
        # Who the places are credited to wherever they show (the review too).
        source=source,
        attribution=nearby.ATTRIBUTION[source],
    )


@api_bp.get("/ra/emergency-places/<int:place_id>")
@require_permission(*CORRECT)
def ra_emergency_place(place_id: int):
    return jsonify(emergency_places.view(_place(place_id)))


@api_bp.patch("/ra/emergency-places/<int:place_id>")
@require_permission(*CORRECT)
def ra_emergency_place_update(place_id: int):
    """Correct a place: its name, address, phone and notes, or hide it, mark it closed or
    restore it. Audited as ra.emergency_place_updated, with before and after."""
    row = _place(place_id)
    return jsonify(emergency_places.update_place(row, body(EmergencyPlaceIn), current_user()))
