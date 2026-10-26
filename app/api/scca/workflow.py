"""SCCA Monitoring, Start renewal, the Approval menu (inbox, history, BCM board and its
actions), evidence files and the SCCA settings."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import abort, jsonify, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaAssessment, SccaAttachment
from ...models.scca import ATTACHMENT_MAX_BYTES, CATEGORIES, STATUSES
from ...schemas.scca.assessment import ReassignIn, SccaSettingsIn
from ...services.admin import audit
from ...services.scca import access, approval, approvals, assessments, monitoring, settings
from ...services.scca.config import known_step_codes
from ...services.scca.formula import active_version
from ...services.scca.workdays import local_today
from .. import api_bp
from .assessments import _detail, _get, _outcome, _roles

PAGE_SIZE = 25  # docs/design-system.md > Tables
MONITOR_ALL = "scca.monitor"
EXPORT_LIMIT = 10_000


def _date(name: str) -> date | None:
    value = request.args.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValidationFailed({name: "Use a date like 2026-10-20."}) from error


def _scope() -> frozenset[int] | None:
    """Monitoring shows BCM and management every SCCA (scca.monitor); everyone else sees the
    SCCAs they assess, contribute to or sign."""
    roles = _roles()
    if MONITOR_ALL in roles or access.is_admin(roles):
        return None
    query = access.visible_to(db.select(SccaAssessment.id), current_user(), roles)
    return frozenset(db.session.scalars(query))


def _categories() -> tuple[str, ...]:
    return tuple(
        value
        for value in request.args.getlist("category")
        for value in value.split(",")
        if value in CATEGORIES
    )


def _filters() -> monitoring.Filters:
    categories = _categories()
    status = request.args.get("status")
    return monitoring.Filters(
        scope=_scope(),
        date_from=_date("from"),
        date_to=_date("to"),
        categories=categories,
        status=status if status in STATUSES else None,
        department=request.args.get("department") or None,
        q=request.args.get("q", "").strip() or None,
        reason=request.args.get("reason") or None,
    )


def _page(rows: list, default: int = PAGE_SIZE):
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = min(max(request.args.get("per_page", default, type=int), 1), 100)
    start = (page - 1) * per_page
    return {
        "items": rows[start : start + per_page],
        "page": page,
        "per_page": per_page,
        "total": len(rows),
        "pages": (len(rows) + per_page - 1) // per_page,
    }


# --- Monitoring -----------------------------------------------------------------------------


@api_bp.get("/scca/monitoring/overview")
@require_permission("scca.access")
def scca_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get("/scca/monitoring/departments")
@require_permission("scca.access")
def scca_monitoring_departments():
    return jsonify(items=monitoring.departments(_filters()))


@api_bp.get("/scca/monitoring/renewals")
@require_permission("scca.access")
def scca_monitoring_renewals():
    rows = monitoring.renewals(_filters())
    buckets = ("overdue", "due_30", "due_90")
    counts = {bucket: sum(1 for r in rows if r["bucket"] == bucket) for bucket in buckets}
    # The KPI cards filter the list to one bucket; the counts stay those of every bucket.
    bucket = request.args.get("bucket")
    if bucket in buckets:
        rows = [row for row in rows if row["bucket"] == bucket]
    return jsonify(**_page(rows), counts=counts)


@api_bp.get("/scca/monitoring/register")
@require_permission("scca.access")
def scca_monitoring_register():
    return jsonify(**_page(monitoring.register(_filters())))


@api_bp.get("/scca/monitoring/bottlenecks")
@require_permission("scca.access")
def scca_monitoring_bottlenecks():
    filters = _filters()
    return jsonify(
        **_page(monitoring.bottlenecks(filters)), step_averages=monitoring.step_averages(filters)
    )


@api_bp.get("/scca/monitoring/<view>.xlsx")
@require_permission("scca.access")
def scca_monitoring_export(view: str):
    if view not in monitoring.EXPORTS:
        abort(404)
    filters = _filters()
    content, count = monitoring.export(view, filters)
    audit.record(
        "scca.monitoring_exported",
        current_user(),
        detail={"view": view, "filters": filters.describe(), "rows": count},
    )
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"SCCA-{view}-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


# --- Manage: Start renewal --------------------------------------------------------------------


@api_bp.post("/scca/assessments/<int:assessment_id>/renew")
@require_permission("scca.create")
def scca_renew_assessment(assessment_id: int):
    source = _get(assessment_id)
    version = active_version()
    if version is None:
        abort(503)
    try:
        renewal = assessments.renew(source, version, current_user())
    except assessments.RenewalExists as error:
        return (
            jsonify(
                error="conflict",
                message=error.description,
                open_id=error.open_id,
                open_ref_no=error.open_ref_no,
            ),
            409,
        )
    return jsonify(_detail(renewal)), 201


# --- Approval ----------------------------------------------------------------------------------


@api_bp.get("/scca/approvals/inbox")
@require_permission("scca.access")
def scca_approvals_inbox():
    return jsonify(**_page(approvals.inbox(current_user())))


@api_bp.get("/scca/approvals/upcoming")
@require_permission("scca.access")
def scca_approvals_upcoming():
    return jsonify(**_page(approvals.upcoming(current_user()), default=10))


@api_bp.get("/scca/approvals/history")
@require_permission("scca.access")
def scca_approvals_history():
    decision = request.args.get("decision")
    rows = approvals.history(
        current_user(),
        decision if decision in approvals.HISTORY_DECISIONS else None,
        _date("from"),
        _date("to"),
        step=request.args.get("step") or None,
        categories=_categories(),
        reason=request.args.get("reason") or None,
        q=request.args.get("q", "").strip() or None,
    )
    return jsonify(**_page(rows))


@api_bp.get("/scca/approvals/board")
@require_permission("scca.approval.manage")
def scca_approvals_board():
    step = request.args.get("step")
    level = request.args.get("level")
    rows = approvals.board(
        _filters(),
        current_user(),
        step if step in known_step_codes() else None,
        request.args.get("approver_id", type=int),
        level if level in approvals.WAIT_LEVELS else None,
    )
    return jsonify(**_page(rows))


def _in_approval(assessment_id: int) -> SccaAssessment:
    return db.get_or_404(SccaAssessment, assessment_id)


@api_bp.post("/scca/assessments/<int:assessment_id>/nudge")
@require_permission("scca.approval.manage")
def scca_nudge(assessment_id: int):
    return _outcome(approval.nudge(_in_approval(assessment_id), current_user()))


@api_bp.post("/scca/assessments/<int:assessment_id>/reassign")
@require_permission("scca.approval.manage")
def scca_reassign(assessment_id: int):
    data = ReassignIn.model_validate(request.get_json(silent=True) or {})
    return _outcome(
        approval.reassign(_in_approval(assessment_id), current_user(), data.user_id, data.reason)
    )


@api_bp.post("/scca/assessments/<int:assessment_id>/approve-on-behalf")
@require_permission("scca.approval.manage")
def scca_approve_on_behalf(assessment_id: int):
    upload = request.files.get("file")
    data = upload.read(ATTACHMENT_MAX_BYTES + 1) if upload else b""
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    return _outcome(
        approval.approve_on_behalf(
            _in_approval(assessment_id),
            current_user(),
            request.form.get("reason"),
            upload.filename if upload else "",
            data,
        )
    )


@api_bp.get("/scca/assessments/<int:assessment_id>/attachments/<int:attachment_id>")
@require_permission("scca.access")
def scca_attachment(assessment_id: int, attachment_id: int):
    assessment = _get(assessment_id)
    row = db.session.get(SccaAttachment, attachment_id)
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


# --- SCCA configuration > Reminders (the SCCA settings) ----------------------------------------


@api_bp.get("/admin/settings/scca")
@require_permission("scca.settings.manage")
def scca_settings_get():
    row = settings.get()
    db.session.commit()
    return jsonify(settings.view(row))


@api_bp.put("/admin/settings/scca")
@require_permission("scca.settings.manage")
def scca_settings_put():
    data = SccaSettingsIn.model_validate(request.get_json(silent=True) or {})
    values = data.model_dump()
    values["renewal_notice_days"] = sorted(set(values["renewal_notice_days"]), reverse=True)
    if any(day < 0 or day > 365 for day in values["renewal_notice_days"]):
        raise ValidationFailed({"renewal_notice_days": "Use days from 0 to 365."})
    row = settings.save(values, current_user())
    db.session.commit()
    return jsonify(settings.view(row))
