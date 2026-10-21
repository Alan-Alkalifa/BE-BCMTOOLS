"""RA Monitoring (overview, renewals, register, bottlenecks) and the Approval menu (inbox,
coming up, history, BCM board), for RA and RA Branch (`kind`)."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...models.ra import KIND_SIGNOFF_ROLES, LEVELS
from ...services.ra import monitoring
from ...services.ra.access import ACCESS, MANAGE
from .. import api_bp
from .common import display_name, json_value, kind_arg, pick, user_ref

PAGE_SIZE = 25  # docs/design-system.md > Tables
# Register filter: has an approved RA, has a draft / one in sign-off, never approved.
STATES = ("approved", "draft", "in_signoff", "none")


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
    return monitoring.Filters(
        kind=kind_arg(),
        q=request.args.get("q", "").strip() or None,
        region=request.args.get("region") or None,
        level=level if level in (*LEVELS, "none") else None,
        state=state if state in STATES else None,
    )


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
                "status",
                "current_signoff_role",
                "highest_residual_level",
                "approved_at",
            ),
        ),
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
    }


def _location(row: monitoring.LocationRow) -> dict:
    return {
        "location": pick(row.location, ("id", "kind", "name", "region")),
        "approved": _ref(row.approved),
        "open": _ref(row.open),
        "assessment_count": row.count,
        "renewal_date": json_value(row.renewal_date),
        "days_left": row.days_left,
        "bucket": row.bucket,
        "lic_name": (row.approved or row.open).lic_name if (row.approved or row.open) else None,
    }


def _signoff(row: monitoring.SignoffRow) -> dict:
    assessment = row.assessment
    return {
        **_ref(assessment),
        "location": pick(assessment.location, ("id", "kind", "name", "region")),
        "step": row.role,
        "signer": user_ref(row.signer),
        "waiting_since": json_value(row.waiting_since),
        "working_days_waiting": row.working_days_waiting,
        "working_days_in_signoff": row.working_days_in_signoff,
        "submitted_at": json_value(assessment.submitted_at),
        "submitted_by": display_name(assessment.submitted_by),
    }


# --- Monitoring -----------------------------------------------------------------------------


@api_bp.get("/ra/monitoring/overview")
@require_permission(ACCESS)
def ra_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get("/ra/monitoring/renewals")
@require_permission(ACCESS)
def ra_monitoring_renewals():
    rows, counts = monitoring.renewals(_filters())
    return jsonify(counts=counts, **_page(rows, _location))


@api_bp.get("/ra/monitoring/register")
@require_permission(ACCESS)
def ra_monitoring_register():
    return jsonify(_page(monitoring.location_rows(_filters()), _location))


@api_bp.get("/ra/monitoring/bottlenecks")
@require_permission(ACCESS)
def ra_monitoring_bottlenecks():
    kind = kind_arg()
    role = request.args.get("step") or None
    rows = monitoring.bottlenecks(
        kind,
        q=request.args.get("q", "").strip() or None,
        role=role if role in KIND_SIGNOFF_ROLES[kind] else None,
    )
    return jsonify(_page(rows, _signoff))


@api_bp.get("/ra/monitoring/regions")
@require_permission(ACCESS)
def ra_monitoring_regions():
    return jsonify(items=monitoring.regions(kind_arg()))


# --- Approval -------------------------------------------------------------------------------


@api_bp.get("/ra/approvals/inbox")
@require_permission(ACCESS)
def ra_approvals_inbox():
    return jsonify(_page(monitoring.inbox(kind_arg(), current_user()), _signoff))


@api_bp.get("/ra/approvals/upcoming")
@require_permission(ACCESS)
def ra_approvals_upcoming():
    return jsonify(_page(monitoring.upcoming(kind_arg(), current_user()), _signoff, default=10))


@api_bp.get("/ra/approvals/history")
@require_permission(ACCESS)
def ra_approvals_history():
    events = monitoring.history(kind_arg(), current_user(), request.args.get("action"))

    def serialise(event) -> dict:
        assessment = event.assessment
        return {
            "action": event.action,
            "role": event.role,
            "comment": event.comment,
            "at": json_value(event.created_at),
            "assessment": {
                **_ref(assessment),
                "location": pick(assessment.location, ("id", "kind", "name", "region")),
            },
        }

    return jsonify(_page(events, serialise))


@api_bp.get("/ra/approvals/board")
@require_permission(MANAGE)
def ra_approvals_board():
    kind = kind_arg()
    role = request.args.get("step") or None
    rows = monitoring.bottlenecks(kind, role=role if role in KIND_SIGNOFF_ROLES[kind] else None)
    return jsonify(_page(rows, _signoff))
