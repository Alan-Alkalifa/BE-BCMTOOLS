"""BCP > Monitoring endpoints: overview KPIs, renewals, the list, approval waits and the Excel
export. Every BCP user opens it (bcp.access); what each sees is scoped as BIA Monitoring's
(monitoring._visible). A BCP opens read-only through GET /bcp/plans/<id> (plans.can_view)."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...services.bcp import monitoring, reminders
from .. import api_bp

BASE = "/bcp/monitoring"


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
        state=_text("state"),
        directorate=_text("directorate"),
        sub_directorate=_text("sub_directorate"),
        org_group=_text("org_group"),
        date_from=_date("from"),
        date_to=_date("to"),
        bucket=_text("bucket"),
        sync=_text("sync"),
        user=current_user(),
        permissions=current_permissions(),
    )


def _page() -> tuple[int, int]:
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(max(1, request.args.get("per_page", 20, type=int)), 100)
    return page, per_page


def _sort() -> tuple[str | None, str]:
    return _text("sort"), "desc" if (_text("dir") or "asc").lower() == "desc" else "asc"


@api_bp.get(BASE + "/org-values")
@require_permission("bcp.access")
def bcp_monitoring_org_values():
    return jsonify(monitoring.org_values(_filters()))


@api_bp.get(BASE + "/overview")
@require_permission("bcp.access")
def bcp_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get(BASE + "/renewals")
@require_permission("bcp.access")
def bcp_monitoring_renewals():
    page, per_page = _page()
    return jsonify(monitoring.renewals(_filters(), page=page, per_page=per_page))


def _ids() -> list[int]:
    raw = (request.get_json(silent=True) or {}).get("ids")
    if not isinstance(raw, list) or not raw or not all(isinstance(x, int) for x in raw):
        raise ValidationFailed({"ids": "Give a list of BCP IDs."})
    return raw[:200]


@api_bp.post(BASE + "/renewals/remind")
@require_permission("bcp.remind")
def bcp_monitoring_remind_renewals():
    return jsonify(reminders.remind_renewals(_ids(), current_user()))


@api_bp.post(BASE + "/bottlenecks/remind")
@require_permission("bcp.remind")
def bcp_monitoring_remind_approvals():
    return jsonify(reminders.remind_approvals(_ids(), current_user()))


@api_bp.get(BASE + "/register")
@require_permission("bcp.access")
def bcp_monitoring_register():
    page, per_page = _page()
    sort, direction = _sort()
    return jsonify(
        monitoring.register(
            _filters(), page=page, per_page=per_page, sort=sort, direction=direction
        )
    )


@api_bp.get(BASE + "/bottlenecks")
@require_permission("bcp.access")
def bcp_monitoring_bottlenecks():
    page, per_page = _page()
    sort, direction = _sort()
    return jsonify(
        monitoring.bottlenecks(
            _filters(), page=page, per_page=per_page, sort=sort, direction=direction
        )
    )


@api_bp.get(BASE + "/bottlenecks/step-averages")
@require_permission("bcp.access")
def bcp_monitoring_step_averages():
    return jsonify(monitoring.step_averages(_filters()))


@api_bp.get(BASE + "/export.xlsx")
@require_permission("bcp.report.download")
def bcp_monitoring_export():
    from ...services.admin import audit
    from ...services.scca.workdays import local_today

    view = _text("view") or "register"
    content, count = monitoring.export_xlsx(_filters(), view)
    audit.record(
        "bcp.exported", current_user(), detail={"view": f"monitoring.{view}", "rows": count}
    )
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"BCP-monitoring-{view}-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )
