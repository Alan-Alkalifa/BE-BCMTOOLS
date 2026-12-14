"""Machine-to-machine endpoints for other apps (no session, a shared key instead)."""

from datetime import UTC, datetime

from flask import abort, jsonify, request

from ...errors import ValidationFailed
from ...services.auth import sites_users
from ...services.ra import emergency_places, sites_export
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


def _since() -> datetime | None:
    text = request.args.get("updated_since", "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationFailed({"updated_since": "Use an ISO date and time."}) from None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


@api_bp.get("/integrations/sites/emergency-places")
def integrations_sites_emergency_places():
    """The emergency places SPAPM's Sites app fills in (services/ra/emergency_places.py): the
    ones changed since `updated_since`, all without it, a page at a time (`cursor` is the
    `next_cursor` of the page before). The same key as the buildings: 404 while none is set,
    401 for a wrong one."""
    if not sites_export.sync_key():
        abort(404)
    if not sites_export.key_matches(request.headers.get("X-Sites-Sync-Key")):
        return jsonify(error="unauthorized", message="Send the Sites sync key."), 401
    since = _since()
    cursor = request.args.get("cursor", type=int) or 0
    limit = min(max(request.args.get("limit", type=int) or emergency_places.EXPORT_PAGE, 1), 2000)
    response = jsonify(emergency_places.export(since, max(cursor, 0), limit))
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.get("/integrations/sites/users")
def integrations_sites_users():
    """The users' HR fields SPAPM's Sites app keeps (services/auth/sites_users.py): the ones
    changed since `updated_since`, all without it, a page at a time (`cursor` is the
    `next_cursor` of the page before; `page_size` or `limit`, 500 by default). Never roles,
    passwords or sign-in data. The same key as the buildings: 404 while none is set, 401 for a
    wrong one."""
    if not sites_export.sync_key():
        abort(404)
    if not sites_export.key_matches(request.headers.get("X-Sites-Sync-Key")):
        return jsonify(error="unauthorized", message="Send the Sites sync key."), 401
    since = _since()
    cursor = request.args.get("cursor", type=int) or 0
    size = request.args.get("page_size", type=int) or request.args.get("limit", type=int)
    limit = min(max(size or sites_users.PAGE_SIZE, 1), sites_users.MAX_PAGE_SIZE)
    response = jsonify(sites_users.export(since, max(cursor, 0), limit))
    response.headers["Cache-Control"] = "no-store"
    return response
