"""BIANCA Monitoring endpoints: overview KPIs, annual renewals, group register, history,
approval bottlenecks, read-only detail view and Excel export."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import abort, jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment
from ...services.bianca import (
    activity,
    audit_report,
    monitoring,
    reminders,
    section_export,
)
from .. import api_bp
from ..admin.common import _iso, _page


def _date(name: str) -> date | None:
    value = request.args.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValidationFailed({name: "Use a date like 2026-10-20."}) from error


def _text(name: str) -> str | None:
    value = request.args.get(name, "").strip()
    return value or None


def _filters() -> monitoring.Filters:
    return monitoring.Filters(
        q=_text("q"),
        category=_text("category"),
        state=_text("state"),
        reason=_text("reason"),
        basis=_text("basis"),
        date_from=_date("from"),
        date_to=_date("to"),
        directorate=_text("directorate"),
        sub_directorate=_text("sub_directorate"),
        org_group=_text("org_group"),
        bucket=_text("bucket"),
        user=current_user(),
        permissions=current_permissions(),
    )


def _page_args() -> tuple[int, int]:
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(max(1, request.args.get("per_page", 20, type=int)), 100)
    return page, per_page


@api_bp.get("/bianca/monitoring/org-values")
@require_permission("bianca.access")
def bianca_monitoring_org_values():
    return jsonify(monitoring.org_values(_filters()))


@api_bp.get("/bianca/monitoring/overview")
@require_permission("bianca.access")
def bianca_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get("/bianca/monitoring/renewals")
@require_permission("bianca.access")
def bianca_monitoring_renewals():
    page, per_page = _page_args()
    sort = _text("sort")
    direction = (_text("dir") or "asc").lower()
    return jsonify(
        monitoring.renewals(
            _filters(),
            page=page,
            per_page=per_page,
            sort=sort,
            direction="desc" if direction == "desc" else "asc",
        )
    )


@api_bp.post("/bianca/monitoring/renewals/generate")
@require_permission("bianca.create", "bianca.approval.manage")
def bianca_monitoring_generate_renewals():
    body = request.get_json(silent=True) or {}
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list) or not all(isinstance(x, int) for x in raw_ids):
        raise ValidationFailed({"ids": "Give a list of BIA IDs."})
    return jsonify(monitoring.generate_renewals(raw_ids, current_user(), current_permissions()))


@api_bp.post("/bianca/monitoring/renewals/remind")
@require_permission("bianca.approval.manage")
def bianca_monitoring_remind_renewals():
    body = request.get_json(silent=True) or {}
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list) or not all(isinstance(x, int) for x in raw_ids):
        raise ValidationFailed({"ids": "Give a list of BIA IDs."})
    return jsonify(reminders.remind_renewals_manual(raw_ids, current_user()))


@api_bp.get("/bianca/monitoring/register")
@require_permission("bianca.access")
def bianca_monitoring_register():
    page, per_page = _page_args()
    sort = _text("sort")
    direction = (_text("dir") or "asc").lower()
    return jsonify(
        monitoring.register(
            _filters(),
            page=page,
            per_page=per_page,
            sort=sort,
            direction="desc" if direction == "desc" else "asc",
        )
    )


@api_bp.get("/bianca/monitoring/assessments")
@require_permission("bianca.access")
def bianca_monitoring_assessments():
    page, per_page = _page_args()
    sort = _text("sort")
    direction = (_text("dir") or "asc").lower()
    return jsonify(
        monitoring.assessments_list(
            _filters(),
            page=page,
            per_page=per_page,
            sort=sort,
            direction="desc" if direction == "desc" else "asc",
        )
    )


@api_bp.get("/bianca/monitoring/directorates")
@require_permission("bianca.access")
def bianca_monitoring_directorates():
    page, per_page = _page_args()
    sort = (_text("sort") or "urgent").lower()
    attention_only = (request.args.get("attention_only") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    return jsonify(
        monitoring.directorates(
            _filters(),
            sort=sort,
            attention_only=attention_only,
            page=page,
            per_page=per_page,
        )
    )


@api_bp.get("/bianca/monitoring/directorates/detail")
@require_permission("bianca.access")
def bianca_monitoring_directorate_detail():
    name = _text("name")
    if not name:
        raise ValidationFailed({"name": "Directorate name is required."})
    sort = (_text("sort") or "urgent").lower()
    attention_only = (request.args.get("attention_only") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    return jsonify(
        monitoring.directorate_detail(
            name,
            _filters(),
            sort=sort,
            attention_only=attention_only,
        )
    )


@api_bp.get("/bianca/monitoring/history")
@require_permission("bianca.access")
def bianca_monitoring_history():
    group_id = request.args.get("group_id", 0, type=int)
    page, per_page = _page_args()
    return jsonify(monitoring.group_history(group_id, _filters(), page=page, per_page=per_page))


@api_bp.get("/bianca/monitoring/bottlenecks")
@require_permission("bianca.access")
def bianca_monitoring_bottlenecks():
    page, per_page = _page_args()
    sort = request.args.get("sort") or None
    direction = request.args.get("dir", "asc")
    return jsonify(
        monitoring.bottlenecks(
            _filters(), page=page, per_page=per_page, sort=sort, direction=direction
        )
    )


@api_bp.post("/bianca/monitoring/bottlenecks/remind")
@require_permission("bianca.approval.manage")
def bianca_monitoring_remind_bottlenecks():
    body = request.get_json(silent=True) or {}
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list) or not all(isinstance(x, int) for x in raw_ids):
        raise ValidationFailed({"ids": "Give a list of BIA IDs."})
    return jsonify(reminders.remind_approvals_manual(raw_ids, current_user()))


@api_bp.get("/bianca/monitoring/step-averages")
@require_permission("bianca.access")
def bianca_monitoring_step_averages():
    return jsonify(monitoring.step_averages(_filters()))


def _visible_bia_or_404(bia_id: int) -> BiancaAssessment:
    bia = db.session.get(BiancaAssessment, bia_id)
    perms = current_permissions()
    can_see = bia is not None and monitoring.can_view_assessment(bia, current_user(), perms)
    if bia is None or not can_see:
        abort(404)
    return bia


def _activity_filters(bia_id: int) -> audit_report.BiancaAuditFilters:
    return audit_report.BiancaAuditFilters(
        assessment_id=bia_id,
        group=_text("group"),
        status=_text("status"),
        event=_text("event"),
        date_from=_date("from"),
        date_to=_date("to"),
        q=_text("q"),
    )


@api_bp.get("/bianca/monitoring/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_monitoring_assessment_detail(bia_id: int):
    bia = _visible_bia_or_404(bia_id)
    return jsonify(monitoring.assessment_detail(bia, current_user(), current_permissions()))


@api_bp.get("/bianca/monitoring/assessments/<int:bia_id>/activity")
@require_permission("bianca.access")
def bianca_monitoring_assessment_activity(bia_id: int):
    _visible_bia_or_404(bia_id)
    filters = _activity_filters(bia_id)
    page, meta = _page(audit_report.bianca_query(filters))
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


def _export_assessment_activity(bia_id: int, ext: str):
    bia = _visible_bia_or_404(bia_id)
    filters = _activity_filters(bia_id)
    rows = list(db.session.scalars(audit_report.bianca_query(filters)).all())
    builder, mimetype = (
        (audit_report.build_pdf, audit_report.PDF_MIME_TYPE)
        if ext == "pdf"
        else (audit_report.build_xlsx, audit_report.XLSX_MIME_TYPE)
    )
    content = builder(rows, filters, printed_by=current_user(), bia=bia)
    return send_file(
        BytesIO(content),
        mimetype=mimetype,
        as_attachment=True,
        download_name=audit_report.report_filename(ext, filters, bia),
        max_age=0,
    )


@api_bp.get("/bianca/monitoring/assessments/<int:bia_id>/activity.xlsx")
@require_permission("bianca.access")
def bianca_monitoring_assessment_activity_xlsx(bia_id: int):
    """Export one BIA's filtered audit/activity trail as an Excel workbook."""
    return _export_assessment_activity(bia_id, "xlsx")


@api_bp.get("/bianca/monitoring/assessments/<int:bia_id>/activity.pdf")
@require_permission("bianca.access")
def bianca_monitoring_assessment_activity_pdf(bia_id: int):
    """Export one BIA's filtered audit/activity trail as a PDF report."""
    return _export_assessment_activity(bia_id, "pdf")


@api_bp.get("/bianca/monitoring/assessments/<int:bia_id>/export")
@require_permission("bianca.access")
def bianca_monitoring_assessment_section_export(bia_id: int):
    section = (request.args.get("section") or "all").strip().lower()
    if section not in section_export.DETAIL_SECTIONS:
        valid = ", ".join(section_export.DETAIL_SECTIONS)
        raise ValidationFailed({"section": f"Invalid section. Must be one of {valid}."})
    bia = _visible_bia_or_404(bia_id)
    issues_only = request.args.get("issues_only") == "1"
    detail = monitoring.assessment_detail(bia, current_user())
    content = section_export.render_detail_section_xlsx(detail, section, issues_only=issues_only)
    activity.record("section_exported", bia, current_user(), format="xlsx", section=section)
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=section_export.detail_section_filename(detail, section),
    )


@api_bp.get("/bianca/monitoring/export.xlsx")
@require_permission("bianca.report.download")
def bianca_monitoring_export_xlsx():
    tab = (request.args.get("tab") or "").strip().lower()
    activity.record(
        "monitoring_exported", None, current_user(), format="xlsx", tab=tab or "register"
    )
    db.session.commit()
    if tab == "bottlenecks":
        raw_bot_ids = request.args.get("bia_ids", "").strip()
        bot_ids = (
            {int(x) for x in raw_bot_ids.split(",") if x.strip().isdigit()} if raw_bot_ids else None
        )
        content = monitoring.export_bottlenecks_xlsx(_filters(), bia_ids=bot_ids)
        return send_file(
            BytesIO(content),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name="bianca-monitoring-approval.xlsx",
        )
    raw_ids = request.args.get("group_ids", "").strip()
    group_ids = {int(x) for x in raw_ids.split(",") if x.strip().isdigit()} if raw_ids else None
    if tab == "assessments":
        raw_bia_ids = request.args.get("bia_ids", "").strip()
        bia_ids = (
            {int(x) for x in raw_bia_ids.split(",") if x.strip().isdigit()} if raw_bia_ids else None
        )
        content = monitoring.export_assessments_xlsx(_filters(), bia_ids=bia_ids)
        return send_file(
            BytesIO(content),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name="bianca-monitoring-all-bia.xlsx",
        )
    if tab == "renewals":
        content = monitoring.export_renewals_xlsx(_filters(), group_ids=group_ids)
        return send_file(
            BytesIO(content),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name="bianca-monitoring-renewals.xlsx",
        )
    content = monitoring.export_register_xlsx(_filters(), group_ids=group_ids)
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="bianca-monitoring-register.xlsx",
    )
