"""The location map (every head office building and branch), events (disasters and
incidents, by their hazard's type) and the event playbook."""

from __future__ import annotations

from flask import abort, jsonify, request
from werkzeug.exceptions import Forbidden

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaCrisisEvent, RaHazard, RaLocation
from ...models.ra import (
    CALL_TREE_FIELDS,
    CRISIS_STATUSES,
    CRISIS_TYPES,
    KINDS,
    RECOVERY_TEAM_FIELDS,
)
from ...schemas.ra import (
    CrisisCloseIn,
    CrisisCreate,
    CrisisNoteIn,
    CrisisUpdate,
    DecisionIn,
    PlaybookIn,
    RejectIn,
)
from ...services.ra import (
    admin_config,
    air_quality,
    assessments,
    bmkg,
    crisis,
    firms,
    gdacs,
    gdelt,
    outbreaks,
    playbook,
    scope,
    waqi,
    weather,
)
from ...services.ra.access import (
    ANY_DECLARE,
    ANY_MANAGE,
    ANY_UPDATE,
    APPROVE,
    DECLARE,
    LOCATION_READ,
    UPDATE,
    is_manager,
)
from .. import api_bp
from .common import CONTACT_FIELDS, body, display_name, json_value, pick, year_args

PLACE_FIELDS = ("id", "code", "kind", "name", "region", "address", "latitude", "longitude")


def _hazard(code: str, known: dict[str, RaHazard]) -> dict:
    hazard = known.get(code)
    if hazard is None:
        return {"code": code, "no": None, "short_name": code, "name": code, "category": None}
    return {
        "code": hazard.code,
        "no": hazard.no,
        "short_name": hazard.short_name,
        "name": hazard.name,
        # The group's one name (the former English label is no longer shown).
        "category": {"code": hazard.category.code, "label": hazard.category.name},
    }


def _place(location: RaLocation) -> dict:
    return pick(location, PLACE_FIELDS)


def _approval(location: RaLocation) -> dict:
    """Where the place's four-eyes approval stands, for the map: a new building waiting
    (pending, register), a deactivation waiting (pending, deactivate), rejected or approved."""
    return {"status": location.approval_status, "action": location.approval_action}


def _latest(assessment) -> dict | None:
    if assessment is None:
        return None
    return {
        "id": assessment.id,
        **pick(assessment, ("ref_no", "period_year", "status", "highest_residual_level")),
        "can_open": _can_open(assessment),
    }


def _can_open(assessment) -> bool:
    """The user may open the RA (scope.can_view): a link, else plain text."""
    return scope.can_view(assessment, current_user(), current_permissions())


def _summary(event: RaCrisisEvent, known, places, types=None) -> dict:
    return {
        "id": event.id,
        "type": crisis.noun(event, types if types is not None else crisis.hazard_types(known)),
        **pick(
            event,
            (
                "ref_no",
                "hazard_code",
                "latitude",
                "longitude",
                "radius_m",
                "description",
                "started_at",
                "status",
                "closed_at",
            ),
        ),
        "hazard": _hazard(event.hazard_code, known),
        "location": pick(event.location, ("id", "code", "kind", "name"))
        if event.location
        else None,
        "affected_count": len(crisis.affected(event, places)),
        "declared_by": display_name(event.declared_by),
        "approval_can": crisis.approval_actions(event, current_user(), current_permissions()),
        "decided_by": display_name(event.decided_by),
        "decided_at": json_value(event.decided_at),
        "decision_note": event.decision_note,
        "earthquake": _quake_ref(event.earthquake) if event.earthquake else None,
    }


def _quake_ref(row) -> dict:
    """The BMKG earthquake a disaster was declared from."""
    return {
        "id": row.id,
        "magnitude": float(row.magnitude),
        "occurred_at": json_value(row.occurred_at),
        "region": row.region,
        "source": bmkg.SOURCE,
    }


def _quake(row, places) -> dict:
    return {
        "id": row.id,
        "occurred_at": json_value(row.occurred_at),
        "magnitude": float(row.magnitude),
        "depth_km": row.depth_km,
        "latitude": float(row.latitude),
        "longitude": float(row.longitude),
        "region": row.region,
        "tsunami": row.tsunami,
        "felt": row.felt,
        "is_felt": bool(row.is_felt),
        "shakemap_url": bmkg.shakemap_url(row),
        "feeds": list(row.feeds or []),
        "alerted_at": json_value(row.alerted_at),
        # How far it may be felt, from its magnitude (bmkg.alert_radius_km).
        "alert_radius_km": bmkg.alert_radius_km(row.magnitude),
        "nearby": [
            {"location": _place(item.location), "distance_m": round(item.distance_m)}
            for item in bmkg.nearby(row, places)
        ],
        "incidents": [
            {"id": event.id, "ref_no": event.ref_no, "status": event.status}
            for event in row.incidents
            if event.deleted_at is None
        ],
    }


def _steps(row) -> dict:
    return {
        "reviewed": bool(row and row.reviewed),
        "steps": playbook.steps(row),
        "updated_at": json_value(row.updated_at) if row and row.reviewed else None,
        "updated_by": display_name(row.updated_by) if row and row.reviewed else None,
    }


def _levels(assessment, code: str) -> dict:
    rated = assessments.evaluate(assessment).results.get(code)
    if rated is None:
        return {}
    return {
        "gross_level": rated.gross_level,
        "residual_probability": rated.residual_probability,
        "residual_impact": rated.residual_impact,
        "residual_level": rated.residual_level,
    }


def _instructions(event: RaCrisisEvent, location: RaLocation, places) -> dict:
    """What this location does: its RA for the hazard, contacts, call tree, recovery team and
    the nearest places outside the affected area."""
    assessment = crisis.latest_assessment(location)
    rating = crisis.rating_for(assessment, event.hazard_code) if assessment else None
    return {
        "assessment": None
        if assessment is None
        else {
            "id": assessment.id,
            "kind": location.kind,
            **pick(assessment, ("ref_no", "period_year", "status")),
            "can_open": _can_open(assessment),
            "rating": None
            if rating is None
            else {
                **pick(rating, ("mitigation", "action_plan")),
                **_levels(assessment, event.hazard_code),
            },
        },
        "contacts": [pick(row, CONTACT_FIELDS) for row in location.contacts],
        "call_tree": [pick(row, ("seq", *CALL_TREE_FIELDS)) for row in location.call_tree],
        "recovery_team": [
            pick(row, ("seq", *RECOVERY_TEAM_FIELDS)) for row in location.recovery_team
        ],
        "alternates": [
            {"location": _place(item.location), "distance_m": round(item.distance_m)}
            for item in crisis.alternates(location, event, places)
        ],
    }


def _detail(event: RaCrisisEvent) -> dict:
    known = crisis.hazards()
    places = crisis.pinned_locations()
    permissions = current_permissions()
    return {
        **_summary(event, known, places),
        "closing_note": event.closing_note,
        "closed_by": display_name(event.closed_by),
        "updated_at": json_value(event.updated_at),
        "can_manage": UPDATE[crisis.noun(event)] in permissions,
        "can_delete": is_manager(permissions),
        "playbook": _steps(playbook.get(event.hazard_code)),
        "affected": [
            {
                "location": _place(item.location),
                "distance_m": round(item.distance_m),
                **_instructions(event, item.location, places),
            }
            for item in crisis.affected(event, places)
        ],
        "history": [
            {
                "action": row.action,
                "note": row.note,
                "user": display_name(row.user),
                "at": json_value(row.created_at),
            }
            for row in event.updates
        ],
    }


def _event(event_id: int) -> RaCrisisEvent:
    """The disaster; a deleted one is gone (404)."""
    event = db.get_or_404(RaCrisisEvent, event_id)
    if event.deleted_at is not None:
        abort(404)
    return event


@api_bp.get("/ra/map")
@require_permission(*LOCATION_READ)
def ra_map():
    """Every pinned head office building and branch with its latest RA, whether it is in
    service, and where its approval stands: inactive ones, new ones waiting for approval and
    rejected ones are on the map too. The open events (they affect only the places in
    service), and how many places in service have no pin yet."""
    places = crisis.pinned_locations(include_inactive=True)
    in_service = [row for row in places if row.in_service]
    latest = crisis.latest_levels(places)
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    unpinned = dict.fromkeys(KINDS, 0)
    rows = db.session.execute(
        db.select(RaLocation.kind, db.func.count())
        .where(
            RaLocation.in_service,
            RaLocation.deleted_at.is_(None),
            RaLocation.latitude.is_(None),
        )
        .group_by(RaLocation.kind)
    )
    for kind, count in rows:
        unpinned[kind] = count
    return jsonify(
        places=[
            {
                **_place(row),
                "is_active": row.is_active,
                "in_service": row.in_service,
                "latest": _latest(latest.get(row.id)),
                "approval": _approval(row),
            }
            for row in places
        ],
        unpinned=unpinned,
        crises=[_summary(event, known, in_service, types) for event in crisis.open_events()],
        **_declare_flags(),
    )


@api_bp.get("/ra/earthquakes")
@require_permission(*LOCATION_READ)
def ra_earthquakes():
    """BMKG's recent relevant earthquakes (magnitude 5.0 or more, or felt), newest first, each
    with its alert radius (from its magnitude), the active buildings and branches within it and
    the disasters declared from it; the poll status, and BMKG as the source (it must be shown
    with the data)."""
    days = min(max(request.args.get("days", 7, type=int), 1), 30)
    settings = admin_config.settings()
    places = crisis.pinned_locations()
    return jsonify(
        items=[_quake(row, places) for row in bmkg.recent(days)],
        days=days,
        source=bmkg.SOURCE,
        source_url=bmkg.SOURCE_URL,
        **bmkg.status_view(settings),
        hazard_code=bmkg.earthquake_hazard_code(),
        # The earthquake hazard's type (a disaster by default) decides who may declare from it.
        can_declare=_may_declare(crisis.type_of(bmkg.earthquake_hazard_code())),
    )


@api_bp.get("/ra/outbreaks")
@require_permission(*LOCATION_READ)
def ra_outbreaks():
    """WHO's latest Disease Outbreak News about the country, newest first, for the building
    map's WHO tab (services/ra/outbreaks.py), or every item of `?from=&to=` years. WHO is
    credited as the source."""
    start, end = year_args()
    return jsonify(outbreaks.report(from_year=start, to_year=end))


@api_bp.get("/ra/air-quality")
@require_permission(*LOCATION_READ)
def ra_air_quality():
    """Each pinned place's latest PM2.5 at its nearest OpenAQ station, the worst first, with its
    ISPU band, for the building map's OpenAQ tab (services/ra/air_quality.py). The places come
    with the map, so only their ids are sent."""
    places = crisis.pinned_locations(include_inactive=True)
    return jsonify(air_quality.report(places))


@api_bp.get("/ra/waqi")
@require_permission(*LOCATION_READ)
def ra_waqi():
    """WAQI's stations of one area (`?area=`, Jakarta by default), read live and never stored,
    the worst first, with the buildings in each station's area and those affected
    (services/ra/waqi.py)."""
    try:
        return jsonify(waqi.report(request.args.get("area")))
    except waqi.WaqiUnavailable as error:
        return jsonify(error="bad_gateway", message=str(error)), 502


@api_bp.get("/ra/waqi/stations/<int(signed=True):uid>")
@require_permission(*LOCATION_READ)
def ra_waqi_station(uid: int):
    """One WAQI station as it is now: its widget's path, each pollutant and the sources to
    credit. Read live and never stored. Stations from other networks have a negative uid."""
    try:
        return jsonify(waqi.station(uid))
    except waqi.WaqiUnavailable as error:
        return jsonify(error="bad_gateway", message=str(error)), 502


@api_bp.get("/ra/gdelt")
@require_permission(*LOCATION_READ)
def ra_gdelt():
    """GDELT's disaster news for the building map: the places news put on the map in the last
    `?days=` days (7 at most, the default), one per place, with the hazards, the latest articles
    and the buildings within the radius. `?hazard=` keeps one hazard (services/ra/gdelt.py).
    GDELT is credited as the source."""
    try:
        days = int(request.args.get("days") or 7)
    except ValueError:
        raise ValidationFailed({"days": "Use a number of days from 1 to 7."}) from None
    return jsonify(gdelt.report(request.args.get("hazard") or None, days))


def _days() -> int:
    try:
        return int(request.args.get("days") or 7)
    except ValueError:
        raise ValidationFailed({"days": "Use a number of days from 1 to 7."}) from None


@api_bp.get("/ra/firms")
@require_permission(*LOCATION_READ)
def ra_firms():
    """NASA FIRMS's fire hotspots for the building map: those of the last `?days=` days (7 at
    most, the default), near a building first, then the newest (3,000 at most), and the
    buildings with a hotspot within the radius (services/ra/firms.py). NASA FIRMS is credited
    as the source."""
    return jsonify(firms.report(_days()))


@api_bp.get("/ra/gdacs")
@require_permission(*LOCATION_READ)
def ra_gdacs():
    """GDACS's disaster alerts over Indonesia for the building map: those of the last `?days=`
    days (7 at most, the default), Red first, each with the buildings within the radius
    (services/ra/gdacs.py). GDACS is credited as the source."""
    return jsonify(gdacs.report(_days()))


@api_bp.get("/ra/weather-warnings")
@require_permission(*LOCATION_READ)
def ra_weather_warnings():
    """BMKG's weather early warnings for the building map. `?status=active` (default): those in
    force with the pinned places inside. `?status=history&from=&to=`: those over a place in
    those years, newest first (services/ra/weather.py). BMKG is credited as the source."""
    status = request.args.get("status") or "active"
    if status not in ("active", "history"):
        raise ValidationFailed({"status": "Use active or history."})
    start, end = year_args()
    return jsonify(weather.report(status, from_year=start, to_year=end))


@api_bp.get("/ra/air-quality/<int:location_id>/days")
@require_permission(*LOCATION_READ)
def ra_air_quality_days(location_id: int):
    """The daily PM2.5 averages at the place's nearest OpenAQ station over `?from=&to=` (the
    last dibi_years years without them), for the building map's trend chart."""
    location = db.get_or_404(RaLocation, location_id)
    if location.deleted_at is not None:
        abort(404)
    start, end = year_args()
    return jsonify(air_quality.trend(location, from_year=start, to_year=end))


def _type_arg() -> str | None:
    """`?type=disaster|incident`; anything else is every event."""
    value = request.args.get("type")
    return value if value in CRISIS_TYPES else None


@api_bp.get("/ra/crises")
@require_permission(*LOCATION_READ)
def ra_list_crises():
    """`type` (disaster or incident), `status`, `decided` (approved or rejected, last decided
    first: Approval > Decided) and `q` (reference, description, place or hazard)."""
    status = request.args.get("status") or None
    page = crisis.list_events(
        status=status if status in CRISIS_STATUSES else None,
        q=request.args.get("q", "").strip() or None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
        type_=_type_arg(),
        decided=request.args.get("decided") in ("1", "true"),
    )
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    places = crisis.pinned_locations()
    return jsonify(
        items=[_summary(event, known, places, types) for event in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.get("/ra/crises/monitoring")
@require_permission(*LOCATION_READ)
def ra_crises_monitoring():
    """Disaster (or Incident) > Monitoring for `?type=` (default disaster) and `?year=` (default
    this year): counts by status, month and hazard, the places affected now, and the open and
    pending ones."""
    type_ = _type_arg() or "disaster"
    year = request.args.get("year", crisis.now().year, type=int)
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    places = crisis.pinned_locations()
    data = crisis.monitoring(type_, year, places)
    return jsonify(
        {
            **data,
            "by_hazard": [
                {**row, "hazard": _hazard(row["code"], known)} for row in data["by_hazard"]
            ],
            "active": [
                _summary(event, known, places, types) for event in crisis.open_events(type_)
            ],
            "can_declare": _may_declare(type_) if type_ else bool(_declare_types()),
        }
    )


@api_bp.get("/ra/hazard-types")
@require_permission(*LOCATION_READ)
def ra_hazard_types():
    """Whether each hazard is a disaster or an incident (Administration > Sites configuration >
    Disaster or incident), with its default and who changed the setting last."""
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    at, by = crisis.hazard_types_updated()
    return jsonify(
        items=[
            {
                **_hazard(code, known),
                "type": types[code],
                "default_type": crisis.default_type(hazard),
            }
            for code, hazard in known.items()
        ],
        updated_at=json_value(at),
        updated_by=display_name(by),
        can_edit="sites.config.manage" in current_permissions(),
    )


def _declare_types() -> list[str]:
    """The event types the user may declare."""
    permissions = current_permissions()
    return [type_ for type_, code in DECLARE.items() if code in permissions]


def _may_declare(type_: str) -> bool:
    return type_ in _declare_types()


def _declare_flags() -> dict:
    """`can_declare` (either type) and `declare_types` (which), for the building map."""
    types = _declare_types()
    return {"can_declare": bool(types), "declare_types": types}


def _require_declare(type_: str) -> None:
    """403 unless the user may declare an event of `type_`."""
    if not _may_declare(type_):
        raise Forbidden(f"You don't have permission to declare {type_}s.")


def _require_update(type_: str) -> None:
    """403 unless the user may update, close and reopen an event of `type_`."""
    if UPDATE[type_] not in current_permissions():
        raise Forbidden(f"You don't have permission to update, close or reopen {type_}s.")


@api_bp.post("/ra/crises")
@require_permission(*ANY_DECLARE)
def ra_declare_crisis():
    data = body(CrisisCreate)
    _require_declare(data.type or crisis.type_of(data.hazard_code))
    event = crisis.create(data, current_user())
    return jsonify(_detail(event)), 201


@api_bp.get("/ra/crises/<int:event_id>")
@require_permission(*LOCATION_READ)
def ra_get_crisis(event_id: int):
    return jsonify(_detail(_event(event_id)))


@api_bp.put("/ra/crises/<int:event_id>")
@require_permission(*ANY_UPDATE)
def ra_update_crisis(event_id: int):
    event = _event(event_id)
    _require_update(crisis.noun(event))
    event = crisis.update(event, body(CrisisUpdate), current_user())
    return jsonify(_detail(event))


@api_bp.post("/ra/crises/<int:event_id>/approve")
@require_permission(APPROVE)
def ra_approve_crisis(event_id: int):
    """Confirm a declared disaster (someone else, unless Administrator / BCM admin): it opens."""
    data = body(DecisionIn)
    return jsonify(
        _detail(crisis.approve(_event(event_id), data.note, current_user(), current_permissions()))
    )


@api_bp.post("/ra/crises/<int:event_id>/reject")
@require_permission(APPROVE)
def ra_reject_crisis(event_id: int):
    data = body(RejectIn)
    return jsonify(
        _detail(crisis.reject(_event(event_id), data.note, current_user(), current_permissions()))
    )


@api_bp.post("/ra/crises/<int:event_id>/notes")
@require_permission(*LOCATION_READ)
def ra_add_crisis_note(event_id: int):
    data = body(CrisisNoteIn)
    return jsonify(_detail(crisis.add_note(_event(event_id), data.note, current_user())))


@api_bp.post("/ra/crises/<int:event_id>/close")
@require_permission(*ANY_UPDATE)
def ra_close_crisis(event_id: int):
    event = _event(event_id)
    _require_update(crisis.noun(event))
    data = body(CrisisCloseIn)
    return jsonify(_detail(crisis.close(event, data.note, current_user())))


@api_bp.post("/ra/crises/<int:event_id>/reopen")
@require_permission(*ANY_UPDATE)
def ra_reopen_crisis(event_id: int):
    event = _event(event_id)
    _require_update(crisis.noun(event))
    data = body(CrisisCloseIn)
    return jsonify(_detail(crisis.reopen(event, data.note, current_user())))


@api_bp.delete("/ra/crises/<int:event_id>")
@require_permission(*ANY_MANAGE)
def ra_delete_crisis(event_id: int):
    """For an event declared by mistake; a real one is closed instead, keeping its history."""
    crisis.delete(_event(event_id), current_user())
    return "", 204


def _playbook_item(hazard: RaHazard, row, types: dict[str, str] | None = None) -> dict:
    return {
        **_hazard(hazard.code, {hazard.code: hazard}),
        "type": crisis.type_of(hazard.code, types),
        **_steps(row),
    }


@api_bp.get("/ra/playbook")
@require_permission(*LOCATION_READ)
def ra_list_playbook():
    """Every hazard's steps, with its type: Disaster › Guidebook and Incident › Guidebook each
    show their own."""
    rows = playbook.all_by_code()
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    return jsonify(
        items=[_playbook_item(hazard, rows.get(code), types) for code, hazard in known.items()],
        can_edit=is_manager(current_permissions()),
    )


@api_bp.put("/ra/playbook/<code>")
@require_permission(*ANY_MANAGE)
def ra_save_playbook(code: str):
    data = body(PlaybookIn)
    row = playbook.save(code, data.steps, current_user())
    return jsonify(_playbook_item(crisis.hazards()[code], row))
