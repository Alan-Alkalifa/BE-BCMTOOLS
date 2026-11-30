"""BCP > Approval: inbox, upcoming, history, approve/return, and BCM board actions."""

from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Forbidden, NotFound

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import BcpAttachment, BcpPlan, BcpSignoff
from ...schemas.bcp.plan import DecisionIn, ReassignIn, RejectIn
from ...services.admin import audit
from ...services.bcp import approval, attachments, plans
from ...services.scca.workdays import local_today
from .. import api_bp
from ..admin.common import _body

APPROVAL_BASE = "/bcp/approvals"
PLAN_BASE = "/bcp/plans"


def _plan(plan_id: int, *, lock: bool = False) -> BcpPlan:
    query = db.select(BcpPlan).where(BcpPlan.id == plan_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    plan = db.session.scalar(query)
    if plan is None:
        raise NotFound()
    if not plans.can_view(plan, current_user()):
        raise Forbidden("Only the Group's BCM coordinator, signers, or BCM can open this BCP.")
    return plan


def _board_filters() -> dict:
    return {
        "step_group": (request.args.get("step_group") or "").strip() or None,
        "directorate": (request.args.get("directorate") or "").strip() or None,
        "approver_id": request.args.get("approver_id", type=int),
        "state": (request.args.get("state") or "").strip() or None,
        "q": (request.args.get("q") or "").strip() or None,
    }


@api_bp.get(APPROVAL_BASE + "/inbox")
@require_permission("bcp.access")
def bcp_approval_inbox():
    return jsonify(
        approval.inbox(
            current_user(),
            page=request.args.get("page", 1, type=int),
            per_page=request.args.get("per_page", 20, type=int),
        )
    )


@api_bp.get(APPROVAL_BASE + "/upcoming")
@require_permission("bcp.access")
def bcp_approval_upcoming():
    return jsonify(
        approval.upcoming(
            current_user(),
            page=request.args.get("page", 1, type=int),
            per_page=request.args.get("per_page", 10, type=int),
        )
    )


@api_bp.get(APPROVAL_BASE + "/history")
@require_permission("bcp.access")
def bcp_approval_history():
    return jsonify(
        approval.history(
            current_user(),
            action=(request.args.get("action") or "").strip() or None,
            q=(request.args.get("q") or "").strip() or None,
            page=request.args.get("page", 1, type=int),
            per_page=request.args.get("per_page", 20, type=int),
        )
    )


@api_bp.get(APPROVAL_BASE + "/board")
@require_permission("bcp.approval.manage")
def bcp_approval_board():
    filters = _board_filters()
    rows = approval.board(current_user(), **filters, include_steps=True)
    page = max(1, request.args.get("page", 1, type=int))
    per_page = max(1, min(request.args.get("per_page", 20, type=int), 100))
    start = (page - 1) * per_page
    return jsonify(
        items=rows[start : start + per_page], total=len(rows), page=page, per_page=per_page
    )


@api_bp.get(APPROVAL_BASE + "/board/export.xlsx")
@require_permission("bcp.approval.manage")
def bcp_approval_board_export():
    actor = current_user()
    filters = _board_filters()
    rows = approval.board(actor, **filters)
    shown = {k: v for k, v in filters.items() if v is not None}
    text = ", ".join(f"{key}: {value}" for key, value in shown.items()) or "none"
    content = approval.export_board_xlsx(rows, text)
    audit.record("bcp.exported", actor, detail={"view": "approval_board", "rows": len(rows)})
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"BCP-approval-board-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


@api_bp.post(PLAN_BASE + "/<int:plan_id>/approve")
@require_permission("bcp.access")
def bcp_plans_approve(plan_id):
    actor = current_user()
    data = _body(DecisionIn) if request.data else DecisionIn()
    plan = approval.approve(_plan(plan_id, lock=True), actor, data.note)
    return jsonify(plans.view(plan, actor))


@api_bp.post(PLAN_BASE + "/<int:plan_id>/reject")
@require_permission("bcp.access")
def bcp_plans_reject(plan_id):
    actor = current_user()
    data = _body(RejectIn)
    plan = approval.reject(_plan(plan_id, lock=True), actor, data.note)
    return jsonify(plans.view(plan, actor))


@api_bp.post(PLAN_BASE + "/<int:plan_id>/reassign")
@require_permission("bcp.approval.manage")
def bcp_plans_reassign(plan_id):
    actor = current_user()
    data = _body(ReassignIn)
    plan = approval.reassign(
        _plan(plan_id, lock=True), actor, data.user_id, data.reason, data.step_code
    )
    return jsonify(plans.view(plan, actor))


@api_bp.post(PLAN_BASE + "/<int:plan_id>/approve-on-behalf")
@require_permission("bcp.approval.manage")
def bcp_plans_approve_on_behalf(plan_id):
    actor = current_user()
    request.max_content_length = attachments.MAX_BYTES + 1024 * 1024
    upload = request.files.get("file")
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    reason = request.form.get("reason")
    plan = approval.approve_on_behalf(
        _plan(plan_id, lock=True), actor, reason, upload.filename if upload else None, data
    )
    return jsonify(plans.view(plan, actor))


@api_bp.post(PLAN_BASE + "/<int:plan_id>/nudge")
@require_permission("bcp.approval.manage")
def bcp_plans_nudge(plan_id):
    actor = current_user()
    plan = _plan(plan_id, lock=True)
    result = approval.nudge(plan, actor)
    return jsonify({**result, "plan": plans.view(plan, actor)})


@api_bp.get(PLAN_BASE + "/<int:plan_id>/signoffs/<int:signoff_id>/evidence")
@require_permission("bcp.access")
def bcp_signoff_evidence(plan_id, signoff_id):
    plan = _plan(plan_id)
    signoff = db.session.scalar(
        db.select(BcpSignoff).where(BcpSignoff.id == signoff_id, BcpSignoff.plan_id == plan.id)
    )
    if signoff is None or signoff.evidence_attachment_id is None:
        abort(404)
    row = db.session.scalar(
        db.select(BcpAttachment).where(
            BcpAttachment.id == signoff.evidence_attachment_id, BcpAttachment.plan_id == plan.id
        )
    )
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
