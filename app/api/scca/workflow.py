"""SCCA Monitoring, Start renewal, the Approval menu (inbox, history, BCM board and its
actions), evidence files and the SCCA settings."""

from __future__ import annotations

from datetime import date
from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaAssessment, SccaAttachment
from ...models.scca import ATTACHMENT_MAX_BYTES, CATEGORIES
from ...schemas.scca.assessment import BulkNudgeIn, GenerateIn, ReassignIn, SccaSettingsIn
from ...services.admin import audit
from ...services.auth import users as user_service
from ...services.scca import (
    access,
    approval,
    approvals,
    assessments,
    monitoring,
    renewals,
    revision,
    scope,
    settings,
    windows,
)
from ...services.scca import config as scca_config
from ...services.scca.config import known_step_codes
from ...services.scca.formula import active_version
from ...services.scca.workdays import local_today
from .. import api_bp
from .assessments import _detail, _get, _outcome, _roles

PAGE_SIZE = 20  # docs/design-system.md > Tables (10, 20, 50 or 100 rows per page)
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


def _scope(directorate: bool = False) -> frozenset[int] | None:
    """Monitoring shows BCM and management every SCCA (scca.monitor); everyone else sees the
    SCCAs they assess, contribute to or sign. With `directorate` (Renewals), also the SCCAs of
    the applications an access scope rule opens to them for an Annual review."""
    roles = _roles()
    if MONITOR_ALL in roles or access.is_admin(roles) or scope.is_bcm(roles):
        return None
    user = current_user()
    query = access.visible_to(db.select(SccaAssessment.id), user, roles)
    ids = set(db.session.scalars(query))
    reason = scope.annual_reason() if directorate else None
    if reason:
        app_ids = scope.scoped_application_ids(user, roles, reason) or set()
        if app_ids:
            ids |= set(
                db.session.scalars(
                    db.select(SccaAssessment.id).where(SccaAssessment.application_id.in_(app_ids))
                )
            )
    return frozenset(ids)


def _categories() -> tuple[str, ...]:
    return tuple(
        value
        for value in request.args.getlist("category")
        for value in value.split(",")
        if value in CATEGORIES
    )


MONITORING_STATUSES = monitoring.STATUS_FILTERS


def _filters(directorate_scope: bool = False) -> monitoring.Filters:
    categories = _categories()
    status = request.args.get("status")
    return monitoring.Filters(
        scope=_scope(directorate_scope),
        date_from=_date("from"),
        date_to=_date("to"),
        categories=categories,
        status=status if status in MONITORING_STATUSES else None,
        department=request.args.get("department") or None,
        q=request.args.get("q", "").strip() or None,
        reason=request.args.get("reason") or None,
        directorate=request.args.get("directorate") or None,
        sub_directorate=request.args.get("sub_directorate") or None,
        division=request.args.get("division") or None,
    )


def _ref_of(key: str, field: str = "ref_no"):
    return lambda row: ((row.get(key) or {}).get(field)) if isinstance(row.get(key), dict) else None


def _sort_key(value):
    if value is None or value == "":
        return (1, 0, "")
    if isinstance(value, bool):
        return (0, 0, int(value))
    if isinstance(value, (int, float)):
        return (0, 0, value)
    return (0, 1, str(value).lower())


def _sorted(rows: list, keys: dict):
    """Sort rows by `?sort=<column>&dir=asc|desc`; unknown columns keep the service order.
    Empty values always come last, whichever way the column runs."""
    name = request.args.get("sort")
    getter = keys.get(name) if name else None
    if getter is None:
        return rows
    descending = request.args.get("dir") == "desc"
    filled = [row for row in rows if _sort_key(getter(row))[0] == 0]
    empty = [row for row in rows if _sort_key(getter(row))[0] == 1]
    filled.sort(key=lambda row: _sort_key(getter(row)), reverse=descending)
    return filled + empty


def _field(name: str):
    return lambda row: row.get(name)


RENEWAL_SORT = {
    "application_name": _field("application_name"),
    "application_code": _field("application_code"),
    "directorate": _field("directorate"),
    "sub_directorate": _field("sub_directorate"),
    "department": _field("department"),
    "category": _field("category"),
    "last_final": _ref_of("last_final"),
    "last_final_date": _ref_of("last_final", "finalised_at"),
    "renewal_date": _field("renewal_date"),
    "days_left": _field("days_left"),
    "assessor": _field("assessor"),
    "contributor": _field("contributor"),
    "renewal_status": _field("renewal_status"),
    "renewal_ref": _ref_of("renewal"),
    "renewal_step": _ref_of("renewal", "pending_step"),
}
REGISTER_SORT = {
    "application_name": _field("application_name"),
    "application_code": _field("application_code"),
    "directorate": _field("directorate"),
    "sub_directorate": _field("sub_directorate"),
    "department": _field("department"),
    "category": _field("category"),
    "latest_final": _ref_of("latest_final"),
    "latest_final_date": _ref_of("latest_final", "finalised_at"),
    "renewal_date": _field("renewal_date"),
    "status": lambda row: (row.get("open") or {}).get("status") or row.get("latest_status"),
    "current_step": _ref_of("open", "pending_step"),
    "assessor": _field("assessor"),
    "contributor": _field("contributor"),
    "it_support": _field("it_support"),
    "scca_count": _field("scca_count"),
}
BOTTLENECK_SORT = {
    "application_name": _field("application_name"),
    "ref_no": _field("ref_no"),
    "department": _field("department"),
    "category": _field("category"),
    "reason": _field("reason"),
    "step_title": _field("step_title"),
    "approver": _field("approver"),
    "waiting_since": _field("waiting_since"),
    "working_days_waiting": _field("working_days_waiting"),
    "level": lambda row: {"ok": 0, "reminder": 1, "escalated": 2}.get(row.get("level")),
    "reminders_sent": _field("reminders_sent"),
    "escalated_at": _field("escalated_at"),
    "submitted_at": _field("submitted_at"),
    "working_days_in_approval": _field("working_days_in_approval"),
}
INBOX_SORT = {
    "application_name": _field("application_name"),
    "waiting_since": _field("waiting_since"),
    "ref_no": _field("ref_no"),
    "category": _field("category"),
    "step_title": _field("step_title"),
    "submitted_at": _field("submitted_at"),
    "submitted_by": _field("submitted_by"),
    "level": BOTTLENECK_SORT["level"],
    "working_days_waiting": _field("working_days_waiting"),
    "reminders_sent": _field("reminders_sent"),
}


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


@api_bp.get("/scca/monitoring/org-values")
@require_permission("scca.access")
def scca_monitoring_org_values():
    """Directorates, sub directorates, divisions and departments for the Monitoring filters."""
    return jsonify(monitoring.org_values(_filters()))


def _mark_generate(rows: list[dict]) -> None:
    """Each renewal row's `can_generate`: no open SCCA yet, the user has `scca.create`, and an
    access rule lets them generate for it (BCM always) or they edit the last final."""
    roles = _roles()
    user = current_user()
    if "scca.create" not in roles or user is None:
        for row in rows:
            row["can_generate"] = False
        return
    rules = scope.active_rules()
    reason = scope.annual_reason()
    states = scope.app_states([row["application_id"] for row in rows if row["application_id"]])
    final_ids = [row["last_final"]["id"] for row in rows]
    editors = {
        sid: (created_by, contributor)
        for sid, created_by, contributor in db.session.execute(
            db.select(
                SccaAssessment.id, SccaAssessment.created_by_id, SccaAssessment.contributor_id
            ).where(SccaAssessment.id.in_(final_ids or [0]))
        )
    }
    version = active_version()
    cfg = scca_config.for_version(version) if version is not None else None
    live = windows.live_windows()
    for row in rows:
        state = states.get(row["application_id"])
        editor = user.id in editors.get(row["last_final"]["id"], ())
        row["can_generate"] = bool(
            state is not None
            and row["renewal"] is None
            and reason
            and (editor or scope.allowed(user, roles, state, reason, generate=True, rules=rules))
        )
        # Annual review marked "Windows only": only in its window, for what is due by the
        # cut-off (or under a BCM window exception).
        problem = (
            windows.start_problem(
                cfg,
                reason,
                row["application_id"],
                row.get("application_code"),
                state.due_date if state else None,
                windows=live,
            )
            if cfg is not None and row["can_generate"]
            else None
        )
        row["window_problem"] = problem
        if problem:
            row["can_generate"] = False


@api_bp.get("/scca/monitoring/renewals")
@require_permission("scca.access")
def scca_monitoring_renewals():
    rows = monitoring.renewals(_filters(directorate_scope=True))
    buckets = ("overdue", "due_30", "due_90")
    counts = {bucket: sum(1 for r in rows if r["bucket"] == bucket) for bucket in buckets}
    # The KPI cards filter the list to one bucket; the counts stay those of every bucket.
    bucket = request.args.get("bucket")
    if bucket in buckets:
        rows = [row for row in rows if row["bucket"] == bucket]
    page = _page(_sorted(rows, RENEWAL_SORT))
    _mark_generate(page["items"])
    return jsonify(
        **page,
        counts=counts,
        contributor_levels=scope.contributor_levels(),
        window=_annual_window(),
    )


def _annual_window() -> dict | None:
    """The Annual review's availability and window today (the Renewals window bar)."""
    version = active_version()
    reason = scope.annual_reason()
    if version is None or not reason:
        return None
    current = windows.current(scca_config.for_version(version))
    return next((row for row in current["reasons"] if row["code"] == reason), None)


@api_bp.get("/scca/monitoring/renewals/contributors")
@require_permission("scca.create")
def scca_renewal_contributors():
    """Contributor picker of Generate annual review: active users of the access rules'
    contributor levels (D-2 by default) from any directorate, with SCCA access."""
    levels = scope.contributor_levels()
    rows = user_service.search(
        request.args.get("q", "").strip(), "scca.access", limit=20, levels=levels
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


@api_bp.post("/scca/monitoring/renewals/generate")
@require_permission("scca.create")
def scca_generate_renewals():
    """Generate annual review for one or more last final SCCAs: Created n, skipped m."""
    data = GenerateIn.model_validate(request.get_json(silent=True) or {})
    version = active_version()
    if version is None:
        abort(503)
    result = renewals.generate(
        data.assessment_ids, data.contributor_id, current_user(), _roles(), version
    )
    return jsonify(result)


@api_bp.get("/scca/monitoring/application-sccas")
@require_permission("scca.access")
def scca_monitoring_application_sccas():
    """Register > SCCA(s): every SCCA of one application, newest first."""
    key = request.args.get("key", "").strip()
    if not key:
        raise ValidationFailed({"key": "Name the application."})
    return jsonify(**_page(monitoring.application_sccas(_filters(), key)))


@api_bp.get("/scca/monitoring/application-sccas.xlsx")
@require_permission("scca.access")
def scca_monitoring_application_sccas_export():
    key = request.args.get("key", "").strip()
    if not key:
        raise ValidationFailed({"key": "Name the application."})
    filters = _filters()
    rows = monitoring.application_sccas(filters, key)
    content, count = monitoring.export("application_sccas", filters, rows)
    code = (rows[0]["application_code"] if rows else None) or key
    audit.record(
        "scca.monitoring_exported",
        current_user(),
        detail={"view": "application_sccas", "application": code, "rows": count},
    )
    db.session.commit()
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in code)
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"SCCA-{safe}-history.xlsx",
        max_age=0,
    )


@api_bp.get("/scca/monitoring/register")
@require_permission("scca.access")
def scca_monitoring_register():
    return jsonify(**_page(_sorted(monitoring.register(_filters()), REGISTER_SORT)))


@api_bp.get("/scca/monitoring/bottlenecks")
@require_permission("scca.access")
def scca_monitoring_bottlenecks():
    filters = _filters()
    return jsonify(
        **_page(_sorted(monitoring.bottlenecks(filters), BOTTLENECK_SORT)),
        step_averages=monitoring.step_averages(filters),
    )


@api_bp.get("/scca/monitoring/<view>.xlsx")
@require_permission("scca.access")
def scca_monitoring_export(view: str):
    if view not in monitoring.EXPORTS:
        abort(404)
    # The same rows, in the same order, as the list on screen: its filters, the Renewals KPI
    # card (bucket) and the column sort.
    filters = _filters(directorate_scope=view == "renewals")
    if view == "register":
        rows = monitoring.register(filters)
    elif view == "renewals":
        rows = monitoring.renewals(filters)
    else:
        rows = monitoring.bottlenecks(filters)
    filter_text = filters.describe()
    bucket = request.args.get("bucket")
    if view == "renewals" and bucket in monitoring.BUCKET_LABELS:
        rows = [row for row in rows if row["bucket"] == bucket]
        filter_text = f"{filter_text}; Due: {monitoring.BUCKET_LABELS[bucket]}"
    sort = {"register": REGISTER_SORT, "renewals": RENEWAL_SORT, "bottlenecks": BOTTLENECK_SORT}
    rows = _sorted(rows, sort[view])
    content, count = monitoring.export(view, filters, rows, filter_text)
    audit.record(
        "scca.monitoring_exported",
        current_user(),
        detail={"view": view, "filters": filter_text, "rows": count},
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
    return jsonify(**_page(_sorted(approvals.inbox(current_user()), INBOX_SORT)))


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
    return jsonify(**_page(_sorted(rows, BOTTLENECK_SORT)))


APPROVAL_EXPORTS = {
    "inbox": (
        "My approval inbox",
        [
            ("Application name", lambda r: r["application_name"]),
            ("SCCA ref. no.", lambda r: r["ref_no"]),
            ("Category", lambda r: r["category"]),
            ("My step", lambda r: r["step_title"]),
            ("Submitted date", lambda r: (r["submitted_at"] or "")[:10] or None),
            ("Submitted by", lambda r: r["submitted_by"]),
            ("Status", lambda r: monitoring.WAIT_LEVEL_LABELS.get(r["level"], r["level"])),
            ("Assess days", lambda r: r["working_days_waiting"]),
            ("Reminders sent", lambda r: r["reminders_sent"]),
        ],
    ),
    "history": (
        "My approval history",
        [
            ("Decided on", lambda r: (r["at"] or "")[:19].replace("T", " ") or None),
            ("Application name", lambda r: r["application_name"]),
            ("SCCA ref. no.", lambda r: r["ref_no"]),
            ("Category", lambda r: r["category"]),
            ("Approval step", lambda r: r["step_title"]),
            ("Decision", lambda r: r["decision"]),
            ("By", lambda r: r["by"]),
            ("Note", lambda r: r["note"]),
            (
                "Status now",
                lambda r: revision.status_text(r["status_now"], r.get("revision_state")),
            ),
        ],
    ),
    "board": (
        "BCM approval board",
        [
            ("Application name", lambda r: r["application_name"]),
            ("SCCA ref. no.", lambda r: r["ref_no"]),
            ("Category", lambda r: r["category"]),
            ("Current approval step", lambda r: r["step_title"]),
            ("Approver", lambda r: r["approver"]),
            ("Status", lambda r: monitoring.WAIT_LEVEL_LABELS.get(r["level"], r["level"])),
            ("Assess since", lambda r: (r["waiting_since"] or "")[:10] or None),
            ("Assess days", lambda r: r["working_days_waiting"]),
            ("Reminders sent", lambda r: r["reminders_sent"]),
            ("Escalated on", lambda r: (r["escalated_at"] or "")[:10] or None),
        ],
    ),
}


@api_bp.get("/scca/approvals/<view>.xlsx")
@require_permission("scca.access")
def scca_approvals_export(view: str):
    if view not in APPROVAL_EXPORTS:
        abort(404)
    if view == "board" and "scca.approval.manage" not in _roles():
        abort(403)
    if view == "inbox":
        rows = _sorted(approvals.inbox(current_user()), INBOX_SORT)
        filter_text = "My inbox"
    elif view == "history":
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
        filter_text = "My history"
    else:
        step = request.args.get("step")
        level = request.args.get("level")
        filters = _filters()
        rows = _sorted(
            approvals.board(
                filters,
                current_user(),
                step if step in known_step_codes() else None,
                request.args.get("approver_id", type=int),
                level if level in approvals.WAIT_LEVELS else None,
            ),
            BOTTLENECK_SORT,
        )
        filter_text = filters.describe()
    title, columns = APPROVAL_EXPORTS[view]
    content, count = monitoring.write_workbook(title, filter_text, columns, rows)
    audit.record(
        "scca.monitoring_exported",
        current_user(),
        detail={"view": f"approvals_{view}", "rows": count},
    )
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"SCCA-approval-{view}-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


def _in_approval(assessment_id: int) -> SccaAssessment:
    return db.get_or_404(SccaAssessment, assessment_id)


@api_bp.post("/scca/assessments/<int:assessment_id>/nudge")
@require_permission("scca.approval.manage")
def scca_nudge(assessment_id: int):
    return _outcome(approval.nudge(_in_approval(assessment_id), current_user()))


@api_bp.post("/scca/approvals/nudge")
@require_permission("scca.approval.manage")
def scca_bulk_nudge():
    """BCM board > Send reminder (n): the same rules as one reminder. Already reminded today
    (or no longer in approval) → skipped; an email that could not be sent → failed."""
    data = BulkNudgeIn.model_validate(request.get_json(silent=True) or {})
    sent, skipped, failed = [], [], []
    for assessment_id in dict.fromkeys(data.assessment_ids):
        assessment = db.session.get(SccaAssessment, assessment_id)
        if assessment is None:
            skipped.append({"id": assessment_id, "reason": "Not found."})
            continue
        item = {"id": assessment.id, "ref_no": assessment.ref_no}
        try:
            outcome = approval.nudge(assessment, current_user())
        except HTTPException as error:
            db.session.rollback()
            skipped.append({**item, "reason": error.description})
            continue
        (sent if outcome.email_sent else failed).append(item)
    return jsonify(sent=sent, skipped=skipped, failed=failed)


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
    # The evidence file plus the reason: refused (413) before the form is parsed when larger.
    request.max_content_length = ATTACHMENT_MAX_BYTES + 1024 * 1024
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
