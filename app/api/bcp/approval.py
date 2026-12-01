"""BCP > Approval: inbox, upcoming, history, approve/return, and BCM board actions."""

from datetime import date
from io import BytesIO
from typing import cast

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Forbidden, NotFound

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpAttachment, BcpPlan, BcpSignoff, User
from ...schemas.bcp.plan import DecisionIn, ReassignIn, RejectIn
from ...services.admin import audit
from ...services.bcp import approval, attachments, plans
from ...services.scca.workdays import local_today
from .. import api_bp
from ..admin.common import _body


def _actor() -> User:
    user = current_user()
    assert user is not None  # require_permission has signed the user in
    return user


APPROVAL_BASE = "/bcp/approvals"
PLAN_BASE = "/bcp/plans"


def _plan(plan_id: int, *, lock: bool = False) -> BcpPlan:
    query = db.select(BcpPlan).where(BcpPlan.id == plan_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    plan = db.session.scalar(query)
    if plan is None:
        raise NotFound()
    if not plans.can_view(plan, _actor()):
        raise Forbidden("Only the Group's BCM coordinator, signers, or BCM can open this BCP.")
    return plan


def _date(name: str) -> date | None:
    value = (request.args.get(name) or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationFailed({name: "Use a date like 2026-10-20."}) from exc


def _sort() -> tuple[str | None, str]:
    sort = (request.args.get("sort") or "").strip() or None
    direction = (request.args.get("dir") or request.args.get("direction") or "asc").strip()
    return sort, "desc" if direction.lower() == "desc" else "asc"


def _board_filters() -> dict:
    level = (request.args.get("level") or request.args.get("state") or "").strip() or None
    return {
        "step_group": (request.args.get("step_group") or "").strip() or None,
        "directorate": (request.args.get("directorate") or "").strip() or None,
        "approver_id": request.args.get("approver_id", type=int),
        "level": level,
        "date_from": _date("from"),
        "date_to": _date("to"),
        "q": (request.args.get("q") or "").strip() or None,
    }


@api_bp.get(APPROVAL_BASE + "/inbox")
@require_permission("bcp.access")
def bcp_approval_inbox():
    sort, direction = _sort()
    return jsonify(
        approval.inbox(
            current_user(),
            sort=sort,
            direction=direction,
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
            date_from=_date("from"),
            date_to=_date("to"),
            page=request.args.get("page", 1, type=int),
            per_page=request.args.get("per_page", 20, type=int),
        )
    )


@api_bp.get(APPROVAL_BASE + "/board")
@require_permission("bcp.approval.manage")
def bcp_approval_board():
    filters = _board_filters()
    sort, direction = _sort()
    rows = approval.board(
        current_user(), **filters, sort=sort, direction=direction, include_steps=True
    )
    page = max(1, request.args.get("page", 1, type=int))
    per_page = max(1, min(request.args.get("per_page", 20, type=int), 100))
    start = (page - 1) * per_page
    return jsonify(
        items=rows[start : start + per_page], total=len(rows), page=page, per_page=per_page
    )


@api_bp.post(APPROVAL_BASE + "/nudge")
@require_permission("bcp.approval.manage")
def bcp_approval_bulk_nudge():
    """BCM board > Send reminder (N): bulk reminder matching SCCA/BIANCA."""
    raw = (request.get_json(silent=True) or {}).get("plan_ids")
    if not isinstance(raw, list) or not raw or not all(isinstance(x, int) for x in raw):
        raise ValidationFailed({"plan_ids": "Give a list of BCP IDs."})
    return jsonify(approval.nudge_many(raw[:200], current_user()))


def _send_xlsx(content: bytes, filename: str):
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


@api_bp.get(APPROVAL_BASE + "/<view>.xlsx")
@require_permission("bcp.access")
def bcp_approvals_export(view: str):
    """Export BCP approval inbox, history, or BCM board as an Excel workbook."""
    if view not in ("inbox", "history", "board"):
        abort(404)
    actor = _actor()
    sort, direction = _sort()
    if view == "board":
        if "bcp.approval.manage" not in current_permissions():
            abort(403)
        filters = _board_filters()
        rows = approval.board(actor, **filters, sort=sort, direction=direction)
        shown = {k: v for k, v in filters.items() if v is not None}
        filter_text = ", ".join(f"{key}: {value}" for key, value in shown.items()) or "none"
        content = approval.export_xlsx(
            "BCP BCM approval board",
            filter_text,
            "BCP Approval Board",
            approval.BOARD_COLUMNS,
            rows,
        )
    elif view == "history":
        action = (request.args.get("action") or "").strip() or None
        q = (request.args.get("q") or "").strip() or None
        date_from, date_to = _date("from"), _date("to")
        # Unpaginated, history() and inbox() return the plain list of rows.
        rows = cast(
            list[dict],
            approval.history(
                actor, action=action, q=q, date_from=date_from, date_to=date_to, paginate=False
            ),
        )
        filter_text = (
            ", ".join(
                p
                for p in (
                    f"action: {action}" if action else None,
                    f"q: {q}" if q else None,
                    f"from: {date_from}" if date_from else None,
                    f"to: {date_to}" if date_to else None,
                )
                if p
            )
            or "none"
        )
        content = approval.export_xlsx(
            "BCP My approval history",
            filter_text,
            "BCP Approval History",
            approval.HISTORY_COLUMNS,
            rows,
        )
    else:
        rows = cast(
            list[dict], approval.inbox(actor, sort=sort, direction=direction, paginate=False)
        )
        content = approval.export_xlsx(
            "BCP My approval inbox",
            "Waiting for my sign-off",
            "BCP Approval Inbox",
            approval.INBOX_COLUMNS,
            rows,
        )
    audit.record("bcp.exported", actor, detail={"view": f"approvals_{view}", "rows": len(rows)})
    db.session.commit()
    return _send_xlsx(content, f"BCP-approval-{view}-{local_today():%Y%m%d}.xlsx")


@api_bp.get(APPROVAL_BASE + "/board/export.xlsx")
@require_permission("bcp.approval.manage")
def bcp_approval_board_export():
    actor = current_user()
    filters = _board_filters()
    sort, direction = _sort()
    rows = approval.board(actor, **filters, sort=sort, direction=direction)
    shown = {k: v for k, v in filters.items() if v is not None}
    text = ", ".join(f"{key}: {value}" for key, value in shown.items()) or "none"
    content = approval.export_board_xlsx(rows, text)
    audit.record("bcp.exported", actor, detail={"view": "approval_board", "rows": len(rows)})
    db.session.commit()
    return _send_xlsx(content, f"BCP-approval-board-{local_today():%Y%m%d}.xlsx")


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
