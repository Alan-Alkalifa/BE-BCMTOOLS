"""Administration > Audit log: events and the email outbox."""

from __future__ import annotations

from flask import jsonify, request
from sqlalchemy import and_, or_
from werkzeug.exceptions import Conflict

from ...auth import require_permission
from ...extensions import db
from ...models import (
    AuditEvent,
    EmailOutbox,
    SccaAssessment,
    User,
)
from ...services.admin import mail
from .. import api_bp
from .common import _iso, _page

# --- audit -------------------------------------------------------------------------------

# RA activity by group (Administration > Audit log > RA activity).
RA_GROUPS = {
    "buildings": ("ra.building_%", "ra.workbook_imported"),
    "assessments": ("ra.assessment_created", "ra.assessment_updated", "ra.assessment_deleted",
                    "ra.ratings_saved", "ra.draft_replaced_from_workbook"),
    "signoff": ("ra.assessment_submitted", "ra.step_approved", "ra.assessment_returned",
                "ra.revision_accepted", "ra.signer_changed", "ra.approved_on_behalf"),
    "incidents": ("ra.incident_%",),
    "approvals": ("ra.approval_%",),
    "configuration": ("ra.config_%", "ra.division_%", "ra.settings_updated",
                      "ra.signer_default_changed", "ra.guidebook_updated",
                      "ra.hazard_types_updated", "ra.dibi_%", "ra.outbreak_%",
                      "ra.air_quality_%", "ra.weather_%", "ra.bmkg_%", "ra.waqi_%",
                      "ra.gdelt_%", "ra.firms_%", "ra.gdacs_%",
                      "ra.mediacloud_%"),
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
    else:
        # Sign-in and admin activity; SCCA and RA activity have their own views.
        query = query.where(AuditEvent.event.not_like("scca.%"), AuditEvent.event.not_like("ra.%"))
        if kind in {"auth", "admin"}:
            query = query.where(AuditEvent.event.like(f"{kind}.%"))
        if term:
            query = query.where(AuditEvent.username.ilike(f"%{term}%"))
    page, meta = _page(query)
    return jsonify(
        items=[
            {
                "id": row.id,
                "event": row.event,
                "username": row.username,
                "actor": row.actor.name if row.actor else None,
                "target_type": row.target_type,
                "target_id": row.target_id,
                "detail": row.detail,
                "ip": row.ip,
                "created_at": _iso(row.created_at),
            }
            for row in page.items
        ],
        **meta,
    )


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
