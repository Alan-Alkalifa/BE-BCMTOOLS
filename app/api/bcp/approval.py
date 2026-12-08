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
from ...schemas.bcp.plan import CommentIn, DecisionIn, ReassignIn, RejectIn
from ...services.admin import audit
from ...services.bcp import approval, approval_pdf, attachments, plans
from ...services.bcp import audit_report as bcp_audit
from ...services.scca.workdays import local_today
from .. import api_bp
from ..admin.common import _body, _iso, _page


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
    if not plans.can_view(plan, _actor()) and not (
        plan.status == "in_approval" and "bcp.approval.manage" in current_permissions()
    ):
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
        "step_code": (request.args.get("step") or request.args.get("step_code") or "").strip()
        or None,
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
    sort, direction = _sort()
    return jsonify(
        approval.upcoming(
            current_user(),
            sort=sort,
            direction=direction,
            page=request.args.get("page", 1, type=int),
            per_page=request.args.get("per_page", 10, type=int),
        )
    )


@api_bp.get(APPROVAL_BASE + "/history")
@require_permission("bcp.access")
def bcp_approval_history():
    return jsonify(
        {
            **cast(
                dict,
                approval.history(
                    current_user(),
                    action=(request.args.get("action") or "").strip() or None,
                    step=(request.args.get("step") or "").strip() or None,
                    q=(request.args.get("q") or "").strip() or None,
                    date_from=_date("from"),
                    date_to=_date("to"),
                    page=request.args.get("page", 1, type=int),
                    per_page=request.args.get("per_page", 20, type=int),
                ),
            ),
            "steps": approval.step_options(),
        }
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
        items=rows[start : start + per_page],
        total=len(rows),
        page=page,
        per_page=per_page,
        directorates=approval.board_directorates(),
        steps=approval.step_options(),
        thresholds=approval.thresholds(),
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
        step = (request.args.get("step") or "").strip() or None
        q = (request.args.get("q") or "").strip() or None
        date_from, date_to = _date("from"), _date("to")
        # Unpaginated, history() and inbox() return the plain list of rows.
        rows = cast(
            list[dict],
            approval.history(
                actor,
                action=action,
                step=step,
                q=q,
                date_from=date_from,
                date_to=date_to,
                paginate=False,
            ),
        )
        filter_text = (
            ", ".join(
                p
                for p in (
                    f"action: {action}" if action else None,
                    f"step: {step}" if step else None,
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
    plan, email_sent = approval.approve(_plan(plan_id, lock=True), actor, data.note)
    return jsonify({**plans.view(plan, actor), "email_sent": email_sent})


@api_bp.post(PLAN_BASE + "/<int:plan_id>/reject")
@require_permission("bcp.access")
def bcp_plans_reject(plan_id):
    actor = current_user()
    data = _body(RejectIn)
    plan, email_sent = approval.reject(_plan(plan_id, lock=True), actor, data.note)
    return jsonify({**plans.view(plan, actor), "email_sent": email_sent})


@api_bp.post(PLAN_BASE + "/<int:plan_id>/reassign")
@require_permission("bcp.approval.manage")
def bcp_plans_reassign(plan_id):
    actor = current_user()
    data = _body(ReassignIn)
    plan, email_sent = approval.reassign(
        _plan(plan_id, lock=True), actor, data.user_id, data.reason, data.step_code
    )
    return jsonify({**plans.view(plan, actor), "email_sent": email_sent})


@api_bp.post(PLAN_BASE + "/<int:plan_id>/approve-on-behalf")
@require_permission("bcp.approval.manage")
def bcp_plans_approve_on_behalf(plan_id):
    actor = current_user()
    request.max_content_length = attachments.MAX_BYTES + 1024 * 1024
    upload = request.files.get("file")
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    reason = request.form.get("reason")
    plan, email_sent = approval.approve_on_behalf(
        _plan(plan_id, lock=True), actor, reason, upload.filename if upload else None, data
    )
    return jsonify({**plans.view(plan, actor), "email_sent": email_sent})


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


def _send_pdf(content: bytes, filename: str):
    response = send_file(
        BytesIO(content),
        mimetype=approval_pdf.MIME_TYPE,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.get(PLAN_BASE + "/<int:plan_id>/approval-summary.pdf")
@require_permission("bcp.access")
def bcp_plan_approval_summary_pdf(plan_id):
    """Download a single-record BCP Approval Summary PDF dossier."""
    actor = _actor()
    plan = _plan(plan_id)
    content = approval_pdf.build_summary_pdf(plan, printed_by=actor)
    audit.record(
        "bcp.exported", actor, target=plan, detail={"ref_no": plan.ref_no, "format": "pdf"}
    )
    db.session.commit()
    return _send_pdf(content, approval_pdf.filename_for(plan))


@api_bp.get(PLAN_BASE + "/<int:plan_id>/comments")
@require_permission("bcp.access")
def bcp_plan_comments(plan_id):
    """List per-tab review comments recorded during BCP approval."""
    plan = _plan(plan_id)
    return jsonify(
        items=approval.comment_rows(plan),
        can_comment=approval.can_comment(plan, _actor()),
    )


@api_bp.post(PLAN_BASE + "/<int:plan_id>/comments")
@require_permission("bcp.access")
def bcp_plan_add_comment(plan_id):
    """Add a review comment on one tab of an in-approval BCP."""
    data = _body(CommentIn)
    plan = _plan(plan_id, lock=True)
    comment = approval.add_comment(plan, _actor(), data.tab, data.body)
    return jsonify(comment=comment, items=approval.comment_rows(plan)), 201


def _activity_filters(plan_id: int) -> bcp_audit.BcpAuditFilters:
    return bcp_audit.BcpAuditFilters(
        plan_id=plan_id,
        group=(request.args.get("group") or "").strip() or None,
        event=(request.args.get("event") or "").strip() or None,
        date_from=_date("from"),
        date_to=_date("to"),
        q=(request.args.get("q") or "").strip() or None,
    )


def _export_plan_activity(plan_id: int, ext: str):
    plan = _plan(plan_id)
    filters = _activity_filters(plan_id)
    rows = list(db.session.scalars(bcp_audit.bcp_query(filters)).all())
    builder, mimetype = (
        (bcp_audit.build_pdf, bcp_audit.PDF_MIME_TYPE)
        if ext == "pdf"
        else (bcp_audit.build_xlsx, bcp_audit.XLSX_MIME_TYPE)
    )
    content = builder(rows, filters, printed_by=current_user(), plan=plan)
    response = send_file(
        BytesIO(content),
        mimetype=mimetype,
        as_attachment=True,
        download_name=bcp_audit.report_filename(ext, filters, plan),
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.get(PLAN_BASE + "/<int:plan_id>/activity")
@require_permission("bcp.access")
def bcp_plan_activity(plan_id):
    """List one BCP's filtered audit/activity trail (visible to plan participants & monitoring)."""
    plan = _plan(plan_id)
    filters = _activity_filters(plan_id)
    page, meta = _page(bcp_audit.bcp_query(filters))
    items = []
    for row in page.items:
        detail = dict(row.detail) if isinstance(row.detail, dict) else {}
        detail.setdefault("ref_no", plan.ref_no)
        if plan.org_group:
            detail.setdefault("org_group", plan.org_group)
        if plan.directorate:
            detail.setdefault("directorate", plan.directorate)
        items.append(
            {
                "id": row.id,
                "event": row.event,
                "username": row.username,
                "actor": row.actor.name if row.actor else None,
                "target_type": row.target_type,
                "target_id": row.target_id,
                "detail": detail or None,
                "ip": row.ip,
                "created_at": _iso(row.created_at),
            }
        )
    return jsonify(items=items, **meta)


@api_bp.get(PLAN_BASE + "/<int:plan_id>/activity.xlsx")
@require_permission("bcp.access")
def bcp_plan_activity_xlsx(plan_id):
    """Export one BCP's filtered audit/activity trail as an Excel workbook."""
    return _export_plan_activity(plan_id, "xlsx")


@api_bp.get(PLAN_BASE + "/<int:plan_id>/activity.pdf")
@require_permission("bcp.access")
def bcp_plan_activity_pdf(plan_id):
    """Export one BCP's filtered audit/activity trail as a formal PDF report."""
    return _export_plan_activity(plan_id, "pdf")
