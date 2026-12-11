"""Administration > Audit log: events and the email outbox."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import jsonify, request, send_file
from sqlalchemy import and_, or_
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    AuditEvent,
    BcpPlan,
    BiancaAssessment,
    EmailOutbox,
    SccaAssessment,
    User,
)
from ...services.admin import mail
from ...services.bcp import audit_report as bcp_audit
from ...services.bianca import audit_report as bianca_audit
from .. import api_bp
from .common import _iso, _page

# --- audit -------------------------------------------------------------------------------

# RA activity by group (Administration > Audit log > RA activity).
RA_GROUPS = {
    "buildings": ("ra.building_%", "ra.workbook_imported"),
    "assessments": ("ra.assessment_created", "ra.assessment_updated", "ra.assessment_deleted",
                    "ra.ratings_saved", "ra.draft_replaced_from_workbook"),
    "signoff": ("ra.assessment_submitted", "ra.step_approved", "ra.assessment_returned",
                "ra.revision_accepted", "ra.signer_changed", "ra.approved_on_behalf",
                "ra.comment_added"),
    "incidents": ("ra.incident_%",),
    "approvals": ("ra.approval_%",),
    "configuration": ("ra.config_%", "ra.division_%", "ra.settings_updated",
                      "ra.signer_default_changed", "ra.step_settings_changed",
                      "ra.guidebook_updated",
                      "ra.hazard_types_updated", "ra.dibi_%", "ra.outbreak_%",
                      "ra.air_quality_%", "ra.weather_%", "ra.bmkg_%", "ra.waqi_%",
                      "ra.gdelt_%", "ra.firms_%", "ra.gdacs_%", "ra.sites_events_%",
                      "ra.mediacloud_%", "ra.nearby_emergency_%", "ra.assessment_period_%",
                      "ra.window_%"),
}  # fmt: skip


def _ra_activity(query, term: str):
    """Every `ra.*` event: buildings and their profile, RAs and their sign-off, disasters,
    approvals and reminders, RA and Sites configuration. `building_id` shows one building with
    its RAs and disasters; `q` searches the user, the building, its ID and the RA or disaster
    ref."""
    query = query.where(AuditEvent.event.like("ra.%"))
    if group := RA_GROUPS.get(request.args.get("group", "")):
        query = query.where(or_(*(AuditEvent.event.like(pattern) for pattern in group)))
    if event := request.args.get("event", "").strip():
        query = query.where(AuditEvent.event == f"ra.{event}")
    if building_id := request.args.get("building_id", type=int):
        query = query.where(
            or_(
                and_(AuditEvent.target_type == "ra_locations", AuditEvent.target_id == building_id),
                AuditEvent.detail["building_id"].as_integer() == building_id,
            )
        )
    if term:
        like = f"%{term}%"
        query = query.outerjoin(User, User.id == AuditEvent.actor_id).where(
            or_(
                AuditEvent.username.ilike(like),
                User.display_name.ilike(like),
                AuditEvent.detail["building"].as_string().ilike(like),
                AuditEvent.detail["code"].as_string().ilike(like),
                AuditEvent.detail["ref_no"].as_string().ilike(like),
            )
        )
    return query


def _parse_date(name: str) -> date | None:
    value = request.args.get(name, "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValidationFailed({name: "Use a date like 2026-10-20."}) from error


def _bianca_filters() -> bianca_audit.BiancaAuditFilters:
    return bianca_audit.BiancaAuditFilters(
        assessment_id=request.args.get("assessment_id", type=int),
        group=request.args.get("group", "").strip() or None,
        status=request.args.get("status", "").strip() or None,
        event=request.args.get("event", "").strip() or None,
        date_from=_parse_date("from"),
        date_to=_parse_date("to"),
        q=request.args.get("q", "").strip() or None,
    )


def _bcp_filters() -> bcp_audit.BcpAuditFilters:
    return bcp_audit.BcpAuditFilters(
        plan_id=request.args.get("plan_id", type=int),
        group=request.args.get("group", "").strip() or None,
        event=request.args.get("event", "").strip() or None,
        date_from=_parse_date("from"),
        date_to=_parse_date("to"),
        q=request.args.get("q", "").strip() or None,
    )


def _bcp_detail(row: AuditEvent, plans_by_id: dict[int, BcpPlan]) -> dict | None:
    detail = dict(row.detail) if isinstance(row.detail, dict) else {}
    if (
        row.target_type == "bcp_plans"
        and row.target_id
        and (plan := plans_by_id.get(row.target_id))
    ):
        detail.setdefault("ref_no", plan.ref_no)
        if plan.org_group:
            detail.setdefault("org_group", plan.org_group)
        if plan.directorate:
            detail.setdefault("directorate", plan.directorate)
    return detail or None


@api_bp.get("/admin/audit/events")
@require_permission("admin.audit.view")
def admin_audit_events():
    query = db.select(AuditEvent).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    kind = request.args.get("kind")
    term = request.args.get("q", "").strip()
    if kind == "scca":
        # SCCA activity: search the user, the reference number or the application.
        query = query.where(AuditEvent.event.like("scca.%"))
        if assessment_id := request.args.get("assessment_id", type=int):
            query = query.where(
                AuditEvent.target_type == "scca_assessments", AuditEvent.target_id == assessment_id
            )
        if event := request.args.get("event", "").strip():
            query = query.where(AuditEvent.event == f"scca.{event}")
        if term:
            like = f"%{term}%"
            matching = db.select(SccaAssessment.id).where(
                or_(SccaAssessment.ref_no.ilike(like), SccaAssessment.application_name.ilike(like))
            )
            query = query.outerjoin(User, User.id == AuditEvent.actor_id).where(
                or_(
                    AuditEvent.username.ilike(like),
                    User.display_name.ilike(like),
                    and_(
                        AuditEvent.target_type == "scca_assessments",
                        AuditEvent.target_id.in_(matching),
                    ),
                )
            )
    elif kind == "ra":
        query = _ra_activity(query, term)
    elif kind == "bianca":
        query = bianca_audit.bianca_query(_bianca_filters())
    elif kind == "bcp":
        query = bcp_audit.bcp_query(_bcp_filters())
    else:
        # Sign-in and admin activity; SCCA, RA, BIANCA and BCP activity have their own views.
        query = query.where(
            AuditEvent.event.not_like("scca.%"),
            AuditEvent.event.not_like("ra.%"),
            AuditEvent.event.not_like("bianca.%"),
            AuditEvent.event.not_like("bcp.%"),
        )
        if kind in {"auth", "admin"}:
            query = query.where(AuditEvent.event.like(f"{kind}.%"))
        if term:
            query = query.where(AuditEvent.username.ilike(f"%{term}%"))
    page, meta = _page(query)
    plans_by_id = bcp_audit.load_plans_map(page.items) if kind == "bcp" else {}
    return jsonify(
        items=[
            {
                "id": row.id,
                "event": row.event,
                "username": row.username,
                "actor": row.actor.name if row.actor else None,
                "target_type": row.target_type,
                "target_id": row.target_id,
                "detail": _bcp_detail(row, plans_by_id) if kind == "bcp" else row.detail,
                "ip": row.ip,
                "created_at": _iso(row.created_at),
            }
            for row in page.items
        ],
        **meta,
    )


def _export_audit(ext: str):
    kind = (request.args.get("kind") or "bianca").strip().lower()
    if kind == "bcp":
        filters = _bcp_filters()
        rows = list(db.session.scalars(bcp_audit.bcp_query(filters)).all())
        plan = db.session.get(BcpPlan, filters.plan_id) if filters.plan_id is not None else None
        content = (
            bcp_audit.build_pdf(rows, filters, printed_by=current_user(), plan=plan)
            if ext == "pdf"
            else bcp_audit.build_xlsx(rows, filters, printed_by=current_user(), plan=plan)
        )
        mimetype = bcp_audit.PDF_MIME_TYPE if ext == "pdf" else bcp_audit.XLSX_MIME_TYPE
        filename = bcp_audit.report_filename(ext, filters, plan)
    elif kind == "bianca":
        bianca_filters = _bianca_filters()
        rows = list(db.session.scalars(bianca_audit.bianca_query(bianca_filters)).all())
        bia = (
            db.session.get(BiancaAssessment, bianca_filters.assessment_id)
            if bianca_filters.assessment_id is not None
            else None
        )
        content = (
            bianca_audit.build_pdf(rows, bianca_filters, printed_by=current_user(), bia=bia)
            if ext == "pdf"
            else bianca_audit.build_xlsx(rows, bianca_filters, printed_by=current_user(), bia=bia)
        )
        mimetype = bianca_audit.PDF_MIME_TYPE if ext == "pdf" else bianca_audit.XLSX_MIME_TYPE
        filename = bianca_audit.report_filename(ext, bianca_filters, bia)
    else:
        raise ValidationFailed({"kind": "Export supports bianca or bcp."})
    response = send_file(
        BytesIO(content),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.get("/admin/audit/events.xlsx")
@require_permission("admin.audit.view")
def admin_audit_events_xlsx():
    """Export BIANCA or BCP audit trail events matching active filters as an Excel workbook."""
    return _export_audit("xlsx")


@api_bp.get("/admin/audit/events.pdf")
@require_permission("admin.audit.view")
def admin_audit_events_pdf():
    """Export BIANCA or BCP audit trail events matching active filters as a formal PDF report."""
    return _export_audit("pdf")


@api_bp.get("/admin/audit/emails")
@require_permission("admin.audit.view", "admin.settings.mail")
def admin_audit_emails():
    query = db.select(EmailOutbox).order_by(EmailOutbox.id.desc())
    if (status := request.args.get("status")) in {"queued", "sent", "failed"}:
        query = query.where(EmailOutbox.status == status)
    page, meta = _page(query)
    return jsonify(
        items=[
            {
                "id": row.id,
                "to": row.to,
                "subject": row.subject,
                "status": row.status,
                "attempts": row.attempts,
                "last_error": row.last_error,
                "provider": row.provider_name,
                "related_type": row.related_type,
                "related_id": row.related_id,
                "created_at": _iso(row.created_at),
                "sent_at": _iso(row.sent_at),
            }
            for row in page.items
        ],
        **meta,
    )


@api_bp.post("/admin/audit/emails/<int:email_id>/retry")
@require_permission("admin.settings.mail")
def admin_retry_email(email_id: int):
    row = db.get_or_404(EmailOutbox, email_id)
    if row.status == "sent":
        raise Conflict("This email was already sent.")
    mail.deliver(row)
    return jsonify(id=row.id, status=row.status, last_error=row.last_error)
