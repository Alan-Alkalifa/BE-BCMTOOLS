"""RA assessments: one per location per cycle, the LRP scorecard and the sign-off workflow."""

from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Conflict

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAttachment, RaLocation
from ...models.ra import LEVELS, REASONS, STATUSES
from ...models.scca import ATTACHMENT_MAX_BYTES
from ...schemas.ra import (
    ApproveIn,
    AssessmentCreate,
    AssessmentUpdate,
    ChangeSignerIn,
    CommentIn,
    NewBuildingAssessmentCreate,
    RatingsIn,
    ReturnIn,
)
from ...services.admin import audit
from ...services.ra import (
    assessments,
    comments,
    monitoring,
    reminders,
    reports,
    scope,
    signoff,
    signoff_export,
)
from ...services.ra.access import ANY_ACCESS, ANY_EDIT, ANY_MANAGE
from ...services.scca.workdays import local_today
from .. import api_bp
from .common import (
    at,
    body,
    can_delete,
    detail,
    get_assessment,
    get_editable,
    kind_arg,
    manage_row,
    page_rows,
    ranked,
    require_kind,
    require_version,
    sort_requested,
    sorted_rows,
    summary,
)

# Manage's sortable columns, by the frontend's column ids.
MANAGE_SORT = {
    "ref_no": at("ref_no"),
    "location": at("location", "name"),
    "code": at("location", "code"),
    "status": at("status"),
    "reason": at("reason"),
    "period_year": at("period_year"),
    "renews": at("renewal_of", "ref_no"),
    "my_role": at("my_role"),
    "created_by": at("created_by"),
    "progress": at("rated_count"),
    "highest_residual_level": ranked(LEVELS, "highest_residual_level"),
    "due_date": lambda row: row.get("due_date") or row.get("renewal_date"),
    "next_step": at("next_step"),
    "updated_at": at("updated_at"),
}


REVISION_STATES = ("need_revision", "in_revision")


def _list_filters() -> dict:
    """Manage's filters (the list and its Excel export)."""
    level = request.args.get("level") or None
    status = request.args.get("status") or None
    state = request.args.get("state") or None
    awaiting_me = request.args.get("awaiting", "").lower() == "me"
    return dict(
        # Need revision and In revision are rejected drafts (as SCCA's status filter).
        status=status if status in (*STATUSES, *REVISION_STATES) else None,
        # Manage's Status filter: Draft (never rejected), Need revision or In revision.
        state=state if state in ("draft", *REVISION_STATES) else None,
        awaiting_user=current_user() if awaiting_me else None,
        viewer=current_user(),
        permissions=current_permissions(),
        mine=request.args.get("mine", "").lower() in ("1", "true", "yes"),
        kind=require_kind(kind_arg()),
        q=request.args.get("q", "").strip() or None,
        location_id=request.args.get("location_id", type=int),
        year=request.args.get("year", type=int),
        level=level if level in LEVELS else None,
        reason=request.args.get("reason") if request.args.get("reason") in REASONS else None,
    )


@api_bp.get("/ra/assessments")
@require_permission(*ANY_ACCESS)
def ra_list_assessments():
    filters = _list_filters()
    mine = filters["mine"]
    serialise = manage_row if mine else summary
    if sort_requested(MANAGE_SORT):
        # Every column sorts, as SCCA's Manage: the derived ones (My role, Next step) too.
        rows = db.session.scalars(assessments.assessments_query(**filters)).all()
        return jsonify(page_rows(sorted_rows([serialise(a) for a in rows], MANAGE_SORT), 20))
    page = assessments.list_assessments(
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
        **filters,
    )
    return jsonify(
        items=[serialise(a) for a in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.get("/ra/assessments/export.xlsx")
@require_permission(*ANY_ACCESS)
def ra_export_assessments():
    """Manage as Excel (every row of the filters, in the table's order), as SCCA's."""
    filters = _list_filters()
    rows = db.session.scalars(assessments.assessments_query(**filters)).all()
    serialised = [{**manage_row(a), "a": a} for a in rows]
    if sort_requested(MANAGE_SORT):
        serialised = sorted_rows(serialised, MANAGE_SORT)
    kind = filters["kind"]
    described = [
        f"{label} {value}"
        for label, value in (
            ("Status", filters["state"] or filters["status"]),
            ("Level", filters["level"]),
            ("Reason", REASONS.get(filters["reason"]) if filters["reason"] else None),
            ("Year", filters["year"]),
            ("Search", filters["q"]),
        )
        if value
    ]
    content, count = monitoring.write_workbook(
        kind,
        "Manage",
        "; ".join(described) or "No filters",
        monitoring.manage_columns(kind),
        serialised,
    )
    audit.record("ra.monitoring_exported", current_user(), detail={"view": "manage", "rows": count})
    db.session.commit()
    prefix = monitoring.MODULE_TITLES.get(kind, "RA").replace(" ", "-")
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{prefix}-manage-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


@api_bp.post("/ra/assessments")
@require_permission(*ANY_EDIT)
def ra_create_assessment():
    data = body(AssessmentCreate)
    location = db.session.get(RaLocation, data.location_id)
    kind = require_kind(location.kind if location else "head_office", "edit")
    version = require_version(kind)
    if location is not None:
        # As SCCA's: an Annual review or a Structural change follows the location's final RA
        # while no other RA of it is open (a Structural change not when the renewal is overdue),
        # on a location the access scope opens. Left out, the reason is Annual review when the
        # location has a final RA.
        has_final = any(row.status == "approved" for row in location.assessments)
        reason = data.reason or ("annual_review" if has_final else None)
        scope.check_pick(location, reason, current_user(), current_permissions())
    # The assessment date: from 1 January of this year to today, whatever the reason.
    problem = assessments.assessment_date_problem(data.assessment_date)
    if problem:
        raise ValidationFailed({"assessment_date": problem})
    assessment = assessments.create(data, version, current_user())
    return jsonify(detail(assessment)), 201


@api_bp.post("/ra/assessments/new-building")
@require_permission(*ANY_EDIT)
def ra_create_new_building_assessment():
    """RA › New with the reason New building: the building (waiting for approval), its map pin,
    emergency contacts, occupants, recovery team and call tree, and the RA are saved together,
    or nothing is."""
    data = body(NewBuildingAssessmentCreate)
    version = require_version(require_kind(data.location.kind, "edit"))
    problem = assessments.assessment_date_problem(data.assessment_date)
    if problem:
        raise ValidationFailed({"assessment_date": problem})
    assessment = assessments.create_with_building(data, version, current_user())
    return jsonify(detail(assessment)), 201


@api_bp.post("/ra/assessments/<int:assessment_id>/move-version")
@require_permission(*ANY_EDIT)
def ra_move_version(assessment_id: int):
    """Move a draft to the active configuration version of its kind, as SCCA's. Ratings of a
    hazard the new version no longer has, and signers who may no longer sign a step, are cleared
    and listed in `cleared`."""
    assessment = get_editable(assessment_id)
    version = require_version(assessment.formula_version.kind)
    cleared = assessments.move_version(assessment, version, current_user())
    return jsonify({**detail(assessment), "cleared": cleared})


@api_bp.get("/ra/assessments/<int:assessment_id>")
@require_permission(*ANY_ACCESS)
def ra_get_assessment(assessment_id: int):
    return jsonify(detail(get_assessment(assessment_id)))


REPORT_FORMATS = {
    "xlsx": (reports.build_excel, reports.excel.MIME_TYPE),
    "pdf": (reports.build_pdf, reports.pdf.MIME_TYPE),
}


@api_bp.get("/ra/assessments/<int:assessment_id>/signoff-history.xlsx")
@require_permission(*ANY_ACCESS)
def ra_download_signoff_history(assessment_id: int):
    """The sign-off history as an Excel sheet, oldest first: for whoever can open the RA (the
    assessment's own access check), RA and RA Branch alike."""
    assessment = get_assessment(assessment_id)
    content, filename = signoff_export.build(assessment, current_user())
    return send_file(
        BytesIO(content),
        mimetype=signoff_export.MIME_TYPE,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


@api_bp.get("/ra/assessments/<int:assessment_id>/report.<fmt>")
@require_permission(*ANY_ACCESS)
def ra_download_report(assessment_id: int, fmt: str):
    """The approved assessment as the filled official workbook (.xlsx) or as a PDF."""
    if fmt not in REPORT_FORMATS:
        abort(404)
    assessment = get_assessment(assessment_id)
    if assessment.status != "approved":
        raise Conflict("Reports can be downloaded once every signer has approved the assessment.")
    build, mimetype = REPORT_FORMATS[fmt]
    filename = reports.report_filename(reports.build_report_data(assessment), fmt)
    return send_file(
        BytesIO(build(assessment)),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


@api_bp.put("/ra/assessments/<int:assessment_id>")
@require_permission(*ANY_EDIT)
def ra_update_assessment(assessment_id: int):
    assessment = get_editable(assessment_id)
    data = body(AssessmentUpdate)
    if "reason" in data.model_fields_set and data.reason != assessment.reason:
        scope.check_pick(
            assessment.location,
            data.reason,
            current_user(),
            current_permissions(),
            own_id=assessment.id,
        )
    # A changed date: from 1 January of this year to today. A draft kept with a date outside
    # it can still be saved as it is; submitting it asks for the date to be fixed.
    fields = data.model_fields_set
    if "assessment_date" in fields and data.assessment_date != assessment.assessment_date:
        problem = assessments.assessment_date_problem(data.assessment_date)
        if problem:
            raise ValidationFailed({"assessment_date": problem})
    return jsonify(detail(assessments.update(assessment, data, current_user())))


@api_bp.put("/ra/assessments/<int:assessment_id>/ratings")
@require_permission(*ANY_EDIT)
def ra_set_ratings(assessment_id: int):
    assessment = get_editable(assessment_id)
    data = body(RatingsIn)
    return jsonify(detail(assessments.set_ratings(assessment, data.ratings, current_user())))


@api_bp.post("/ra/assessments/<int:assessment_id>/submit")
@require_permission(*ANY_EDIT)
def ra_submit_assessment(assessment_id: int):
    assessment = get_editable(assessment_id)
    complete = assessments.evaluate(assessment).summary.complete
    signoff.submit(assessment, complete, current_user())
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/approve")
@require_permission(*ANY_ACCESS)
def ra_approve_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    data = body(ApproveIn)
    try:
        signoff.approve(assessment, data.comment, current_user(), current_permissions())
    except signoff.NotAllowed:
        abort(403)
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/return")
@require_permission(*ANY_ACCESS)
def ra_return_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id)
    data = body(ReturnIn)
    try:
        signoff.return_to_draft(assessment, data.comment, current_user(), current_permissions())
    except signoff.NotAllowed:
        abort(403)
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/comments")
@require_permission(*ANY_ACCESS)
def ra_add_comment(assessment_id: int):
    """A review comment on one tab while the RA is in approval, as SCCA's: the signers and BCM
    comment on Sign-off, the current step's signer on every tab when that step has comments on
    every tab; the assessor and the LICOM only read them."""
    assessment = get_assessment(assessment_id)
    data = body(CommentIn)
    comments.add(assessment, current_user(), current_permissions(), data.tab, data.body)
    return jsonify(detail(assessment)), 201


@api_bp.post("/ra/assessments/<int:assessment_id>/accept-revision")
@require_permission(*ANY_ACCESS)
def ra_accept_revision(assessment_id: int):
    """The assessor accepts a return for revision: Need revision becomes In revision, the RA
    can be changed again and the daily reminders stop."""
    assessment = get_assessment(assessment_id)
    try:
        signoff.accept_revision(assessment, current_user())
    except signoff.NotAllowed:
        abort(403)
    return jsonify(detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/nudge")
@require_permission(*ANY_MANAGE)
def ra_nudge_assessment(assessment_id: int):
    """BCM board: email the signer of the waiting step now. It counts as a reminder."""
    assessment = get_assessment(assessment_id)
    if assessment.status != "in_signoff":
        raise Conflict("Only an assessment in sign-off can be nudged.")
    sent = reminders.nudge(assessment, current_user())
    return jsonify(sent=sent, assessment=detail(assessment))


def _in_signoff(assessment_id: int):
    assessment = get_assessment(assessment_id, "manage")
    if assessment.status != "in_signoff":
        raise Conflict("This assessment is no longer in sign-off.")
    return assessment


@api_bp.post("/ra/assessments/<int:assessment_id>/change-signer")
@require_permission(*ANY_MANAGE)
def ra_change_signer(assessment_id: int):
    """BCM board: hand the waiting step to another user, with a reason."""
    assessment = _in_signoff(assessment_id)
    data = body(ChangeSignerIn)
    try:
        sent = signoff.change_signer(
            assessment, current_user(), data.user_id, data.reason, current_permissions()
        )
    except signoff.NotAllowed:
        abort(403)
    return jsonify(sent=sent, assessment=detail(assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/approve-on-behalf")
@require_permission(*ANY_MANAGE)
def ra_approve_on_behalf(assessment_id: int):
    """BCM board: approve the waiting step for its signer (multipart: reason and file)."""
    assessment = _in_signoff(assessment_id)
    upload = request.files.get("file")
    data = upload.read(ATTACHMENT_MAX_BYTES + 1) if upload else b""
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    reason = request.form.get("reason")
    if reason and len(reason) > 2_000:
        raise ValidationFailed({"reason": "Use 2,000 characters or fewer."})
    try:
        sent = signoff.approve_on_behalf(
            assessment,
            current_user(),
            reason,
            upload.filename if upload else "",
            data,
            current_permissions(),
        )
    except signoff.NotAllowed:
        abort(403)
    return jsonify(sent=sent, assessment=detail(assessment))


@api_bp.get("/ra/assessments/<int:assessment_id>/attachments/<int:attachment_id>")
@require_permission(*ANY_ACCESS)
def ra_attachment(assessment_id: int, attachment_id: int):
    """The evidence of an approval on the signer's behalf."""
    assessment = get_assessment(assessment_id)
    row = db.session.get(RaAttachment, attachment_id)
    if row is None or row.assessment_id != assessment.id:
        abort(404)
    response = send_file(
        BytesIO(row.data),
        mimetype=row.content_type,
        as_attachment=True,
        download_name=row.filename,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.delete("/ra/assessments/<int:assessment_id>")
@require_permission(*ANY_EDIT, *ANY_MANAGE)
def ra_delete_assessment(assessment_id: int):
    assessment = get_assessment(assessment_id, ("edit", "manage"))
    if not can_delete(assessment, assessments):
        abort(403)
    assessments.delete(assessment, current_user())
    return "", 204
