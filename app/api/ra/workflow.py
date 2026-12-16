"""RA Monitoring (overview, renewals, register, bottlenecks) and the Approval menu (inbox,
coming up, history, BCM board), for RA and RA Branch (`kind`)."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaLocation, User
from ...models.ra import LEVELS, REASONS, RENEWAL_REASON
from ...schemas.ra import BulkNudgeIn, GenerateIn
from ...services.admin import audit
from ...services.auth import users as user_service
from ...services.ra import access, monitoring, reminders, renewals, scope, signoff, windows
from ...services.ra.access import ANY_ACCESS, ANY_EDIT, ANY_MANAGE
from ...services.ra.texts import role_short, role_title, step_codes
from ...services.scca.workdays import local_today
from .. import api_bp
from .common import (
    at,
    body,
    display_name,
    get_assessment,
    json_value,
    kind_arg,
    page_rows,
    pick,
    ranked,
    require_kind,
    signoff_event,
    sort_requested,
    sorted_rows,
    user_ref,
)

PAGE_SIZE = 25  # docs/design-system.md > Tables
# Monitoring's status filter, grouped as SCCA's: a final RA; Draft (every draft, Waiting for
# submission: never returned, Need revision, In revision; "returned" is either of the last two);
# In approval (every one, Escalated); or no final RA yet.
STATES = (
    "approved", "draft", "waiting_submission", "need_revision", "in_revision", "returned",
    "in_signoff", "escalated", "none",
)  # fmt: skip


def _parse_date(value: str | None) -> date | None:
    """Parse YYYY-MM-DD date string."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _page(rows: list, serialise, default: int = PAGE_SIZE, keys: dict | None = None) -> dict:
    """One page of `rows`. With `?sort=` naming a column of `keys`, every row is serialised and
    sorted first (as SCCA's tables), else only the page is serialised, in the service order."""
    if keys and sort_requested(keys):
        return page_rows(sorted_rows([serialise(row) for row in rows], keys), default)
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


def _scope(kind: str):
    """As SCCA's: BCM and management see every RA of the side; everyone else sees the
    locations of the RAs they make, are the LIC or LICOM of or sign, and those their access
    scope opens for an Annual review. One scope for every Monitoring tab (Overview, Renewals,
    List, Approval and their exports), so the same filters give the same numbers on each.
    Returns (location ids, assessment ids), None for everything."""
    permissions, user = current_permissions(), current_user()
    if scope.is_bcm(permissions, kind):
        return None, None
    assessments = scope.involved_assessment_ids(user, kind)
    locations = set(
        db.session.scalars(
            db.select(RaAssessment.location_id).where(RaAssessment.id.in_(assessments or [0]))
        )
    )
    locations |= scope.scoped_location_ids(user, permissions, kind) or set()
    return frozenset(locations), frozenset(assessments)


# The Renewals list's windows (`bucket`): one per card, and due_90 (31-90 days) of older links.
WINDOWS = (*monitoring.BANDS, "due_90")


def _filters() -> monitoring.Filters:
    level = request.args.get("level") or None
    state = request.args.get("state") or None
    # Accept both 'from'/'to' (frontend) and 'date_from'/'date_to' (SCCA convention)
    date_from = request.args.get("date_from") or request.args.get("from")
    date_to = request.args.get("date_to") or request.args.get("to")
    kind = require_kind(kind_arg())
    locations, assessments = _scope(kind)
    return monitoring.Filters(
        kind=kind,
        locations=locations,
        assessments=assessments,
        **{name: request.args.get(name) or None for name in monitoring.ORG_FIELDS},
        q=request.args.get("q", "").strip() or None,
        region=request.args.get("region") or None,
        level=level if level in (*LEVELS, "none") else None,
        state=state if state in STATES else None,
        reason=request.args.get("reason") if request.args.get("reason") in REASONS else None,
        date_from=_parse_date(date_from),
        date_to=_parse_date(date_to),
        ids=_ids(request.args.get("ids")),
        window=request.args.get("bucket") if request.args.get("bucket") in WINDOWS else None,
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
        "revision_state": signoff.revision_state(assessment),
        "current_step_title": role_title(
            assessment.formula_version, assessment.current_signoff_role
        ),
        "current_step_short": role_short(
            assessment.formula_version, assessment.current_signoff_role
        ),
        # The user may open it (scope.can_view): a link, else plain text.
        "can_open": scope.can_view(assessment, current_user(), current_permissions()),
    }


LOCATION_FIELDS = ("id", "code", "kind", "name", "region", "area", *monitoring.ORG_FIELDS)


def _location(row: monitoring.LocationRow) -> dict:
    return {
        "location": pick(row.location, LOCATION_FIELDS),
        "approved": _ref(row.approved),
        "open": _ref(row.open),
        "assessment_count": row.count,
        "renewal_date": json_value(row.renewal_date),
        "days_left": row.days_left,
        "bucket": row.bucket,
        "renewal_band": row.band,
        # Who made the RA shown (the current one, else the open one), as SCCA's Assessor.
        "assessor": monitoring.assessor(row.approved or row.open),
        "licom": monitoring.licom(row.approved or row.open),
        # Generate annual review suggests the last final's LICOM.
        "licom_user_id": row.approved.licom_user_id if row.approved else None,
        # The building's newest RAs, for the RAs popover (like SCCA's register history).
        "history": [
            _ref(assessment)
            for assessment in row.location.assessments[: monitoring.REGISTER_HISTORY]
        ],
    }


# Sortable columns, by the frontend's column ids (as SCCA's tables).
WAIT_ORDER = ("ok", "reminder", "escalated")


def _sub_directorate(row: dict):
    location = row.get("location") or {}
    return location.get("sub_directorate") or (
        location.get("region") if location.get("kind") == "branch" else None
    )


def _group(row: dict):
    location = row.get("location") or {}
    return location.get("org_group") or location.get("area")


LOCATION_SORT = {
    "location": at("location", "name"),
    "code": at("location", "code"),
    "directorate": at("location", "directorate"),
    "sub_directorate": _sub_directorate,
    "group": _group,
    "level": ranked(LEVELS, "approved", "highest_residual_level"),
    "approved": at("approved", "ref_no"),
    "approved_date": at("approved", "approved_at"),
    "renewal_date": at("renewal_date"),
    "days_left": at("days_left"),
    "assessor": at("assessor"),
    "licom": at("licom"),
    "open": at("open", "status"),
    "open_step": at("open", "current_step_short"),
    "assessment_count": at("assessment_count"),
}
RENEWAL_SORT = {
    **LOCATION_SORT,
    "renewal": at("renewal_status"),
    "renewal_ref": at("open", "ref_no"),
    "renewal_step": at("open", "current_step_short"),
}
SIGNOFF_SORT = {
    "assessment": at("location", "name"),
    "ref_no": at("ref_no"),
    "highest_residual_level": ranked(LEVELS, "highest_residual_level"),
    "step": at("step_short"),
    "signer": at("signer", "name"),
    "submitted_at": at("submitted_at"),
    "submitted_by": at("submitted_by"),
    "level": ranked(WAIT_ORDER, "level"),
    "waiting_since": at("waiting_since"),
    "working_days_waiting": at("working_days_waiting"),
    "working_days_in_signoff": at("working_days_in_signoff"),
    "reminders_sent": at("reminders_sent"),
    "escalated_at": at("escalated_at"),
    "my_step": at("my_step_short"),
    "steps_before_mine": at("steps_before_mine"),
}
HISTORY_SORT = {
    "at": at("at"),
    "assessment": at("assessment", "location", "name"),
    "role": at("role_short"),
    "action": at("action"),
    "decision": at("decision"),
    "status_now": at("assessment", "status"),
}


def _signoff(row: monitoring.SignoffRow) -> dict:
    assessment = row.assessment
    return {
        **_ref(assessment),
        "location": pick(assessment.location, ("id", "code", "kind", "name", "region")),
        "step": row.role,
        "step_title": role_title(assessment.formula_version, row.role),
        "step_short": role_short(assessment.formula_version, row.role),
        # LIC or LICOM step: the board's Reassign says who the new signer becomes (the LICOM).
        "step_team": signoff.team_step(assessment, row.role),
        "assessor_id": monitoring.assessor_id(assessment),
        "licom_id": assessment.licom_user_id,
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
        # Coming up only: the user's later step and how many steps sign before it.
        **(
            {
                "my_step": row.my_step,
                "my_step_title": role_title(assessment.formula_version, row.my_step),
                "my_step_short": role_short(assessment.formula_version, row.my_step),
                "steps_before_mine": row.steps_before_mine,
            }
            if row.my_step
            else {}
        ),
    }


def _sorted_objects(rows: list, serialise, keys: dict) -> list:
    """The rows in the order the table shows them (`?sort=`), for an Excel export that writes the
    objects themselves; the service order without a sort."""
    if not sort_requested(keys):
        return rows
    serialised = [{**serialise(row), "_index": index} for index, row in enumerate(rows)]
    return [rows[item["_index"]] for item in sorted_rows(serialised, keys)]


# --- Monitoring -----------------------------------------------------------------------------


@api_bp.get("/ra/monitoring/overview")
@require_permission(*ANY_ACCESS)
def ra_monitoring_overview():
    return jsonify(monitoring.overview(_filters()))


@api_bp.get("/ra/monitoring/renewals")
@require_permission(*ANY_ACCESS)
def ra_monitoring_renewals():
    # A card picked (`bucket`) narrows the list to its window; the counts stay those of every
    # window (as SCCA's).
    rows, counts = monitoring.renewals(_filters())
    rules = scope.active_rules()
    permissions, user = current_permissions(), current_user()

    kind = require_kind(kind_arg())
    live = windows.live_windows(kind)

    def serialise(row: monitoring.LocationRow) -> dict:
        state = scope.LocationState(row.location, row.approved, row.open)
        allowed = renewals.can_generate(state, user, permissions, rules)
        # Annual review marked "Windows only": only in its window, for what is due by the
        # cut-off (or under a BCM window exception).
        problem = (
            windows.start_problem(
                kind,
                RENEWAL_REASON,
                row.location.id,
                row.location.name,
                state.due_date,
                windows=live,
            )
            if allowed
            else None
        )
        return {
            **_location(row),
            # As SCCA's: the renewal's status, and whether this user may generate it.
            "renewal_status": row.open.status if row.open else "not_started",
            "can_generate": allowed and problem is None,
            "window_problem": problem,
        }

    return jsonify(
        counts=counts,
        # The Annual review's availability and window today (the Renewals window bar).
        window=windows.reason_state(kind, RENEWAL_REASON, windows=live),
        contributor_levels=scope.contributor_levels(rules),
        **_page(rows, serialise, keys=RENEWAL_SORT),
    )


@api_bp.get("/ra/monitoring/renewals/contributors")
@require_permission(*ANY_EDIT)
def ra_renewal_contributors():
    """LICOM picker of Generate annual review: active users of the access rules' contributor
    levels (D-2 by default) from any directorate, with access to the side."""
    kind = require_kind(kind_arg())
    levels = scope.contributor_levels()
    rows = user_service.search(
        request.args.get("q", "").strip(), access.code(kind), limit=20, levels=levels
    )
    me = current_user()
    return jsonify(
        levels=levels,
        items=[
            {
                "id": user.id,
                "display_name": user.display_name,
                "email": user.email,
                "job_title": user.job_title,
                "division": user.division,
                "directorate": user.directorate,
                "org_level": user.org_level,
            }
            for user in rows
            if me is None or user.id != me.id
        ],
    )


@api_bp.post("/ra/monitoring/renewals/generate")
@require_permission(*ANY_EDIT)
def ra_generate_renewals():
    """Generate annual review for one or more last final RAs: created, skipped, refused."""
    data = GenerateIn.model_validate(request.get_json(silent=True) or {})
    return jsonify(
        renewals.generate(
            data.assessment_ids, current_user(), current_permissions(), data.licom_user_id
        )
    )


@api_bp.get("/ra/monitoring/org-values")
@require_permission(*ANY_ACCESS)
def ra_monitoring_org_values():
    """Directorates, sub directorates, divisions and departments for the Monitoring filters."""
    return jsonify(monitoring.org_values(_filters()))


def _history_location() -> int:
    location_id = request.args.get("location_id", type=int)
    if not location_id:
        raise ValidationFailed({"location_id": "Name the building."})
    return location_id


@api_bp.get("/ra/monitoring/location-ras")
@require_permission(*ANY_ACCESS)
def ra_monitoring_location_ras():
    """List > RA(s): every RA of one location, newest first (as SCCA's Register > SCCA(s))."""
    rows = monitoring.location_history(_filters(), _history_location())

    def serialise(assessment) -> dict:
        return {
            **_ref(assessment),
            "assessor": monitoring.assessor(assessment),
            "licom": monitoring.licom(assessment),
            "mark": monitoring.history_mark(assessment, rows),
        }

    return jsonify(_page(rows, serialise))


@api_bp.get("/ra/monitoring/register")
@require_permission(*ANY_ACCESS)
def ra_monitoring_register():
    return jsonify(_page(monitoring.location_rows(_filters()), _location, keys=LOCATION_SORT))


@api_bp.get("/ra/monitoring/bottlenecks")
@require_permission(*ANY_ACCESS)
def ra_monitoring_bottlenecks():
    kind = require_kind(kind_arg())
    role = request.args.get("step") or None
    filters = _filters()
    rows = monitoring.bottlenecks(
        kind, role=role if role in step_codes(kind) else None, filters=filters, listed=True
    )
    return jsonify(_page(rows, _signoff, keys=SIGNOFF_SORT))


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
                "step_short": avg.step_short,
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
    rows = monitoring.inbox(require_kind(kind_arg()), current_user())
    return jsonify(_page(rows, _signoff, keys=SIGNOFF_SORT))


@api_bp.get("/ra/approvals/upcoming")
@require_permission(*ANY_ACCESS)
def ra_approvals_upcoming():
    return jsonify(
        _page(
            monitoring.upcoming(require_kind(kind_arg()), current_user()),
            _signoff,
            default=10,
            keys=SIGNOFF_SORT,
        )
    )


def _history_rows(kind: str) -> list:
    """My history's rows with its filters (also the Excel export's), as SCCA's: search,
    decision, step, highest residual, reason and the day (From / To); `action`, the older
    filter, still works."""
    decision = request.args.get("decision")
    step = request.args.get("step")
    level = request.args.get("level")
    reason = request.args.get("reason")
    return monitoring.history(
        kind,
        current_user(),
        request.args.get("action"),
        request.args.get("q", "").strip() or None,
        decision=decision if decision in monitoring.DECISIONS else None,
        step=step if step in step_codes(kind) else None,
        level=level if level in (*LEVELS, "none") else None,
        reason=reason if reason in REASONS else None,
        date_from=_parse_date(request.args.get("date_from") or request.args.get("from")),
        date_to=_parse_date(request.args.get("date_to") or request.args.get("to")),
    )


def _history_event(event) -> dict:
    assessment = event.assessment
    user = current_user()
    kind = monitoring.history_kind(event, user)
    return {
        **signoff_event(event),
        "role_title": role_title(assessment.formula_version, event.role),
        "role_short": role_short(assessment.formula_version, event.role),
        # SCCA's Decision column: the user's view of the event, who acted when it wasn't them,
        # and the note.
        "kind": kind,
        "decision": monitoring.HISTORY_KINDS.get(kind, event.action),
        "by": monitoring.history_by(event, user),
        "note": event.comment,
        # A review comment (My comments): the tab it is on.
        "tab": getattr(event, "tab", None),
        "assessment": {
            **_ref(assessment),
            "location": pick(assessment.location, ("id", "code", "kind", "name", "region")),
        },
    }


@api_bp.get("/ra/approvals/history")
@require_permission(*ANY_ACCESS)
def ra_approvals_history():
    events = _history_rows(require_kind(kind_arg()))
    return jsonify(_page(events, _history_event, keys=HISTORY_SORT))


BOARD_WAIT = ("ok", "reminder", "escalated")


def _board(kind: str) -> tuple[list, dict]:
    """The BCM board's rows with its filters (also the Excel export's): step, reason, waiting
    time, highest residual, approver, search and an assessment-date range, as SCCA's board."""
    role = request.args.get("step") or None
    reason = request.args.get("reason")
    reason = reason if reason in REASONS else None
    wait = request.args.get("wait")
    level = request.args.get("level")
    date_from = _parse_date(request.args.get("date_from") or request.args.get("from"))
    date_to = _parse_date(request.args.get("date_to") or request.args.get("to"))
    q = request.args.get("q", "").strip() or None
    approver_id = request.args.get("approver_id", type=int)
    role = role if role in step_codes(kind) else None
    wait = wait if wait in BOARD_WAIT else None
    level = level if level in (*LEVELS, "none") else None
    rows = monitoring.bottlenecks(
        kind,
        q=q,
        role=role,
        date_from=date_from,
        date_to=date_to,
        wait=wait,
        level=level,
        approver_id=approver_id,
        reason=reason,
    )
    approver = db.session.get(User, approver_id) if approver_id else None
    described = {
        "step": role_short_of(kind, role),
        "reason": REASONS.get(reason) if reason else None,
        "wait": monitoring.WAIT_LABELS.get(wait) if wait else None,
        "level": level,
        "approver": approver.display_name if approver else None,
        "date_from": date_from,
        "date_to": date_to,
        "q": q,
    }
    return rows, described


def role_short_of(kind: str, role: str | None) -> str | None:
    """A step's short name in the active version (for the export's filter line)."""
    if not role:
        return None
    from ...services.ra.formula import active_version

    version = active_version(kind)
    return (role_short(version, role) if version else None) or role


@api_bp.get("/ra/approvals/board")
@require_permission(*ANY_MANAGE)
def ra_approvals_board():
    kind = require_kind(kind_arg(), "manage")
    rows, _ = _board(kind)
    return jsonify(_page(rows, _signoff, keys=SIGNOFF_SORT))


@api_bp.post("/ra/approvals/nudge")
@require_permission(*ANY_MANAGE)
def ra_bulk_nudge():
    """BCM board > Send reminder (n): the same rules as one reminder. An RA no longer in sign-off,
    a step without a signer or a signer already reminded today is skipped; an email that could
    not be sent is failed."""
    data = body(BulkNudgeIn)
    sent, skipped, failed = [], [], []
    for assessment_id in dict.fromkeys(data.assessment_ids):
        try:
            assessment = get_assessment(assessment_id, "manage")
        except HTTPException as error:
            skipped.append({"id": assessment_id, "reason": error.description})
            continue
        item = {"id": assessment.id, "ref_no": assessment.ref_no}
        problem = reminders.nudge_problem(assessment)
        if problem:
            skipped.append({**item, "reason": problem})
            continue
        (sent if reminders.nudge(assessment, current_user()) else failed).append(item)
    return jsonify(sent=sent, skipped=skipped, failed=failed)


APPROVAL_EXPORTS = {
    "inbox": ("My approval inbox", "My inbox"),
    "history": ("My approval history", "My history"),
    "board": ("BCM approval board", None),
}


@api_bp.get("/ra/approvals/<view>.xlsx")
@require_permission(*ANY_ACCESS)
def ra_approvals_export(view: str):
    """Excel of an Approval tab: my inbox, my history, the BCM board (with its filters), in the
    table's order (`?sort=`, as SCCA's)."""
    if view not in APPROVAL_EXPORTS:
        abort(404)
    kind = require_kind(kind_arg(), "manage" if view == "board" else "access")
    title, filter_text = APPROVAL_EXPORTS[view]
    if view == "inbox":
        rows = _sorted_objects(monitoring.inbox(kind, current_user()), _signoff, SIGNOFF_SORT)
        columns = monitoring.signoff_columns(kind)
    elif view == "history":
        rows = _sorted_objects(_history_rows(kind), _history_event, HISTORY_SORT)
        columns = monitoring.history_columns(kind, current_user())
    else:
        board_rows, described = _board(kind)
        rows = _sorted_objects(board_rows, _signoff, SIGNOFF_SORT)
        filter_text = monitoring.describe_board(described)
        columns = monitoring.signoff_columns(kind, board=True)
    content, count = monitoring.write_workbook(kind, title, filter_text, columns, rows)
    audit.record(
        "ra.monitoring_exported",
        current_user(),
        detail={"view": f"approvals_{view}", "rows": count},
    )
    db.session.commit()
    prefix = monitoring.MODULE_TITLES.get(kind, "RA").replace(" ", "-")
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{prefix}-approval-{view}-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


# --- Export ---------------------------------------------------------------------------------


@api_bp.get("/ra/monitoring/<view>.xlsx")
@require_permission(*ANY_ACCESS)
def ra_monitoring_export(view: str):
    """Export monitoring data to Excel. View: register, renewals, bottlenecks, location-ras
    (one location's RA history)."""
    if view not in {"register", "renewals", "bottlenecks", "location-ras"}:
        return jsonify(error="Invalid view"), 400
    filters = _filters()
    if view == "location-ras":
        location_id = _history_location()
        data, count = monitoring.export("location_ras", filters, location_id)
        location = db.session.get(RaLocation, location_id)
        code = (location.code if location else None) or str(location_id)
        audit.record(
            "ra.monitoring_exported",
            current_user(),
            detail={"view": "location_ras", "building": code, "rows": count},
        )
        db.session.commit()
        return send_file(
            BytesIO(data),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"{code}-RA-history.xlsx",
            max_age=0,
        )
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
