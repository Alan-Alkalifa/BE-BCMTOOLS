"""BIANCA Manage: the list, and create / read / edit / delete of a BIA draft, plus the
masters the form picks from (application systems and office locations, from the database)."""

from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Conflict, HTTPException

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaAttachment, BiancaSharedLink, BiancaSignoff, User
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import (
    AssessmentIn,
    BulkNudgeIn,
    DecisionIn,
    EmailActionIn,
    ReassignIn,
)
from ...services.auth import ratelimit
from ...services.bcp import plans as bcp_plans
from ...services.bianca import (
    activity,
    approval,
    assessments,
    attachments,
    comments,
    config,
    export,
    lookups,
    period,
    renewal,
    report_pdf,
    report_xlsx,
    shared,
    submit,
    windows,
)
from ...services.bianca import calculator as calc
from .. import api_bp


def _body():
    return AssessmentIn.model_validate(request.get_json(silent=True) or {})


def _get(bia_id: int, edit: bool = False) -> BiancaAssessment:
    bia = db.session.get(BiancaAssessment, bia_id)
    if bia is None or not assessments.can_view(bia, current_user(), current_permissions()):
        abort(404)
    if edit:
        if assessments.is_owner(bia, current_user()) and bia.status == "cancelled":
            raise Conflict("This BIA was cancelled after its unit closed in the organization.")
        if assessments.is_owner(bia, current_user()) and bia.status != "draft":
            raise Conflict("Only a draft can be changed.")
        if not assessments.can_edit(bia, current_user()):
            abort(403)
        windows.ensure_editable(bia)
    return bia


def _detail(bia: BiancaAssessment) -> dict:
    return assessments.detail(bia, current_user(), current_permissions())


def _configuration():
    assessment_id = request.args.get("assessment_id", type=int)
    return config.load(_get(assessment_id)) if assessment_id else config.load()


@api_bp.get("/bianca/assessments")
@require_permission("bianca.access")
def bianca_list_assessments():
    query = assessments.visible_to(
        db.select(BiancaAssessment), current_user(), current_permissions()
    )
    user = current_user()
    status = request.args.get("status")
    statuses = [status] if status in c.STATUSES else []
    if statuses:
        query = query.where(BiancaAssessment.status.in_(statuses))
    if request.args.get("mine") in {"1", "true"}:
        query = query.where(BiancaAssessment.created_by_id == user.id)
    if request.args.get("scope") == "manage":
        # Manage: drafts owned/coordinated by you, and your Group's (read only).
        mine = assessments.owner_filter(user.id)
        if user.org_group:
            mine = mine | (
                (BiancaAssessment.directorate == user.directorate)
                & (BiancaAssessment.sub_directorate == user.sub_directorate)
                & (BiancaAssessment.org_group == user.org_group)
            )
        query = query.where(mine)
    if request.args.get("input_method") in {"web", "excel"}:
        query = query.where(BiancaAssessment.input_method == request.args["input_method"])
    state = request.args.get("state")
    # Returned for changes: a draft with a rejected sign-off step (BiancaAssessment.in_revision).
    returned = (
        db.select(BiancaSignoff.id)
        .where(
            BiancaSignoff.assessment_id == BiancaAssessment.id,
            BiancaSignoff.status == "rejected",
        )
        .exists()
    )
    if state == "returned":
        query = query.where(BiancaAssessment.status == "draft", returned)
    elif state == "renewal":
        query = query.where(BiancaAssessment.renewal_of_id.is_not(None))
    elif state == "new":
        query = query.where(~returned, BiancaAssessment.renewal_of_id.is_(None))
    if request.args.get("role") == "owner":
        query = query.where(assessments.owner_filter(user.id))
    elif request.args.get("role") == "group":
        query = query.where(assessments.non_owner_filter(user.id))
    if q := request.args.get("q", "").strip():
        term = f"%{q}%"
        query = query.where(
            BiancaAssessment.ref_no.ilike(term)
            | BiancaAssessment.org_group.ilike(term)
            | BiancaAssessment.sub_directorate.ilike(term)
            | BiancaAssessment.directorate.ilike(term)
        )
    sortable = {
        "ref_no": BiancaAssessment.ref_no,
        "org_group": BiancaAssessment.org_group,
        "updated_at": BiancaAssessment.updated_at,
        "created_at": BiancaAssessment.created_at,
    }
    column = sortable.get(request.args.get("sort", ""), BiancaAssessment.updated_at)
    order = column.asc() if request.args.get("dir") == "asc" else column.desc()
    page = db.paginate(
        query.order_by(order, BiancaAssessment.id.desc()),
        page=request.args.get("page", 1, type=int),
        per_page=min(request.args.get("per_page", 20, type=int), 100),
        error_out=False,
    )
    return jsonify(
        items=[assessments.manage_row(row, user) for row in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.post("/bianca/assessments")
@require_permission("bianca.create")
def bianca_create_assessment():
    bia = assessments.create(_body(), current_user())
    activity.log(bia, "created", current_user(), mirror_audit=False)
    activity.record("created", bia, current_user(), status_to=bia.status)
    db.session.commit()
    return jsonify(_detail(bia)), 201


@api_bp.get("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_get_assessment(bia_id: int):
    return jsonify(_detail(_get(bia_id)))


@api_bp.put("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_update_assessment(bia_id: int):
    bia = _get(bia_id, edit=True)
    before = activity.snapshot(bia)
    category_before = calc.highest_category([fn.category for fn in bia.functions])
    assessments.update(bia, _body(), current_user())
    activity.log(bia, "saved", current_user())
    activity.log_changes(bia, current_user(), before, category_before)
    db.session.commit()
    return jsonify(_detail(bia))


@api_bp.delete("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_delete_assessment(bia_id: int):
    bia = _get(bia_id, edit=True)
    activity.record("deleted", bia, current_user(), status_from=bia.status, status_to="deleted")
    assessments.delete(bia)
    db.session.commit()
    return "", 204


@api_bp.post("/bianca/assessments/<int:bia_id>/submit")
@require_permission("bianca.access")
def bianca_submit_assessment(bia_id: int):
    """Sends a complete draft to approval (422 while anything required is empty). `bcp_required`:
    the business functions in a category the BCP configuration's scope requires (Business
    Critical by default), so the form tells the coordinator a BCP follows once the BIA is final
    (MoM 14 Dec); null when there are none."""
    bia = _get(bia_id)
    try:
        submit.submit(bia, current_user())
    except ValidationFailed as err:
        activity.record_failure(
            "submitted",
            bia,
            current_user(),
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    db.session.commit()
    return jsonify({**_detail(bia), "bcp_required": _bcp_required(bia)})


def _bcp_required(bia: BiancaAssessment) -> dict | None:
    """The functions that make the Group need a BCP: those in BCP > Manage's required categories
    (`bcp.plans.critical_count`). The BCP itself is made from the final BIA only."""
    categories = bcp_plans.required_categories()
    names = [fn.name for fn in bia.functions if fn.category in categories]
    if not names:
        return None
    return {"categories": categories, "functions": len(names), "names": names}


# --- RA Questionnaire: the Group's organisation structure ---------------------------------


@api_bp.post("/bianca/assessments/<int:bia_id>/org-structure")
@require_permission("bianca.access")
def bianca_upload_org_structure(bia_id: int):
    """Attach the Group's current organisation structure to a draft. The one it had stays in the
    BIA's history of files (MoM 9 Dec)."""
    bia = _get(bia_id, edit=True)
    upload = request.files.get("file")
    filename = upload.filename if upload else None
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    if len(data) > attachments.MAX_BYTES:
        message = "Use a file of 10 MB or less."
        activity.record_failure(
            "attached",
            bia,
            current_user(),
            filename=filename,
            error=message,
            persist=True,
        )
        raise ValidationFailed({"file": message})
    old = attachments.org_structure(bia)
    try:
        row = attachments.store_org_structure(bia, current_user(), filename, data)
    except ValidationFailed as err:
        activity.record_failure(
            "attached",
            bia,
            current_user(),
            filename=filename,
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    activity.log(bia, "attached", current_user(), row.filename, mirror_audit=False)
    activity.record(
        "attached",
        bia,
        current_user(),
        filename=row.filename,
        replaced=old.filename if old else None,
        attachment_id=row.id,
    )
    db.session.commit()
    return jsonify(_detail(bia))


@api_bp.get("/bianca/assessments/<int:bia_id>/org-structure")
@require_permission("bianca.access")
def bianca_org_structure(bia_id: int):
    """Download the organisation structure attached to a BIA."""
    bia = _get(bia_id)
    row = attachments.org_structure(bia)
    if row is None:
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


@api_bp.get("/bianca/assessments/<int:bia_id>/org-structure/<int:attachment_id>")
@require_permission("bianca.access")
def bianca_org_structure_version(bia_id: int, attachment_id: int):
    """Download one organisation structure the BIA had (current, replaced or removed)."""
    bia = _get(bia_id)
    row = attachments.org_structure_version(bia, attachment_id)
    if row is None:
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


@api_bp.delete("/bianca/assessments/<int:bia_id>/org-structure")
@require_permission("bianca.access")
def bianca_remove_org_structure(bia_id: int):
    """Remove the organisation structure from a draft (it stays in the BIA's history of files)."""
    bia = _get(bia_id, edit=True)
    old = attachments.remove_org_structure(bia, current_user())
    if old is not None:
        activity.log(bia, "detached", current_user(), old.filename, mirror_audit=False)
        activity.record(
            "detached", bia, current_user(), filename=old.filename, attachment_id=old.id
        )
    db.session.commit()
    return jsonify(_detail(bia))


# --- Export to the BIA workbook -------------------------------------------------------------


@api_bp.get("/bianca/assessments/<int:bia_id>/export")
@require_permission("bianca.access")
def bianca_export(bia_id: int):
    """The BIA written into the BIA workbook (Template BIA Ver 2.4): all its functions, or those
    numbered in `functions` (1-based, comma separated)."""
    bia = _get(bia_id)
    raw = request.args.get("functions", "").strip()
    try:
        numbers = [int(part) for part in raw.split(",") if part.strip()] if raw else None
    except ValueError:
        raise ValidationFailed({"functions": "Give the function numbers, e.g. 1,3."}) from None
    functions = export.pick_functions(bia, numbers)
    data = export.build_export(bia, numbers)
    activity.record(
        "workbook_exported", bia, current_user(), format="xlsx", functions=len(functions)
    )
    db.session.commit()
    return send_file(
        BytesIO(data),
        mimetype=export.MIME_TYPE,
        as_attachment=True,
        download_name=export.export_filename(bia, functions),
        max_age=0,
    )


@api_bp.get("/bianca/assessments/<int:bia_id>/report.xlsx")
@require_permission("bianca.access")
def bianca_report_xlsx(bia_id: int):
    """The BIA as an Excel report to calculate with (report_xlsx.py): all its functions, or those
    numbered in `functions` (1-based, comma separated). The workbook export is the Excel legacy."""
    bia = _get(bia_id)
    raw = request.args.get("functions", "").strip()
    try:
        numbers = [int(part) for part in raw.split(",") if part.strip()] if raw else None
    except ValueError:
        raise ValidationFailed({"functions": "Give the function numbers, e.g. 1,3."}) from None
    functions = export.pick_functions(bia, numbers)
    data = report_xlsx.build(bia, numbers)
    activity.record(
        "workbook_exported", bia, current_user(), format="report", functions=len(functions)
    )
    db.session.commit()
    return send_file(
        BytesIO(data),
        mimetype=report_xlsx.MIME_TYPE,
        as_attachment=True,
        download_name=report_xlsx.report_filename(bia, functions),
        max_age=0,
    )


# --- PDF report ------------------------------------------------------------------------------


@api_bp.get("/bianca/assessments/<int:bia_id>/report.pdf")
@require_permission("bianca.access")
def bianca_report_pdf(bia_id: int):
    """The whole BIA as a PDF: Sign off page, RA questionnaire, every business function (Part
    1 to 4) and where its approval stands."""
    bia = _get(bia_id)
    pdf_bytes = report_pdf.build_pdf(bia)
    activity.record("report_downloaded", bia, current_user(), format="pdf")
    db.session.commit()
    return send_file(
        BytesIO(pdf_bytes),
        mimetype=report_pdf.MIME_TYPE,
        as_attachment=True,
        download_name=report_pdf.filename(bia),
        max_age=0,
    )


# --- Renewal ---------------------------------------------------------------------------------


@api_bp.post("/bianca/assessments/<int:bia_id>/renew")
@require_permission("bianca.access")
def bianca_start_renewal(bia_id: int):
    """Start renewal: a new draft copied from this final BIA, owned by its owner (201)."""
    draft = renewal.start(_get(bia_id), current_user(), current_permissions())
    db.session.commit()
    return jsonify(_detail(draft)), 201


@api_bp.post("/bianca/assessments/<int:bia_id>/start-update")
@require_permission("bianca.access")
def bianca_start_update(bia_id: int):
    """Start an org-change update draft (-R1) from a Final BIA flagged Need Update (201)."""
    draft = renewal.start_update(_get(bia_id), _actor(), current_permissions())
    db.session.commit()
    return jsonify(_detail(draft)), 201


# --- Review comments -------------------------------------------------------------------------


@api_bp.get("/bianca/assessments/<int:bia_id>/comments")
@require_permission("bianca.access")
def bianca_comments(bia_id: int):
    bia = _get(bia_id)
    return jsonify(
        items=comments.comment_rows(bia), can_comment=comments.can_comment(bia, current_user())
    )


@api_bp.post("/bianca/assessments/<int:bia_id>/comments")
@require_permission("bianca.access")
def bianca_add_comment(bia_id: int):
    """An approver comments on one tab while the BIA is in approval."""
    bia = _get(bia_id)
    body = request.get_json(silent=True) or {}
    comments.add(bia, current_user(), str(body.get("tab") or ""), body.get("body"))
    db.session.commit()
    return jsonify(
        items=comments.comment_rows(bia), can_comment=comments.can_comment(bia, current_user())
    ), 201


# --- Approval -------------------------------------------------------------------------------


def _actor() -> User:
    user = current_user()
    if user is None:
        abort(401)
    return user


def _perms() -> set[str]:
    return set(current_permissions())


def _decision() -> DecisionIn:
    return DecisionIn.model_validate(request.get_json(silent=True) or {})


@api_bp.post("/bianca/assessments/<int:bia_id>/approve")
@require_permission("bianca.access")
def bianca_approve_assessment(bia_id: int):
    """The signer of the current step approves it: on to the next signer, or final."""
    bia = _get(bia_id)
    bia, email_sent = approval.approve(bia, _actor(), _decision().note)
    db.session.commit()
    return jsonify({**_detail(bia), "email_sent": email_sent})


@api_bp.post("/bianca/assessments/<int:bia_id>/reject")
@require_permission("bianca.access")
def bianca_reject_assessment(bia_id: int):
    """The signer of the current step returns the BIA to its BCM Coordinator for changes."""
    bia = _get(bia_id)
    bia, email_sent = approval.reject(bia, _actor(), _decision().note)
    db.session.commit()
    return jsonify({**_detail(bia), "email_sent": email_sent})


@api_bp.get("/bianca/approvals/email-action")
def bianca_inspect_email_action():
    """Verify an email-action token (read-only; safe against email link scanners)."""
    if not ratelimit.hit(ratelimit.client_key("bianca-email-action-get"), 60, 60):
        return (
            jsonify(error="too_many_requests", message="Too many requests. Try again shortly."),
            429,
        )
    token = request.args.get("token", "").strip()
    return jsonify(approval.inspect_email_action(token))


@api_bp.post("/bianca/approvals/email-action")
def bianca_execute_email_action():
    """Confirm Approve or Return for changes using a single-use signed email token."""
    if not ratelimit.hit(ratelimit.client_key("bianca-email-action-post"), 20, 60):
        return (
            jsonify(error="too_many_requests", message="Too many attempts. Try again shortly."),
            429,
        )
    data = EmailActionIn.model_validate(request.get_json(silent=True) or {})
    result = approval.execute_email_action(data.token, action=data.action, note=data.note)
    db.session.commit()
    return jsonify(result)


@api_bp.get("/bianca/approvals/email-action/export")
def bianca_export_email_action():
    """Download the BIA Excel workbook using a verified email-action token (no login needed)."""
    if not ratelimit.hit(ratelimit.client_key("bianca-email-action-export"), 30, 60):
        return (
            jsonify(error="too_many_requests", message="Too many requests. Try again shortly."),
            429,
        )
    token = request.args.get("token", "").strip()
    bia, signer = approval.export_from_email_action(token)
    functions = export.pick_functions(bia, None)
    data = export.build_export(bia, None)
    activity.record(
        "workbook_exported", bia, signer, format="xlsx", functions=len(functions), via="email"
    )
    db.session.commit()
    response = send_file(
        BytesIO(data),
        mimetype=export.MIME_TYPE,
        as_attachment=True,
        download_name=export.export_filename(bia, functions),
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _paged(rows: list[dict], default: int = 20):
    per_page = max(1, min(request.args.get("per_page", default, type=int), 100))
    page = max(1, request.args.get("page", 1, type=int))
    start = (page - 1) * per_page
    return jsonify(
        items=rows[start : start + per_page],
        page=page,
        per_page=per_page,
        total=len(rows),
        pages=(len(rows) + per_page - 1) // per_page,
    )


@api_bp.get("/bianca/approvals/inbox")
@require_permission("bianca.access")
def bianca_approvals_inbox():
    return _paged(approval.inbox(current_user()))


@api_bp.get("/bianca/approvals/upcoming")
@require_permission("bianca.access")
def bianca_approvals_upcoming():
    return _paged(approval.upcoming(current_user()), default=10)


@api_bp.get("/bianca/approvals/history")
@require_permission("bianca.access")
def bianca_approvals_history():
    action = request.args.get("action")
    rows = approval.history(
        current_user(),
        action if action in approval.HISTORY_ACTIONS else None,
        request.args.get("q", "").strip() or None,
    )
    return _paged(rows)


def _board_sort(rows: list[dict]) -> list[dict]:
    sort = request.args.get("sort")
    if not sort:
        return rows
    direction = request.args.get("dir") or request.args.get("direction") or "asc"
    reverse = direction.lower() == "desc"
    if sort in ("working_days_waiting", "reminders_sent"):
        return sorted(rows, key=lambda r: (r.get(sort) or 0, r["id"]), reverse=reverse)
    if sort == "level":
        order = {"ok": 0, "reminder": 1, "escalated": 2}
        return sorted(rows, key=lambda r: (order.get(r.get("level"), 0), r["id"]), reverse=reverse)
    if sort in ("waiting_since", "escalated_at"):
        with_val = [r for r in rows if r.get(sort)]
        without_val = [r for r in rows if not r.get(sort)]
        with_val.sort(key=lambda r: (r[sort], r["id"]), reverse=reverse)
        return with_val + without_val
    if sort == "highest_category":
        cat_order = {"Business Critical": 0, "Important": 1, "Others": 2}
        with_val = [r for r in rows if r.get("highest_category") in cat_order]
        without_val = [r for r in rows if r.get("highest_category") not in cat_order]
        with_val.sort(key=lambda r: (cat_order[r["highest_category"]], r["id"]), reverse=reverse)
        return with_val + without_val
    if sort in ("org_group", "ref_no", "step_title", "approver"):
        with_val = [r for r in rows if r.get(sort)]
        without_val = [r for r in rows if not r.get(sort)]
        with_val.sort(key=lambda r: (r[sort].lower(), r["id"]), reverse=reverse)
        return with_val + without_val
    return rows


@api_bp.get("/bianca/approvals/board")
@require_permission("bianca.approval.manage")
def bianca_approvals_board():
    actor = current_user()
    level = request.args.get("level")
    rows = approval.board(
        actor,
        step=request.args.get("step") or None,
        approver_id=request.args.get("approver_id", type=int),
        level=level if level in approval.WAIT_LEVELS else None,
        category=request.args.get("category") or None,
        q=request.args.get("q", "").strip() or None,
        include_steps=approval.is_admin(actor),
    )
    payload = _paged(_board_sort(rows))
    body = payload.get_json()
    body["steps"] = approval.board_step_options()
    return jsonify(body)


def _shared_link_or_404(link_id: int) -> BiancaSharedLink:
    link = db.session.get(BiancaSharedLink, link_id)
    if link is None:
        abort(404)
    return link


@api_bp.get("/bianca/approvals/shared/<int:link_id>")
@require_permission("bianca.access")
def bianca_shared_approval_detail(link_id: int):
    link = _shared_link_or_404(link_id)
    perms = _perms()
    user = _actor()
    is_signer = any(s.user_id == user.id for s in link.signoffs)
    is_submitter = user.id in {link.submitted_by_id, link.cancelled_by_id}
    if not (
        "bianca.approval.manage" in perms
        or "bianca.monitor.all" in perms
        or is_signer
        or is_submitter
    ):
        abort(403)
    return jsonify(shared.detail(link, user, perms))


@api_bp.post("/bianca/approvals/shared/<int:link_id>/approve")
@require_permission("bianca.access")
def bianca_shared_approval_approve(link_id: int):
    link = _shared_link_or_404(link_id)
    body = request.get_json(silent=True) or {}
    user = _actor()
    perms = _perms()
    shared.approve(link, user, perms, note=body.get("note"))
    db.session.commit()
    return jsonify(shared.detail(link, user, perms))


@api_bp.post("/bianca/approvals/shared/<int:link_id>/reject")
@require_permission("bianca.access")
def bianca_shared_approval_reject(link_id: int):
    link = _shared_link_or_404(link_id)
    body = request.get_json(silent=True) or {}
    user = _actor()
    perms = _perms()
    shared.reject(link, user, perms, reason=body.get("note"))
    db.session.commit()
    return jsonify(shared.detail(link, user, perms))


@api_bp.post("/bianca/approvals/shared/<int:link_id>/nudge")
@require_permission("bianca.approval.manage")
def bianca_shared_approval_nudge(link_id: int):
    link = _shared_link_or_404(link_id)
    user = _actor()
    link, email_sent = shared.nudge(link, user)
    db.session.commit()
    return jsonify({**shared.detail(link, user, _perms()), "email_sent": email_sent})


@api_bp.post("/bianca/approvals/shared/<int:link_id>/reassign")
@require_permission("bianca.approval.manage")
def bianca_shared_approval_reassign(link_id: int):
    link = _shared_link_or_404(link_id)
    data = ReassignIn.model_validate(request.get_json(silent=True) or {})
    user = _actor()
    link, email_sent = shared.reassign(link, user, data.user_id, data.reason, role=data.role)
    db.session.commit()
    return jsonify({**shared.detail(link, user, _perms()), "email_sent": email_sent})


@api_bp.post("/bianca/approvals/shared/<int:link_id>/approve-on-behalf")
@require_permission("bianca.approval.manage")
def bianca_shared_approval_approve_on_behalf(link_id: int):
    link = _shared_link_or_404(link_id)
    user = _actor()
    upload = request.files.get("file")
    filename = upload.filename if upload else ""
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    if len(data) > attachments.MAX_BYTES:
        message = "Use a file of 10 MB or less."
        current = next(
            (s for s in link.signoffs if s.seq == link.pending_step_seq and s.status == "pending"),
            None,
        )
        activity.record_failure(
            "shared_approved_on_behalf",
            link.source_assessment,
            user,
            role=current.role if current else None,
            attachment_name=filename or None,
            error=message,
            persist=True,
        )
        raise ValidationFailed({"file": message})
    try:
        link, email_sent = shared.approve_on_behalf(
            link,
            user,
            request.form.get("reason"),
            filename,
            data,
        )
    except ValidationFailed as err:
        current = next(
            (s for s in link.signoffs if s.seq == link.pending_step_seq and s.status == "pending"),
            None,
        )
        activity.record_failure(
            "shared_approved_on_behalf",
            link.source_assessment,
            user,
            role=current.role if current else None,
            attachment_name=filename or None,
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    db.session.commit()
    return jsonify({**shared.detail(link, user, _perms()), "email_sent": email_sent})


@api_bp.get("/bianca/approvals/<view>.xlsx")
@require_permission("bianca.access")
def bianca_approvals_export(view: str):
    """Export BIANCA approval inbox, history or BCM board as an Excel workbook."""
    if view not in ("inbox", "history", "board"):
        abort(404)
    from ...services.bianca import monitoring as bia_monitoring

    if view == "board":
        if "bianca.approval.manage" not in current_permissions():
            abort(403)
        level = request.args.get("level")
        rows = _board_sort(
            approval.board(
                current_user(),
                step=request.args.get("step") or None,
                approver_id=request.args.get("approver_id", type=int),
                level=level if level in approval.WAIT_LEVELS else None,
                category=request.args.get("category") or None,
                q=request.args.get("q", "").strip() or None,
            )
        )
        level_labels = {"ok": "On track", "reminder": "Reminder due", "escalated": "Escalated"}
        columns = [
            ("Group", "text"),
            ("BIA ref. no.", "text"),
            ("Category", "text"),
            ("Current approval step", "text"),
            ("Approver", "text"),
            ("Status", "text"),
            ("Assess since", "date"),
            ("Assess days", "int"),
            ("Reminders sent", "int"),
            ("Escalated on", "date"),
        ]
        data_rows = [
            [
                r.get("org_group"),
                r.get("ref_no"),
                r.get("highest_category"),
                r.get("step_title"),
                r.get("approver"),
                level_labels.get(r.get("level") or "", r.get("level")),
                bia_monitoring._iso_date(r.get("waiting_since")),
                r.get("working_days_waiting"),
                r.get("reminders_sent"),
                bia_monitoring._iso_date(r.get("escalated_at")),
            ]
            for r in rows
        ]
        content = bia_monitoring._render_xlsx(
            "BIA BCM approval board",
            "Filters: BCM board",
            f"{len(rows)} BIAs in approval",
            columns,
            data_rows,
        )
    elif view == "history":
        action = request.args.get("action")
        rows = approval.history(
            current_user(),
            action if action in approval.HISTORY_ACTIONS else None,
            request.args.get("q", "").strip() or None,
        )
        columns = [
            ("Decided on", "text"),
            ("Group", "text"),
            ("BIA ref. no.", "text"),
            ("Directorate", "text"),
            ("Action", "text"),
            ("Approval step", "text"),
            ("Note", "text"),
            ("Status now", "text"),
        ]
        data_rows = [
            [
                (r.get("at") or "")[:19].replace("T", " ") or None,
                (r.get("assessment") or {}).get("org_group"),
                (r.get("assessment") or {}).get("ref_no"),
                (r.get("assessment") or {}).get("directorate"),
                r.get("action"),
                r.get("role_title"),
                r.get("note"),
                (
                    "in revision"
                    if (r.get("assessment") or {}).get("in_revision")
                    and (r.get("assessment") or {}).get("status") == "draft"
                    else ((r.get("assessment") or {}).get("status") or "").replace("_", " ")
                ),
            ]
            for r in rows
        ]
        content = bia_monitoring._render_xlsx(
            "BIA My approval history",
            f"Action: {action or 'all'}",
            f"{len(rows)} events",
            columns,
            data_rows,
        )
    else:
        rows = approval.inbox(current_user())
        columns = [
            ("Group", "text"),
            ("BIA ref. no.", "text"),
            ("Directorate", "text"),
            ("Functions", "int"),
            ("Category", "text"),
            ("My step", "text"),
            ("Submitted date", "date"),
            ("Submitted by", "text"),
            ("Assess days", "int"),
        ]
        data_rows = [
            [
                r.get("org_group"),
                r.get("ref_no"),
                r.get("directorate"),
                r.get("functions"),
                r.get("highest_category"),
                r.get("my_step_title") or r.get("step_title"),
                bia_monitoring._iso_date(r.get("submitted_at")),
                r.get("submitted_by"),
                r.get("working_days_waiting"),
            ]
            for r in rows
        ]
        content = bia_monitoring._render_xlsx(
            "BIA My approval inbox",
            "Waiting for my sign-off",
            f"{len(rows)} BIAs",
            columns,
            data_rows,
        )
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"BIA-approval-{view}.xlsx",
        max_age=0,
    )


@api_bp.post("/bianca/assessments/<int:bia_id>/nudge")
@require_permission("bianca.approval.manage")
def bianca_nudge_assessment(bia_id: int):
    bia = db.get_or_404(BiancaAssessment, bia_id)
    bia, email_sent = approval.nudge(bia, _actor())
    db.session.commit()
    return jsonify({**_detail(bia), "email_sent": email_sent})


@api_bp.post("/bianca/approvals/nudge")
@require_permission("bianca.approval.manage")
def bianca_bulk_nudge():
    """BCM board > Send reminder (n): same rules as one reminder."""
    data = BulkNudgeIn.model_validate(request.get_json(silent=True) or {})
    sent, skipped, failed = [], [], []
    actor = _actor()
    for bia_id in dict.fromkeys(data.assessment_ids):
        bia = db.session.get(BiancaAssessment, bia_id)
        if bia is None:
            skipped.append({"id": bia_id, "reason": "Not found."})
            continue
        item = {"id": bia.id, "ref_no": bia.ref_no}
        try:
            _, email_sent = approval.nudge(bia, actor)
            db.session.commit()
        except HTTPException as error:
            db.session.rollback()
            skipped.append({**item, "reason": error.description})
            continue
        (sent if email_sent else failed).append(item)
    for link_id in dict.fromkeys(data.shared_link_ids):
        link = db.session.get(BiancaSharedLink, link_id)
        if link is None:
            skipped.append({"id": link_id, "kind": "shared", "reason": "Not found."})
            continue
        src = link.source_assessment
        item = {"id": link.id, "kind": "shared", "ref_no": src.ref_no if src else f"#{link.id}"}
        try:
            _, email_sent = shared.nudge(link, actor)
            db.session.commit()
        except HTTPException as error:
            db.session.rollback()
            skipped.append({**item, "reason": error.description})
            continue
        (sent if email_sent else failed).append(item)
    return jsonify(sent=sent, skipped=skipped, failed=failed)


@api_bp.post("/bianca/assessments/<int:bia_id>/reassign")
@require_permission("bianca.approval.manage")
def bianca_reassign_assessment(bia_id: int):
    bia = db.get_or_404(BiancaAssessment, bia_id)
    data = ReassignIn.model_validate(request.get_json(silent=True) or {})
    bia, email_sent = approval.reassign(bia, _actor(), data.user_id, data.reason, role=data.role)
    db.session.commit()
    return jsonify({**_detail(bia), "email_sent": email_sent})


@api_bp.post("/bianca/assessments/<int:bia_id>/approve-on-behalf")
@require_permission("bianca.approval.manage")
def bianca_approve_on_behalf(bia_id: int):
    bia = db.get_or_404(BiancaAssessment, bia_id)
    actor = _actor()
    upload = request.files.get("file")
    filename = upload.filename if upload else ""
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    if len(data) > attachments.MAX_BYTES:
        message = "Use a file of 10 MB or less."
        activity.record_failure(
            "approved_on_behalf",
            bia,
            actor,
            role=bia.pending_role,
            attachment_name=filename or None,
            error=message,
            persist=True,
        )
        raise ValidationFailed({"file": message})
    try:
        bia, email_sent = approval.approve_on_behalf(
            bia,
            actor,
            request.form.get("reason"),
            filename,
            data,
        )
    except ValidationFailed as err:
        activity.record_failure(
            "approved_on_behalf",
            bia,
            actor,
            role=bia.pending_role,
            attachment_name=filename or None,
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    db.session.commit()
    return jsonify({**_detail(bia), "email_sent": email_sent})


@api_bp.get("/bianca/assessments/<int:bia_id>/attachments/<int:attachment_id>")
@require_permission("bianca.access")
def bianca_attachment(bia_id: int, attachment_id: int):
    bia = _get(bia_id)
    row = db.session.get(BiancaAttachment, attachment_id)
    if row is None or row.assessment_id != bia.id:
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


@api_bp.post("/bianca/calculate")
@require_permission("bianca.access")
def bianca_calculate():
    """What the workbook works out from what is typed so far, without saving: the form shows it
    live (category, DAAT with its warnings, total staff, loss totals)."""
    data = _body()
    cfg = _configuration()
    config.validate_content(data, cfg)
    out_functions = []
    for fn in data.functions or []:
        rows = []
        for row in fn.it_dependencies:
            app = lookups.application_by_id(row.application_id)
            rto = app.rto_hours if app else row.rto
            result = calc.daat(fn.expected_mtd, rto, row.backlog_hours, cfg)
            rows.append(
                {
                    "daat_hours": result.hours,
                    "warnings": result.warnings,
                    "rto_reaches_mtd": calc.rto_reaches_mtd(fn.expected_mtd, rto, cfg),
                    "gaps_required": calc.workaround_gap_required(
                        fn.expected_mtd, rto, row.workaround, row.system_usage, cfg
                    ),
                }
            )
        # Part 2b: why each upstream / downstream needs a justification (none: it doesn't).
        dependencies = [
            {
                side: calc.dependency_needs_justification(
                    fn.planned_capacity,
                    fn.expected_mtd,
                    getattr(row, f"{side}_capacity"),
                    getattr(row, f"{side}_mtd"),
                    cfg,
                )
                for side in ("up", "down")
            }
            for row in fn.dependencies
        ]
        out_functions.append(
            {
                "dependencies": dependencies,
                "category": calc.category_for(fn.expected_mtd, cfg),
                "recommended_suggested_mtd": calc.suggested_for_impact(fn, cfg),
                "within_suggested_mtd": calc.mtd_within_suggested(
                    fn.expected_mtd, fn.suggested_mtd, cfg
                ),
                "it_dependencies": rows,
            }
        )
    totals = calc.loss_totals([fn.loss or [] for fn in data.functions or []], cfg)
    return jsonify(
        functions=out_functions,
        total_staff=calc.total_staff(
            data.personnel_counts
            if data.personnel_counts is not None
            else {name: getattr(data, name) for name in c.STAFF_GRADES}
        ),
        loss_totals=totals,
        loss_alerts=[calc.loss_alert(v, cfg) for v in totals],
    )


@api_bp.get("/bianca/lookups")
@require_permission("bianca.access")
def bianca_lookups():
    """The workbook's drop-down lists. Application systems and locations are separate
    endpoints: they come from the database."""
    cfg = _configuration()
    payload = dict(cfg.payload)
    payload["staff_grades"] = cfg.STAFF_GRADES
    payload["list_items"] = {
        key: [item for item in items if item["active"]]
        for key, items in config.list_items(payload).items()
    }
    signer_ids = [s["user_id"] for s in cfg.SIGNOFF_STEPS]
    if assessment_id := request.args.get("assessment_id", type=int):
        signer_ids.extend((_get(assessment_id).signoff_users or {}).values())
    return jsonify(
        **payload,
        personnel_grades=cfg.GRADES,
        # it_slots / dependency_slots are the workbook's rows a function; the web takes up to these.
        max_it_systems=c.MAX_IT_SYSTEMS,
        max_dependency_rows=c.MAX_DEPENDENCY_ROWS,
        config_version_id=cfg.version_id,
        config_version=cfg.code,
        signer_profiles=config.signer_profiles(signer_ids),
        signoff_roles=[{"code": r, "title": cfg.ROLE_TITLES[r]} for r in cfg.SIGNOFF_ROLES],
        statuses=c.STATUSES,
        organisation={
            "directorate": current_user().directorate,
            "sub_directorate": current_user().sub_directorate,
            "org_group": current_user().org_group,
        },
        # Only these users pick the Group of a BIA; the others' BIA is their own Group's.
        can_pick_group=assessments.picks_any_group(current_user()),
        # Part 2b's upstream / downstream names: the workbook's Master Group sheet.
        org_groups=lookups.org_options_groups(),
    )


@api_bp.get("/bianca/applications")
@require_permission("bianca.access")
def bianca_applications():
    rows = lookups.applications(request.args.get("q"))
    return jsonify(items=[lookups.application_dict(row) for row in rows])


@api_bp.get("/bianca/locations")
@require_permission("bianca.access")
def bianca_locations():
    rows = lookups.locations(request.args.get("q"))
    return jsonify(items=[lookups.location_dict(row) for row in rows])


@api_bp.get("/bianca/org-options")
@require_permission("bianca.access")
def bianca_org_options():
    """The organisation from the database as cascading lists: all directorates, the sub
    directorates of `directorate` and the groups of `directorate` + `sub_directorate`."""
    return jsonify(
        lookups.org_options(
            request.args.get("directorate", "").strip() or None,
            request.args.get("sub_directorate", "").strip() or None,
        )
    )


@api_bp.get("/bianca/org-unit")
@require_permission("bianca.access")
def bianca_org_unit():
    """What Master data > Organization structure says of a Group: its description (null when
    it has none, and the BIA's Group description is typed)."""
    return jsonify(
        description=lookups.org_description(
            *(request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS)
        )
    )


@api_bp.get("/bianca/org-period")
@require_permission("bianca.access")
def bianca_org_period():
    """One BIA a Group a period (period.py): the period a BIA started today would have (the
    open assessment window's run, or the calendar year; null when its window is closed) and the
    BIA the Group already has in it, so the form says so before anything is typed.
    `assessment_id`: that BIA isn't counted. `taken.can_delete`: the user may delete it (a draft
    of theirs whose window is still open), so New BIA offers Delete and opens the form after it
    (MoM 14 Dec); `taken.created_by`: whom to ask otherwise."""
    org = tuple(request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS)
    exclude = request.args.get("assessment_id", type=int)
    upcoming = period.upcoming(org, period.today())  # type: ignore[arg-type]
    other = period.other_bia(org, upcoming, exclude) if upcoming else None  # type: ignore[arg-type]
    taken = None
    if other is not None:
        taken = {
            "id": other.id,
            "ref_no": other.ref_no,
            "status": other.status,
            "created_by": other.created_by.display_name if other.created_by else None,
            "can_delete": assessments.can_edit(other, current_user())
            and not windows.is_closed(other),
        }
    return jsonify(
        period=upcoming.label if upcoming else None,
        period_detail=upcoming.as_dict() if upcoming else None,
        taken=taken,
        message=period.problem(org, upcoming, exclude) if other else None,  # type: ignore[arg-type]
    )


@api_bp.get("/bianca/main-location")
@require_permission("bianca.access")
def bianca_main_location():
    """Where a Group works, from the database (the form fills Main location with it):
    `location` null when nothing is known."""
    found = lookups.main_location(
        *(request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS)
    )
    if found is None:
        return jsonify(location=None, floor=None, source=None)
    row, floor, source = found
    return jsonify(location=lookups.location_dict(row), floor=floor, source=source)


@api_bp.get("/bianca/people")
@require_permission("bianca.access")
def bianca_people():
    """Users to pick as BCM Coordinator or Alternate, with what the form fills from them
    (name, NIK, phone, email). The people of `org_group` come first."""
    rows = lookups.people(request.args.get("q"), request.args.get("org_group") or None)
    return jsonify(items=[lookups.person_dict(row) for row in rows])
