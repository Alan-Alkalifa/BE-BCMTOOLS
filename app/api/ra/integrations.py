"""Machine-to-machine endpoints for other apps (no session, a shared key instead)."""

from flask import abort, jsonify, request

from ...services.ra import sites_export
from .. import api_bp


@api_bp.get("/integrations/sites/buildings")
def integrations_sites_buildings():
    """The buildings and hazards SPAPM's Sites app keeps in sync (services/ra/sites_export.py),
    for the caller that sends SITES_SYNC_KEY as `X-Sites-Sync-Key`. 404 while no key is set,
    401 for a wrong key."""
    if not sites_export.sync_key():
        abort(404)
    if not sites_export.key_matches(request.headers.get("X-Sites-Sync-Key")):
        return jsonify(error="unauthorized", message="Send the Sites sync key."), 401
    response = jsonify(sites_export.snapshot())
    response.headers["Cache-Control"] = "no-store"
    return response
