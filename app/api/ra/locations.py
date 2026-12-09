"""RA locations: head office buildings and branches, with their profile (contacts, occupants,
recovery team, call tree) and map pin."""

import re

from flask import abort, jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation, User
from ...models.ra import LOCATION_APPROVAL_STATUSES, SCOPED_REASONS
from ...schemas.ra import (
    CallTreeIn,
    ContactsIn,
    DecisionIn,
    LocationCreate,
    LocationUpdate,
    OccupantsIn,
    RecoveryTeamIn,
    RejectIn,
)
from ...services.ra import (
    air_quality,
    dibi,
    firms,
    gdacs,
    gdelt,
    locations,
    mediacloud,
    outbreaks,
    past_records,
    regions,
    scope,
    sites_events,
    weather,
)
from ...services.ra.access import ANY_ACCESS, ANY_EDIT, ANY_MANAGE, APPROVE, LOCATION_READ
from .. import api_bp
from .common import (
    body,
    can_delete,
    get_location,
    kind_arg,
    kind_scope,
    location_detail,
    location_summary,
    require_kind,
    visible_kind,
    year_args,
)


@api_bp.get("/ra/locations")
@require_permission(*LOCATION_READ)
def ra_list_locations():
    """Locations of a kind (`kind=all`: buildings and branches together). With `page`, one
    page of them; without it, all of them (for the pickers). `approval=pending` lists the
    ones waiting for approval (also rejected / approved); `province` keeps one province.
    `in_service=true` keeps the active, approved ones; `in_service=false` the inactive ones,
    with the new buildings waiting for approval and the rejected ones (the register's status
    filter). `active` is the building's own switch only. `assessable=true` keeps the ones a new
    RA can be made for: active and not rejected (New assessment's picker)."""
    active = request.args.get("active")
    assessable = request.args.get("assessable")
    in_service = request.args.get("in_service")
    approval = request.args.get("approval", "").strip() or None
    if approval is not None and approval not in LOCATION_APPROVAL_STATUSES:
        allowed = ", ".join(LOCATION_APPROVAL_STATUSES)
        raise ValidationFailed({"approval": f"Use one of: {allowed}."})
    filters = {
        # kind=all: buildings and branches, of the sides the user may see.
        "kind": kind_scope("location"),
        "q": request.args.get("q", "").strip() or None,
        "active": None if active in (None, "") else active.lower() in ("1", "true", "yes"),
        "region": request.args.get("region", "").strip() or None,
        "approval": approval,
        "province": request.args.get("province", "").strip() or None,
        "in_service": (
            None if in_service in (None, "") else in_service.lower() in ("1", "true", "yes")
        ),
        "assessable": (
            None if assessable in (None, "") else assessable.lower() in ("1", "true", "yes")
        ),
    }
    # The register sorts by a column (`sort`, `dir`); the newest change first by default.
    sort = request.args.get("sort") or None
    direction = "asc" if request.args.get("dir") == "asc" else "desc"
    if "page" not in request.args:
        rows = locations.list_locations(**filters, sort=sort, direction=direction)
        return jsonify(items=[location_summary(row) for row in rows])
    page = locations.page_locations(
        **filters,
        sort=sort,
        direction=direction,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 25, type=int),
    )
    return jsonify(
        items=[location_summary(row) for row in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.get("/ra/org-values")
@require_permission(*LOCATION_READ)
def ra_org_values():
    """Directorates, sub directorates, groups, divisions and departments for a building's
    organization: the user master's HR values and those already on locations."""

    def distinct(*columns) -> list[str]:
        values = set()
        for column in columns:
            values |= set(
                db.session.scalars(db.select(column).where(column.is_not(None)).distinct())
            )
        return sorted(value for value in values if value)

    return jsonify(
        directorates=distinct(User.directorate, RaLocation.directorate),
        sub_directorates=distinct(User.sub_directorate, RaLocation.sub_directorate),
        groups=distinct(User.org_group, RaLocation.org_group),
        levels=distinct(User.org_level, RaLocation.org_level),
        divisions=distinct(User.division, RaLocation.division),
        departments=distinct(User.department, RaLocation.department),
    )


@api_bp.get("/ra/locations/scope")
@require_permission(*ANY_ACCESS)
def ra_location_scope():
    """New assessment: the locations of the side the access scope opens to the user for an
    Annual review or a Structural change (`all`: every one, for BCM; New building: all), and
    why a location can't be picked for the reason (`problems`, by id, as SCCA's application
    lookup: no final RA, another RA open, or an overdue renewal for a Structural change).
    `assessment_id`: the RA whose reason changes (its own draft doesn't count as open)."""
    kind = require_kind(kind_arg())
    reason = request.args.get("reason")
    if reason not in SCOPED_REASONS:
        return jsonify(all=True, ids=[], problems={})
    ids = scope.scoped_location_ids(current_user(), current_permissions(), kind, reason)
    own_id = request.args.get("assessment_id", type=int)
    problems = scope.reason_problems(kind, reason, own_id)
    return jsonify(
        all=ids is None,
        ids=sorted(ids or []),
        problems={str(location_id): text for location_id, text in sorted(problems.items())},
    )


@api_bp.get("/ra/regions")
@require_permission(*LOCATION_READ)
def ra_regions():
    """The region directory for a branch's Region and Area: each region (Sub Directorate) with
    its head and its areas (Groups). Empty until it is imported or LDAP is connected."""
    items = [
        {
            "region": item["region"],
            "directorate": item["directorate"],
            "areas": [{"area": area["area"]} for area in item["areas"]],
        }
        for item in regions.tree()
    ]
    return jsonify(items=items)


@api_bp.get("/ra/locations/provinces")
@require_permission(*LOCATION_READ)
def ra_location_provinces():
    """The provinces of the buildings (`kind=all`: buildings and branches), for the filter."""
    if request.args.get("kind") in (None, "", "all"):
        kind = visible_kind("location")
    else:
        kind = require_kind(kind_arg(), "location")
    return jsonify(items=locations.provinces(kind))


@api_bp.post("/ra/locations")
@require_permission(*ANY_EDIT)
def ra_create_location():
    data = body(LocationCreate)
    require_kind(data.kind, "edit")
    location = locations.create(data, current_user())
    return jsonify(location_detail(location)), 201


@api_bp.get("/ra/locations/<int:location_id>")
@require_permission(*LOCATION_READ)
def ra_get_location(location_id: int):
    return jsonify(location_detail(get_location(location_id, "location")))


@api_bp.get("/ra/locations/<int:location_id>/past-disasters")
@require_permission(*LOCATION_READ)
def ra_location_past_disasters(location_id: int):
    """The disasters BNPB's DIBI recorded in the building's regency over the window, per RA
    hazard, with the suggested Historical of occurrence rating (services/ra/dibi.py), and the
    same from WHO's outbreak news (outbreaks), OpenAQ's air quality (air), BMKG's weather
    warnings (weather), GDELT's Indonesian news in the building's city (gdelt, per hazard), NASA
    FIRMS's fire hotspots near the building (firms), GDACS's alerts near it (gdacs, per
    hazard) and Media Cloud's stories naming an incident hazard and the city in their headline
    (mediacloud, per incident hazard, since 2016), and the disasters and incidents declared in
    the Sites app that affected the building (sites, per hazard).
    `?from=&to=` are
    the review years (the last dibi_years years without them)."""
    location = get_location(location_id, "location")
    start, end = year_args()
    return jsonify(
        {
            **dibi.history(location, from_year=start, to_year=end),
            "outbreaks": outbreaks.view(from_year=start, to_year=end),
            "air": air_quality.view(location, from_year=start, to_year=end),
            "weather": weather.view(location, from_year=start, to_year=end),
            "gdelt": gdelt.view(location, from_year=start, to_year=end),
            "firms": firms.view(location, from_year=start, to_year=end),
            "gdacs": gdacs.view(location, from_year=start, to_year=end),
            "mediacloud": mediacloud.view(location, from_year=start, to_year=end),
            "sites": sites_events.view(location, from_year=start, to_year=end),
        }
    )


def _hazard_code_arg() -> str:
    """`?code=H03`: the RA hazard whose records are read."""
    code = request.args.get("code", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{1,8}", code):
        raise ValidationFailed({"code": "Give a hazard code, e.g. H03."})
    return code


@api_bp.get("/ra/locations/<int:location_id>/past-disasters/records")
@require_permission(*LOCATION_READ)
def ra_location_past_records(location_id: int):
    """What each outside source recorded for one hazard (`?code=`) around the building over the
    review years (`?from=&to=`), per source, one row per month (services/ra/past_records.py)."""
    location = get_location(location_id, "location")
    start, end = year_args()
    return jsonify(past_records.records(location, _hazard_code_arg(), start, end))


@api_bp.get("/ra/locations/<int:location_id>/past-disasters/records/export")
@require_permission(*LOCATION_READ)
def ra_location_export_past_records(location_id: int):
    """The same records as one Excel file, a sheet per source."""
    location = get_location(location_id, "location")
    start, end = year_args()
    file, name = past_records.export(location, _hazard_code_arg(), start, end)
    return send_file(
        file, mimetype=past_records.XLSX_MIMETYPE, as_attachment=True, download_name=name
    )


@api_bp.put("/ra/locations/<int:location_id>")
@require_permission(*ANY_EDIT)
def ra_update_location(location_id: int):
    location = locations.update(
        get_location(location_id, "edit"), body(LocationUpdate), current_user()
    )
    return jsonify(location_detail(location))


@api_bp.post("/ra/locations/<int:location_id>/approve")
@require_permission(APPROVE)
def ra_approve_location(location_id: int):
    """Approve a new building or its deactivation that someone else asked for."""
    data = body(DecisionIn)
    location = locations.approve(
        get_location(location_id), data.note, current_user(), current_permissions()
    )
    return jsonify(location_detail(location))


@api_bp.post("/ra/locations/<int:location_id>/reject")
@require_permission(APPROVE)
def ra_reject_location(location_id: int):
    data = body(RejectIn)
    location = locations.reject(
        get_location(location_id), data.note, current_user(), current_permissions()
    )
    return jsonify(location_detail(location))


@api_bp.post("/ra/locations/<int:location_id>/withdraw")
@require_permission(*ANY_EDIT, APPROVE)
def ra_withdraw_location_request(location_id: int):
    """Keep the building active: withdraw its deactivation request."""
    location = locations.withdraw(get_location(location_id), current_user(), current_permissions())
    return jsonify(location_detail(location))


@api_bp.post("/ra/locations/<int:location_id>/resubmit")
@require_permission(*ANY_EDIT)
def ra_resubmit_location(location_id: int):
    """Submit a rejected new building for approval again, after fixing it."""
    location = locations.resubmit(get_location(location_id, "edit"), current_user())
    return jsonify(location_detail(location))


@api_bp.put("/ra/locations/<int:location_id>/contacts")
@require_permission(*ANY_EDIT)
def ra_set_location_contacts(location_id: int):
    location = get_location(location_id, "edit")
    data = body(ContactsIn)
    return jsonify(location_detail(locations.set_contacts(location, data.contacts, current_user())))


@api_bp.put("/ra/locations/<int:location_id>/occupants")
@require_permission(*ANY_EDIT)
def ra_set_location_occupants(location_id: int):
    location = get_location(location_id, "edit")
    data = body(OccupantsIn)
    updated = locations.set_occupants(location, data.occupants, current_user())
    return jsonify(location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/recovery-team")
@require_permission(*ANY_EDIT)
def ra_set_location_recovery_team(location_id: int):
    location = get_location(location_id, "edit")
    data = body(RecoveryTeamIn)
    updated = locations.set_recovery_team(location, data.members, current_user())
    return jsonify(location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/call-tree")
@require_permission(*ANY_EDIT)
def ra_set_location_call_tree(location_id: int):
    location = get_location(location_id, "edit")
    data = body(CallTreeIn)
    updated = locations.set_call_tree(location, data.entries, current_user())
    return jsonify(location_detail(updated))


@api_bp.delete("/ra/locations/<int:location_id>")
@require_permission(*ANY_EDIT, *ANY_MANAGE)
def ra_delete_location(location_id: int):
    location = get_location(location_id, ("edit", "manage"))
    if not can_delete(location, locations):
        abort(403)
    try:
        locations.delete(location, current_user())
    except locations.LocationInUse:
        abort(409)
    return "", 204
