"""RA assessments: one per location per cycle, the LRP scorecard and the sign-off workflow."""

from flask import abort, jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...extensions import db
from ...models import RaLocation
from ...models.ra import LEVELS, STATUSES
from ...schemas.ra import ApproveIn, AssessmentCreate, AssessmentUpdate, RatingsIn, ReturnIn
from ...services.ra import assessments, signoff
from ...services.ra.access import ACCESS, EDIT, MANAGE
from .. import api_bp
from .common import body, can_delete, detail, get_assessment, kind_arg, require_version, summary


@api_bp.get("/ra/assessments")
@require_permission(ACCESS)
def ra_list_assessments():
    level = request.args.get("level") or None
    status = request.args.get("status") or None
    awaiting_me = request.args.get("awaiting", "").lower() == "me"
    page = assessments.list_assessments(
        status=status if status in STATUSES else None,
        awaiting_user=current_user() if awaiting_me else None,
        kind=kind_arg(),
        q=request.args.get("q", "").strip() or None,
        location_id=request.args.get("location_id", type=int),
        year=request.args.get("year", type=int),
        level=level if level in LEVELS else None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
    )
    return jsonify(
        items=[summary(a) for a in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.post("/ra/assessments")
@require_permission(EDIT)
def ra_create_assessment():
    data = body(AssessmentCreate)
    location = db.session.get(RaLocation, data.location_id)
    version = require_version(location.kind if location else "head_office")
    assessment = assessments.create(data, version, current_user())
    return jsonify(detail(assessment)), 201


@api_bp.get("/ra/assessments/<int:assessment_id>")
@require_permission(ACCESS)
def ra_get_assessment(assessment_id: int):
    return jsonify(detail(get_assessment(assessment_id)))


@api_bp.put("/ra/assessments/<int:assessment_id>")
@require_permission(EDIT)
def ra_update_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    return jsonify(detail(assessments.update(assessment, body(AssessmentUpdate), current_user())))


@api_bp.put("/ra/assessments/<int:assessment_id>/ratings")
@require_permission(EDIT)
def ra_set_ratings(assessment_id: int):
    assessment = get_assessment(assessment_id)
    data = body(RatingsIn)
    return jsonify(detail(assessments.set_ratings(assessment, data.ratings, current_user())))


@api_bp.post("/ra/assessments/<int:assessment_id>/submit")
@require_permission(EDIT)
def ra_submit_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    complete = assessments.evaluate(assessment).summary.complete
    signoff.submit(assessment, complete, current_user())
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/approve")
@require_permission(ACCESS)
def ra_approve_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    data = body(ApproveIn)
    try:
        signoff.approve(assessment, data.comment, current_user(), current_permissions())
    except signoff.NotAllowed:
        abort(403)
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/return")
@require_permission(ACCESS)
def ra_return_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    data = body(ReturnIn)
    try:
        signoff.return_to_draft(assessment, data.comment, current_user(), current_permissions())
    except signoff.NotAllowed:
        abort(403)
    return jsonify(detail(assessment))


@api_bp.delete("/ra/assessments/<int:assessment_id>")
@require_permission(EDIT, MANAGE)
def ra_delete_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    if not can_delete(assessment, assessments):
        abort(403)
    assessments.delete(assessment)
    return "", 204
