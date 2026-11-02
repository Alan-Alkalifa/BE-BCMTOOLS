"""RA Monitoring (overview, renewals, register, bottlenecks) and the Approval menu (inbox,
coming up, history, BCM board), for RA and RA Branch (`kind`)."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...models.ra import LEVELS, REASONS
from ...services.ra import monitoring, signoff
from ...services.ra.access import ANY_ACCESS, ANY_MANAGE
from ...services.ra.texts import role_title, step_codes
from .. import api_bp
from .common import (
    display_name,
    json_value,
    kind_arg,
    pick,
    require_kind,
    signoff_event,
    user_ref,
)

PAGE_SIZE = 25  # docs/design-system.md > Tables
# Register filter: has an approved RA, has a draft / one in sign-off, never approved.
STATES = ("approved", "draft", "in_signoff", "none")


def _parse_date(value: str | None) -> date | None:
    """Parse YYYY-MM-DD date string."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _page(rows: list, serialise, default: int = PAGE_SIZE) -> dict:
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = min(max(request.args.get("per_page", default, type=int), 1), 100)
    start = (page - 1) * per_page
    return {
        "items": [serialise(row) for row in rows[start : start + per_page]],
        "page": page,
        "per_page": per_page,
        "total": len(rows),
        "pages": (len(rows) + per_page - 1) // per_page,
    }


def _filters() -> monitoring.Filters:
    level = request.args.get("level") or None
    state = request.args.get("state") or None
    # Accept both 'from'/'to' (frontend) and 'date_from'/'date_to' (SCCA convention)
    date_from = request.args.get("date_from") or request.args.get("from")
    date_to = request.args.get("date_to") or request.args.get("to")
    return monitoring.Filters(
        kind=require_kind(kind_arg()),
        q=request.args.get("q", "").strip() or None,
        region=request.args.get("region") or None,
        level=level if level in (*LEVELS, "none") else None,
        state=state if state in STATES else None,
        reason=request.args.get("reason") if request.args.get("reason") in REASONS else None,
        date_from=_parse_date(date_from),
        date_to=_parse_date(date_to),
        ids=_ids(request.args.get("ids")),
    )


def _ids(value: str | None) -> tuple[int, ...] | None:
    """`ids=12,15`: only these buildings (the List tab's ticked rows)."""
    ids = tuple(int(part) for part in (value or "").split(",") if part.strip().isdigit())
    return ids or None


def _ref(assessment) -> dict | None:
    if assessment is None:
        return None
    return {
        "id": assessment.id,
        **pick(
            assessment,
            (
                "ref_no",
                "period_year",
                "assessment_date",
                "reason",
                "status",
                "current_signoff_role",
                "highest_residual_level",
                "approved_at",
            ),
        ),
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
        "current_step_title": role_title(
            assessment.formula_version, assessment.current_signoff_role
        ),
    }


def _location(row: monitoring.LocationRow) -> dict:
    return {
        "location": pick(row.location, ("id", "code", "kind", "name", "region", "area")),
        "approved": _ref(row.approved),
        "open": _ref(row.open),
        "assessment_count": row.count,
        "renewal_date": json_value(row.renewal_date),
        "days_left": row.days_left,
        "bucket": row.bucket,
        # Who made the RA shown (the one in force, else the open one), as SCCA's Assessor.
        "assessor": monitoring.assessor(row.approved or row.open),
        # The building's newest RAs, for the RAs popover (like SCCA's register history).
        "history": [
            _ref(assessment)
            for assessment in row.location.assessments[: monitoring.REGISTER_HISTORY]
        ],
    }


def _signoff(row: monitoring.SignoffRow) -> dict:
    assessment = row.assessment
    return {
        **_ref(assessment),
        "location": pick(assessment.location, ("id", "code", "kind", "name", "region")),
        "step": row.role,
        "step_title": role_title(assessment.formula_version, row.role),
        "signer": user_ref(row.signer),
        "waiting_since": json_value(row.waiting_since),
        "working_days_waiting": row.working_days_waiting,
        "working_days_in_signoff": row.working_days_in_signoff,
        "submitted_at": json_value(assessment.submitted_at),
        "submitted_by": display_name(assessment.submitted_by),
        "assessor": monitoring.assessor(assessment),
        # BCM board: False on an RA the caller made (as SCCA's): reminders only.
        "can_act": not signoff.is_assessor(assessment, current_user()),
        "reminders_sent": row.reminders_sent,
        "escalated_at": json_value(row.escalated_at),
        "level": row.level,
    }


# --- Monitoring -----------------------------------------------------------------------------


@api_bp.get("/ra/monitoring/overview")
@require_permission(*ANY_ACCESS)
def ra_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get("/ra/monitoring/renewals")
@require_permission(*ANY_ACCESS)
def ra_monitoring_renewals():
    rows, counts = monitoring.renewals(_filters())
    # The KPI cards filter the list to one bucket; the counts stay those of every bucket (as SCCA).
    bucket = request.args.get("bucket")
    if bucket in counts:
        rows = [row for row in rows if row.bucket == bucket]
    return jsonify(counts=counts, **_page(rows, _location))


@api_bp.get("/ra/monitoring/register")
@require_permission(*ANY_ACCESS)
def ra_monitoring_register():
    return jsonify(_page(monitoring.location_rows(_filters()), _location))


@api_bp.get("/ra/monitoring/bottlenecks")
@require_permission(*ANY_ACCESS)
def ra_monitoring_bottlenecks():
    kind = require_kind(kind_arg())
    role = request.args.get("step") or None
    filters = _filters()
    rows = monitoring.bottlenecks(
        kind,
        q=filters.q,
        role=role if role in step_codes(kind) else None,
        date_from=filters.date_from,
        date_to=filters.date_to,
    )
    return jsonify(_page(rows, _signoff))


@api_bp.get("/ra/monitoring/bottlenecks/step-averages")
@require_permission(*ANY_ACCESS)
def ra_monitoring_bottlenecks_step_averages():
    """Average working days per sign-off step, over approvals in the period."""
    filters = _filters()
    averages = monitoring.step_averages(filters)
    return jsonify(
        items=[
            {
                "step": avg.step,
                "step_title": avg.step_title,
                "approvals": avg.approvals,
                "average_working_days": avg.average_working_days,
            }
            for avg in averages
        ]
    )


@api_bp.get("/ra/monitoring/regions")
@require_permission(*ANY_ACCESS)
def ra_monitoring_regions():
    return jsonify(items=monitoring.regions(require_kind(kind_arg())))


# --- Approval -------------------------------------------------------------------------------


@api_bp.get("/ra/approvals/inbox")
@require_permission(*ANY_ACCESS)
def ra_approvals_inbox():
    return jsonify(_page(monitoring.inbox(require_kind(kind_arg()), current_user()), _signoff))


@api_bp.get("/ra/approvals/upcoming")
@require_permission(*ANY_ACCESS)
def ra_approvals_upcoming():
    return jsonify(
        _page(monitoring.upcoming(require_kind(kind_arg()), current_user()), _signoff, default=10)
    )


@api_bp.get("/ra/approvals/history")
@require_permission(*ANY_ACCESS)
def ra_approvals_history():
    events = monitoring.history(
        require_kind(kind_arg()),
        current_user(),
        request.args.get("action"),
        request.args.get("q", "").strip() or None,
    )

    def serialise(event) -> dict:
        assessment = event.assessment
        return {
            **signoff_event(event),
            "role_title": role_title(assessment.formula_version, event.role),
            "assessment": {
                **_ref(assessment),
                "location": pick(assessment.location, ("id", "code", "kind", "name", "region")),
            },
        }

    return jsonify(_page(events, serialise))


@api_bp.get("/ra/approvals/board")
@require_permission(*ANY_MANAGE)
def ra_approvals_board():
    kind = require_kind(kind_arg(), "manage")
    role = request.args.get("step") or None
    rows = monitoring.bottlenecks(
        kind,
        q=request.args.get("q", "").strip() or None,
        role=role if role in step_codes(kind) else None,
    )
    return jsonify(_page(rows, _signoff))


# --- Export ---------------------------------------------------------------------------------


@api_bp.get("/ra/monitoring/<view>.xlsx")
@require_permission(*ANY_ACCESS)
def ra_monitoring_export(view: str):
    """Export monitoring data to Excel. View: register, renewals, bottlenecks."""
    if view not in {"register", "renewals", "bottlenecks"}:
        return jsonify(error="Invalid view"), 400
    filters = _filters()
    try:
        data, count = monitoring.export(view, filters)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    filename = (
        f"ra_{view}_{filters.kind}_{filters.date_from or 'all'}_{filters.date_to or 'all'}.xlsx"
    )
    return send_file(
        BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
    )
