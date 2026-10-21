"""Risk Assessment Location (RA): locations, assessments and the LRP scorecard.

RA (head office buildings) and RA Branch share these endpoints. List and formula endpoints take
`kind=head_office|branch` (head_office when omitted); records carry their kind.
"""

from flask import abort, current_app, jsonify, request, session

from ..auth import login_required
from ..errors import ValidationFailed
from ..extensions import db
from ..models import RaAssessment, RaFormulaVersion, RaLocation
from ..models.ra import (
    CALL_TREE_FIELDS,
    GUIDE_SCALES,
    KIND_INPUTS,
    KIND_SIGNOFF_ROLES,
    KINDS,
    LEVELS,
    OCCUPANT_FIELDS,
    RATING_TEXT_FIELDS,
    RECOVERY_TEAM_FIELDS,
    STATUSES,
)
from ..schemas.ra import (
    ApproveIn,
    AssessmentCreate,
    AssessmentUpdate,
    CallTreeIn,
    ContactsIn,
    LocationCreate,
    LocationUpdate,
    OccupantsIn,
    RatingsIn,
    RecoveryTeamIn,
    ReturnIn,
)
from ..services.ra import assessments, locations, signoff
from ..services.ra.calculator import (
    HazardResult,
    Issue,
    hazard_issues,
    hazard_warnings,
    rate_hazard,
)
from ..services.ra.formula import active_version, load_config
from . import api_bp
from .common import body, current_user, display_name, json_value, pick

LOCATION_FIELDS = (
    "id",
    "kind",
    "name",
    "address",
    "region",
    "latitude",
    "longitude",
    "is_active",
)
HEADER_FIELDS = (
    "ref_no",
    "period_year",
    "assessment_date",
    "due_date",
    "lic_name",
    "lic_phone",
    "licom_name",
    "licom_phone",
)
CONTACT_FIELDS = ("kind", "seq", "name", "phone", "group_name", "floor", "address")
SIGNOFF_FIELDS = ("role", "name", "designation", "signed_on", "approved_at", "comment")


def _kind() -> str:
    kind = request.args.get("kind") or "head_office"
    if kind not in KINDS:
        raise ValidationFailed({"kind": f"Use one of: {', '.join(KINDS)}."})
    return kind


def _active_version(kind: str) -> RaFormulaVersion:
    version = active_version(kind)
    if version is None:
        abort(503)
    return version


def _assessment(assessment_id: int) -> RaAssessment:
    return db.get_or_404(RaAssessment, assessment_id)


def _location(location_id: int) -> RaLocation:
    return db.get_or_404(RaLocation, location_id)


def _can_delete(record, module) -> bool:
    user = session["user"]
    return module.can_delete(record, user["id"], user["roles"])


def _user_ref(user) -> dict | None:
    if user is None:
        return None
    return {
        "id": user.id,
        "name": user.display_name,
        "email": user.email,
        "job_title": user.job_title,
    }


def _workflow(assessment: RaAssessment) -> dict:
    """Status, who is up next, what the current user may do, and the sign-off history."""
    user = session["user"]
    awaiting = signoff.awaiting(assessment)
    return {
        "status": assessment.status,
        "current_signoff_role": assessment.current_signoff_role,
        "awaiting_signer": _user_ref(awaiting.signer) if awaiting else None,
        "can_edit": assessment.status == "draft",
        "can_submit": assessment.status == "draft",
        "can_approve": signoff.can_approve(assessment, user["id"], user["roles"]),
        "can_return": signoff.can_return(assessment, user["id"], user["roles"]),
        "submitted_at": json_value(assessment.submitted_at),
        "submitted_by": display_name(assessment.submitted_by),
        "approved_at": json_value(assessment.approved_at),
        "returned_at": json_value(assessment.returned_at),
        "returned_by": display_name(assessment.returned_by),
        "returned_comment": assessment.returned_comment,
        "signoff_history": [
            {
                "action": event.action,
                "role": event.role,
                "user": display_name(event.user),
                "comment": event.comment,
                "at": json_value(event.created_at),
            }
            for event in assessment.signoff_events
        ],
    }


def _signoff(row) -> dict:
    return {
        **pick(row, SIGNOFF_FIELDS),
        "signer": _user_ref(row.signer),
        "approved_by": display_name(row.approved_by),
    }


def _issues(items: list[Issue]) -> list[dict]:
    return [{"field": item.field, "message": item.message} for item in items]


def _result(result: HazardResult) -> dict:
    return {
        "gross_probability": result.gross_probability,
        "gross_impact": result.gross_impact,
        "gross_level": result.gross_level,
        "residual_probability": result.residual_probability,
        "residual_impact": result.residual_impact,
        "residual_level": result.residual_level,
        "is_rated": result.is_rated,
    }


def _heat_map(cells: dict, matrix: dict) -> list[dict]:
    """All 25 cells, probability 5 to 1 and impact 1 to 5, with the hazards in each."""
    return [
        {
            "probability": probability,
            "impact": impact,
            "level": matrix[(probability, impact)],
            "hazards": cells.get((probability, impact), []),
        }
        for probability in range(5, 0, -1)
        for impact in range(1, 6)
    ]


def _location_summary(location: RaLocation) -> dict:
    latest = location.assessments[0] if location.assessments else None
    return {
        **pick(location, LOCATION_FIELDS),
        "assessment_count": len(location.assessments),
        "latest_assessment": _summary(latest) if latest else None,
        "updated_at": json_value(location.updated_at),
    }


def _summary(assessment: RaAssessment) -> dict:
    return {
        "id": assessment.id,
        **pick(assessment, ("ref_no", "period_year", "assessment_date", "due_date")),
        "location": pick(assessment.location, ("id", "kind", "name", "region")),
        "rated_count": assessment.rated_count,
        "hazard_count": len(assessment.formula_version.hazards),
        "highest_gross_level": assessment.highest_gross_level,
        "highest_residual_level": assessment.highest_residual_level,
        "is_complete": assessment.calculated_at is not None,
        "status": assessment.status,
        "current_signoff_role": assessment.current_signoff_role,
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
        "created_by": display_name(assessment.created_by),
        "updated_at": json_value(assessment.updated_at),
    }


def _detail(assessment: RaAssessment) -> dict:
    evaluation = assessments.evaluate(assessment)
    summary = evaluation.summary
    version = assessment.formula_version
    matrix = load_config(version).matrix
    inputs = KIND_INPUTS[version.kind]
    rows = sorted(assessment.ratings, key=lambda row: row.hazard.no)
    return {
        "id": assessment.id,
        "kind": version.kind,
        "formula_version": version.code,
        "can_delete": _can_delete(assessment, assessments),
        **pick(assessment, HEADER_FIELDS),
        "location": pick(assessment.location, LOCATION_FIELDS),
        "ratings": [
            {
                "code": row.hazard.code,
                **{name: assessments.to_api(getattr(row, name)) for name in inputs},
                **{name: getattr(row, name) for name in RATING_TEXT_FIELDS},
                "result": _result(evaluation.results[row.hazard.code]),
                "issues": _issues(evaluation.issues[row.hazard.code]),
                "warnings": _issues(evaluation.warnings[row.hazard.code]),
            }
            for row in rows
        ],
        "summary": {
            "total": summary.total,
            "rated": summary.rated,
            "complete": summary.complete,
            "counts": summary.counts,
            "highest_gross_level": summary.highest_gross_level,
            "highest_residual_level": summary.highest_residual_level,
            "heat_maps": {
                kind: _heat_map(cells, matrix) for kind, cells in summary.heat_maps.items()
            },
        },
        "signoffs": [_signoff(row) for row in assessment.signoffs],
        **_workflow(assessment),
        "is_complete": assessment.calculated_at is not None,
        "calculated_at": json_value(assessment.calculated_at),
        "created_by": display_name(assessment.created_by),
        "updated_by": display_name(assessment.updated_by),
        "created_at": json_value(assessment.created_at),
        "updated_at": json_value(assessment.updated_at),
    }


@api_bp.get("/ra/formula")
@login_required
def ra_formula():
    version = _active_version(_kind())
    guides = {scale: [] for scale in GUIDE_SCALES}
    for guide in sorted(version.guides, key=lambda g: -g.rating):
        guides[guide.scale].append(
            {"rating": guide.rating, "label": guide.label, "guidance": guide.guidance}
        )
    return jsonify(
        code=version.code,
        kind=version.kind,
        name=version.name,
        levels=list(LEVELS),
        inputs=list(KIND_INPUTS[version.kind]),
        signoff_roles=list(KIND_SIGNOFF_ROLES[version.kind]),
        instructions=(version.instructions or "").splitlines(),
        signoff_statement=version.signoff_statement,
        risk_summary_note=version.risk_summary_note,
        categories=[
            {
                "code": category.code,
                "name": category.name,
                "label": category.label,
                "hazards": [
                    {"code": h.code, "no": h.no, "short_name": h.short_name, "name": h.name}
                    for h in category.hazards
                ],
            }
            for category in version.categories
        ],
        guides=guides,
        matrix=[
            {"probability": m.probability, "impact": m.impact, "level": m.level}
            for m in sorted(version.matrix, key=lambda m: (-m.probability, m.impact))
        ],
        mitigation_examples=[
            {"area": e.area, "example": e.example} for e in version.mitigation_examples
        ],
    )


@api_bp.post("/ra/calculate")
@login_required
def ra_calculate():
    """Preview results for hazards without saving (the same rules as saving ratings)."""
    kind = _kind()
    data = body(RatingsIn)
    version = _active_version(kind)
    assessments.check_ratings(data.ratings, {hazard.code for hazard in version.hazards}, kind)
    matrix = load_config(version).matrix
    results = {}
    for item in data.ratings:
        inputs = {name: assessments.to_stored(getattr(item, name)) for name in KIND_INPUTS[kind]}
        texts = {name: getattr(item, name) for name in RATING_TEXT_FIELDS}
        result = rate_hazard(inputs, matrix, kind)
        results[item.code] = {
            "result": _result(result),
            "issues": _issues(hazard_issues(inputs, texts, result, kind)),
            "warnings": _issues(hazard_warnings(result)),
        }
    return jsonify(results=results)


@api_bp.get("/ra/map-settings")
@login_required
def ra_map_settings():
    """Where the map tiles come from (set per environment on the backend)."""
    config = current_app.config
    return jsonify(
        tile_url=config["MAP_TILE_URL"],
        attribution=config["MAP_TILE_ATTRIBUTION"],
        max_zoom=config["MAP_MAX_ZOOM"],
    )


@api_bp.get("/ra/locations")
@login_required
def ra_list_locations():
    active = request.args.get("active")
    rows = locations.list_locations(
        kind=_kind(),
        q=request.args.get("q", "").strip() or None,
        active=None if active in (None, "") else active.lower() in ("1", "true", "yes"),
    )
    return jsonify(items=[_location_summary(row) for row in rows])


@api_bp.post("/ra/locations")
@login_required
def ra_create_location():
    location = locations.create(body(LocationCreate), current_user())
    return jsonify(_location_detail(location)), 201


def _location_detail(location: RaLocation) -> dict:
    return {
        **_location_summary(location),
        "can_delete": _can_delete(location, locations),
        "assessments": [_summary(row) for row in location.assessments],
        "contacts": [pick(row, CONTACT_FIELDS) for row in location.contacts],
        "occupants": [pick(row, ("seq", *OCCUPANT_FIELDS)) for row in location.occupants],
        "occupant_summary": locations.occupant_summary(location),
        "recovery_team": [
            pick(row, ("seq", *RECOVERY_TEAM_FIELDS)) for row in location.recovery_team
        ],
        "call_tree": [pick(row, ("seq", *CALL_TREE_FIELDS)) for row in location.call_tree],
        "created_by": display_name(location.created_by),
        "updated_by": display_name(location.updated_by),
    }


@api_bp.get("/ra/locations/<int:location_id>")
@login_required
def ra_get_location(location_id: int):
    return jsonify(_location_detail(_location(location_id)))


@api_bp.put("/ra/locations/<int:location_id>")
@login_required
def ra_update_location(location_id: int):
    location = locations.update(_location(location_id), body(LocationUpdate), current_user())
    return jsonify(_location_detail(location))


@api_bp.put("/ra/locations/<int:location_id>/contacts")
@login_required
def ra_set_location_contacts(location_id: int):
    location = _location(location_id)
    data = body(ContactsIn)
    updated = locations.set_contacts(location, data.contacts, current_user())
    return jsonify(_location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/occupants")
@login_required
def ra_set_location_occupants(location_id: int):
    location = _location(location_id)
    data = body(OccupantsIn)
    updated = locations.set_occupants(location, data.occupants, current_user())
    return jsonify(_location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/recovery-team")
@login_required
def ra_set_location_recovery_team(location_id: int):
    location = _location(location_id)
    data = body(RecoveryTeamIn)
    updated = locations.set_recovery_team(location, data.members, current_user())
    return jsonify(_location_detail(updated))


@api_bp.put("/ra/locations/<int:location_id>/call-tree")
@login_required
def ra_set_location_call_tree(location_id: int):
    location = _location(location_id)
    data = body(CallTreeIn)
    updated = locations.set_call_tree(location, data.entries, current_user())
    return jsonify(_location_detail(updated))


@api_bp.delete("/ra/locations/<int:location_id>")
@login_required
def ra_delete_location(location_id: int):
    location = _location(location_id)
    if not _can_delete(location, locations):
        abort(403)
    try:
        locations.delete(location)
    except locations.LocationInUse:
        abort(409)
    return "", 204


@api_bp.get("/ra/assessments")
@login_required
def ra_list_assessments():
    level = request.args.get("level") or None
    status = request.args.get("status") or None
    awaiting_me = request.args.get("awaiting", "").lower() == "me"
    page = assessments.list_assessments(
        status=status if status in STATUSES else None,
        awaiting_user=(current_user() or abort(403)) if awaiting_me else None,
        kind=_kind(),
        q=request.args.get("q", "").strip() or None,
        location_id=request.args.get("location_id", type=int),
        year=request.args.get("year", type=int),
        level=level if level in LEVELS else None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
    )
    return jsonify(
        items=[_summary(a) for a in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.post("/ra/assessments")
@login_required
def ra_create_assessment():
    data = body(AssessmentCreate)
    location = db.session.get(RaLocation, data.location_id)
    version = _active_version(location.kind if location else "head_office")
    assessment = assessments.create(data, version, current_user())
    return jsonify(_detail(assessment)), 201


@api_bp.get("/ra/assessments/<int:assessment_id>")
@login_required
def ra_get_assessment(assessment_id: int):
    return jsonify(_detail(_assessment(assessment_id)))


@api_bp.put("/ra/assessments/<int:assessment_id>")
@login_required
def ra_update_assessment(assessment_id: int):
    assessment = _assessment(assessment_id)
    return jsonify(_detail(assessments.update(assessment, body(AssessmentUpdate), current_user())))


@api_bp.put("/ra/assessments/<int:assessment_id>/ratings")
@login_required
def ra_set_ratings(assessment_id: int):
    assessment = _assessment(assessment_id)
    data = body(RatingsIn)
    return jsonify(_detail(assessments.set_ratings(assessment, data.ratings, current_user())))


@api_bp.post("/ra/assessments/<int:assessment_id>/submit")
@login_required
def ra_submit_assessment(assessment_id: int):
    assessment = _assessment(assessment_id)
    complete = assessments.evaluate(assessment).summary.complete
    signoff.submit(assessment, complete, current_user())
    return jsonify(_detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/approve")
@login_required
def ra_approve_assessment(assessment_id: int):
    assessment = _assessment(assessment_id)
    data = body(ApproveIn)
    user = session["user"]
    try:
        signoff.approve(assessment, data.comment, current_user(), user["id"], user["roles"])
    except signoff.NotAllowed:
        abort(403)
    return jsonify(_detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/return")
@login_required
def ra_return_assessment(assessment_id: int):
    assessment = _assessment(assessment_id)
    data = body(ReturnIn)
    user = session["user"]
    try:
        signoff.return_to_draft(assessment, data.comment, current_user(), user["id"], user["roles"])
    except signoff.NotAllowed:
        abort(403)
    return jsonify(_detail(assessment))


@api_bp.delete("/ra/assessments/<int:assessment_id>")
@login_required
def ra_delete_assessment(assessment_id: int):
    assessment = _assessment(assessment_id)
    if not _can_delete(assessment, assessments):
        abort(403)
    assessments.delete(assessment)
    return "", 204
