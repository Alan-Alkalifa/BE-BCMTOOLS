"""SCCA > BCM Control Center (PRD 10 Dec 2026): one helicopter view of the SCCA module for BCM
Admin, read in one request.

Every count is built from the services the other pages use, so the numbers agree with
Monitoring, the BCM board and the window exceptions for the same filters:

- KPIs and the renewal pipeline from `monitoring` (Draft, In approval and Renewal panels).
- The BCM board summary from `approvals.board` (needs `scca.approval.manage`).
- The window exceptions summary from `window_exceptions` (needs `scca.window.exception`).
- The window campaign from the live configuration's windows (`windows`).
- Configuration status from the configuration versions (needs `scca.config.view`).
- Reminder and email health from `scca_job_runs` and the email outbox (whole bank).

The org, category and reason filters apply to everything built from SCCAs and applications;
configuration status and email health always cover the whole bank.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from ...extensions import db
from ...models import (
    EmailOutbox,
    SccaAssessment,
    SccaFormulaVersion,
    SccaSettings,
    SccaWindowException,
    SccaWindowNotice,
    User,
)
from ..admin.mail import MAX_ATTEMPTS
from . import approvals, job_runs, monitoring, scope, window_exceptions, windows
from . import config as scca_config
from .config import known_step_codes
from .formula import active_version
from .roles import role_title
from .workdays import in_window, local, local_today, now_utc, working_days_between

BOARD = "scca.approval.manage"
EXCEPTIONS = "scca.window.exception"
CONFIG = "scca.config.view"
OUTBOX = "admin.audit.view"  # Administration > Audit log > Email outbox

LONGEST_WAITING = 5
EXPIRING_SHOWN = 5
ATTENTION_SHOWN = 50
GRACE_SOON_DAYS = 3
CONFIG_WAIT_DAYS = 3  # working days a configuration draft may wait for its second person
EMAIL_DAYS = 7
LATE_AFTER = timedelta(hours=2)  # the scheduler runs every 30 minutes


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _has_org_filter(filters: monitoring.Filters) -> bool:
    return any(
        (
            filters.categories,
            filters.reason,
            filters.directorate,
            filters.sub_directorate,
            filters.division,
            filters.department,
        )
    )


# --- KPIs and renewals ---------------------------------------------------------------------


def _renewals(renewal_rows: list[dict]) -> dict:
    """Overdue, due in 30 days and due in 31-90 days, each split into with and without an
    open SCCA (a draft or an approval)."""
    counts: dict[str, dict[str, int]] = {
        key: {"total": 0, "with_draft": 0, "no_draft": 0} for key in monitoring.BUCKET_LABELS
    }
    for row in renewal_rows:
        bucket = counts[row["bucket"]]
        bucket["total"] += 1
        bucket["with_draft" if row["renewal"] else "no_draft"] += 1
    return {
        "buckets": [
            {"bucket": key, "label": label, **counts[key]}
            for key, label in monitoring.BUCKET_LABELS.items()
        ]
    }


# --- window campaign -----------------------------------------------------------------------


def _notices(run: windows.Occurrence, today: date) -> list[dict]:
    """The window's emails: open, then each reminder day before the end. A reminder day that
    falls before the window opens is skipped; one still ahead is scheduled."""
    sent: dict[tuple[str, int], list] = defaultdict(lambda: [0, None])
    for kind, days_before, count, first in db.session.execute(
        db.select(
            SccaWindowNotice.kind,
            SccaWindowNotice.days_before,
            db.func.count(SccaWindowNotice.id),
            db.func.min(SccaWindowNotice.sent_at),
        )
        .where(SccaWindowNotice.window_key == run.notice_key)
        .group_by(SccaWindowNotice.kind, SccaWindowNotice.days_before)
    ):
        sent[(kind, days_before)] = [count, first]
    planned = [("open", 0, run.starts_on)] + [
        ("reminder", day, run.ends_on - timedelta(days=day))
        for day in sorted(run.reminder_days, reverse=True)
    ]
    items = []
    for kind, day, on in planned:
        count, first = sent[(kind, day)]
        if count:
            state = "sent"
        elif kind == "reminder" and on < run.starts_on:
            state = "skipped"
        elif on >= today:
            state = "scheduled"
        else:
            state = "none_due"  # the day passed and nobody had anything due
        items.append(
            {
                "kind": kind,
                "days_before": day,
                "planned_on": on.isoformat(),
                "state": state,
                "emails": count,
                "first_sent_at": _iso(first),
            }
        )
    return items


def _campaign(
    run: windows.Occurrence,
    rows: list[monitoring.Sca],
    filters: monitoring.Filters,
    today: date,
) -> dict:
    """Annual review progress of the applications in the run's scope: their final SCCA before
    the window opened is due by the cut-off (default: the window's end). Each is Not started,
    Draft, In approval, or Final (renewed since the window opened)."""
    cutoff = run.due_by or run.ends_on
    counts = {"not_started": 0, "draft": 0, "in_approval": 0, "final": 0}
    for app in monitoring._applications(rows):
        finals = [row for row in app.sccas if row.status == "final"]
        base = next(
            (
                row
                for row in finals
                if row.finalised_at is None or local(row.finalised_at).date() < run.starts_on
            ),
            None,
        )
        if base is None or base.due_date is None or base.due_date > cutoff:
            continue
        if not monitoring._matches(base, filters, status=False, period=False):
            continue
        renewed = any(
            row.finalised_at and local(row.finalised_at).date() >= run.starts_on for row in finals
        )
        opened = app.open
        if renewed:
            counts["final"] += 1
        elif opened is None:
            counts["not_started"] += 1
        else:
            counts["in_approval" if opened.status == "in_approval" else "draft"] += 1
    total = sum(counts.values())
    started = total - counts["not_started"]
    return {
        "cut_off": cutoff.isoformat(),
        "in_scope": total,
        **counts,
        "started_percent": round(started * 100 / total) if total else None,
        "notices": _notices(run, today),
        "open_drafts": len(windows.drafts_started_in(run)),
    }


def _windows(rows: list[monitoring.Sca], filters: monitoring.Filters, today: date) -> dict:
    version = active_version()
    if version is None:
        return {"off": True, "reasons": [], "campaign": None}
    cfg = scca_config.for_version(version)
    live = windows.live_windows()
    annual = scope.annual_reason()
    reasons, campaign = [], None
    for item in cfg.items("assessment_reason"):
        if not windows.windowed(cfg, item.code):
            continue
        now = windows.open_window(item.code, today, live)
        upcoming = windows.next_window(item.code, today, live)
        view = windows.window_view(now)
        if view is not None and now is not None:
            view["days_left"] = (now.ends_on - today).days
        reasons.append(
            {
                "code": item.code,
                "label": item.label,
                "open": view,
                "next": windows.window_view(upcoming),
            }
        )
        run = now if now is not None else upcoming
        if item.code == annual and run is not None:
            campaign = {
                "reason": item.code,
                "label": item.label,
                "window": windows.window_view(run),
                "phase": "open" if now else "next",
                "days_left": (run.ends_on - today).days if now else None,
                **_campaign(run, rows, filters, today),
            }
    return {"off": not reasons, "reasons": reasons, "campaign": campaign}


# --- BCM board -----------------------------------------------------------------------------


def _board(filters: monitoring.Filters, user: User, now: datetime) -> tuple[dict, list[dict]]:
    rows = approvals.board(filters, user)
    steps: dict[str, dict] = {}
    for code in known_step_codes():
        steps[code] = {
            "step": code,
            "step_title": role_title(code),
            "waiting": 0,
            "oldest_working_days": None,
            "escalated": 0,
        }
    for row in rows:
        step = steps.setdefault(
            row["step"],
            {
                "step": row["step"],
                "step_title": row["step_title"],
                "waiting": 0,
                "oldest_working_days": None,
                "escalated": 0,
            },
        )
        step["waiting"] += 1
        step["oldest_working_days"] = max(
            step["oldest_working_days"] or 0, row["working_days_waiting"]
        )
        step["escalated"] += row["level"] == "escalated"
    return (
        {
            "total": len(rows),
            "escalated": sum(1 for row in rows if row["level"] == "escalated"),
            "steps": [step for step in steps.values() if step["waiting"]],
            "longest": rows[:LONGEST_WAITING],
        },
        rows,
    )


# --- window exceptions ---------------------------------------------------------------------


def _exception_rows(
    rows: list[monitoring.Sca], filters: monitoring.Filters
) -> list[SccaWindowException]:
    """Every exception, or with a filter only those of applications in it (a New application
    exception not in the application list yet then drops out)."""
    query = db.select(SccaWindowException)
    if filters.reason:
        query = query.where(SccaWindowException.reason == filters.reason)
    found = list(db.session.scalars(query))
    if not _has_org_filter(filters):
        return found
    in_filter = {
        row.application_id
        for row in rows
        if row.application_id and monitoring._matches(row, filters, status=False, period=False)
    }
    return [row for row in found if row.application_id in in_filter]


def _exceptions(rows: list[monitoring.Sca], filters: monitoring.Filters, today: date) -> dict:
    items = window_exceptions.views(_exception_rows(rows, filters), today)
    month_start = today.replace(day=1)
    granted = sum(
        1
        for item in items
        if item["granted_at"]
        and local(datetime.fromisoformat(item["granted_at"][:-1])).date() >= month_start
    )
    expiring = sorted(
        (item for item in items if item["state"] == "expiring"), key=lambda i: i["ends_on"]
    )
    return {
        "active": sum(1 for item in items if item["state"] in {"active", "expiring"}),
        "expiring": len(expiring),
        "unused": sum(1 for item in items if item["state"] == "unused"),
        "granted_this_month": granted,
        "expiring_items": expiring[:EXPIRING_SHOWN],
    }


# --- configuration -------------------------------------------------------------------------


def _person(user: User | None) -> str | None:
    return user.name if user is not None else None


def _config(now: datetime) -> dict:
    active = active_version()
    waiting = db.session.scalars(
        db.select(SccaFormulaVersion).where(
            SccaFormulaVersion.status == "draft", SccaFormulaVersion.requested_at.is_not(None)
        )
    ).all()
    drafts = db.select(db.func.count(SccaAssessment.id)).where(SccaAssessment.status == "draft")
    if active is not None:
        drafts = drafts.where(SccaAssessment.formula_version_id != active.id)
    return {
        "active": {
            "code": active.code,
            "name": active.name,
            "published_at": _iso(active.published_at),
            "published_by": _person(active.published_by),
            "requested_by": _person(active.requested_by),
        }
        if active is not None
        else None,
        "waiting": [
            {
                "id": version.id,
                "code": version.code,
                "name": version.name,
                "requested_by": _person(version.requested_by),
                "requested_at": _iso(version.requested_at),
                "working_days_waiting": working_days_between(version.requested_at, now),
            }
            for version in waiting
        ],
        "drafts_on_older_versions": int(db.session.scalar(drafts) or 0) if active else 0,
    }


# --- reminder and email health -------------------------------------------------------------


def _health(now: datetime) -> dict:
    """The reminder job's last run and the SCCA emails of the last 7 days (emails linked to
    an SCCA record: approval, reminder, escalation, renewal and exception emails)."""
    settings = db.session.scalars(db.select(SccaSettings)).first()
    start_hour = settings.window_start_hour if settings else 8
    end_hour = settings.window_end_hour if settings else 17
    last = job_runs.last()
    completed = job_runs.last_completed()
    if last is None:
        state = "never"
    elif last.error:
        state = "failing"
    elif now - last.started_at > LATE_AFTER and in_window(now, start_hour, end_hour):
        state = "late"
    else:
        state = "running"
    since = now - timedelta(days=EMAIL_DAYS)
    counts = {"sent": 0, "retrying": 0, "failed": 0}
    for status, attempts, count in db.session.execute(
        db.select(EmailOutbox.status, EmailOutbox.attempts, db.func.count(EmailOutbox.id))
        .where(EmailOutbox.created_at >= since, EmailOutbox.related_type.like("scca%"))
        .group_by(EmailOutbox.status, EmailOutbox.attempts)
    ):
        if status == "sent":
            counts["sent"] += count
        elif status == "failed" and (attempts or 0) >= MAX_ATTEMPTS:
            counts["failed"] += count
        else:
            counts["retrying"] += count
    return {
        "state": state,
        "last_run": {
            "started_at": _iso(last.started_at),
            "finished_at": _iso(last.finished_at),
            "skipped": last.skipped,
            "error": last.error,
            "result": last.result,
        }
        if last is not None
        else None,
        "last_completed_at": _iso(completed.started_at) if completed is not None else None,
        "sending_hours": {"start": start_hour, "end": end_hour},
        "emails": {"days": EMAIL_DAYS, **counts},
    }


# --- needs attention -----------------------------------------------------------------------


def _attention(
    board_rows: list[dict] | None,
    exceptions: dict | None,
    renewal_rows: list[dict],
    rows: list[monitoring.Sca],
    filters: monitoring.Filters,
    config: dict | None,
    health: dict,
    today: date,
) -> list[dict]:
    """What needs BCM Admin, most urgent first: escalated sign-offs (oldest first), exceptions
    ending within 7 days with no SCCA started, drafts whose last edit day is within 3 days,
    overdue renewals with no open SCCA and no active exception, a configuration draft waiting
    for its second person for more than 3 working days, and email or scheduler problems."""
    items: list[dict] = []
    for row in board_rows or []:
        if row["level"] != "escalated":
            continue
        items.append(
            {
                "kind": "escalated",
                "rank": 1,
                "title": f"{row['ref_no'] or 'SCCA'}  ·  {row['application_name']}",
                "detail": f"{row['step_title']}  ·  {row['approver'] or 'no approver'}",
                "age_days": row["working_days_waiting"],
                "age_unit": "working_days",
                "assessment_id": row["id"],
                "can_act": row.get("can_act", True),
            }
        )
    for item in (exceptions or {}).get("expiring_items", []):
        if item["sccas"]:
            continue
        items.append(
            {
                "kind": "exception_ending",
                "rank": 2,
                "title": f"{item['application_code'] or item['application_name']}  ·  exception",
                "detail": f"Ends {item['ends_on']}, no SCCA started",
                "age_days": item["days_left"],
                "age_unit": "days_left",
                "exception_id": item["id"],
                "ends_on": item["ends_on"],
            }
        )
    in_filter = {row.id for row in rows if monitoring._matches(row, filters, status=False)}
    closing = db.session.execute(
        db.select(
            SccaAssessment.id,
            SccaAssessment.ref_no,
            SccaAssessment.application_name,
            SccaAssessment.edit_until,
        )
        .where(
            SccaAssessment.status == "draft",
            SccaAssessment.edit_until.is_not(None),
            SccaAssessment.edit_until >= today,
            SccaAssessment.edit_until <= today + timedelta(days=GRACE_SOON_DAYS),
        )
        .order_by(SccaAssessment.edit_until)
    ).all()
    for sid, ref_no, name, until in closing:
        if sid not in in_filter:
            continue
        items.append(
            {
                "kind": "draft_closing",
                "rank": 3,
                "title": f"{ref_no or 'Draft'}  ·  {name}",
                "detail": f"Last day to edit and submit: {until.isoformat()}",
                "age_days": (until - today).days,
                "age_unit": "days_left",
                "assessment_id": sid,
            }
        )
    opened = set(
        db.session.scalars(
            db.select(SccaWindowException.application_id).where(
                SccaWindowException.revoked_at.is_(None),
                SccaWindowException.ends_on >= today,
                SccaWindowException.application_id.is_not(None),
            )
        )
    )
    for row in renewal_rows:
        if row["bucket"] != "overdue" or row["renewal"] or row["application_id"] in opened:
            continue
        items.append(
            {
                "kind": "overdue_renewal",
                "rank": 4,
                "title": f"{row['application_code'] or ''}  ·  {row['application_name']}".strip(
                    " ·"
                ),
                "detail": "Overdue renewal, no draft, no exception",
                "age_days": -row["days_left"],
                "age_unit": "days_overdue",
                "application_id": row["application_id"],
                "application_key": row["key"],
            }
        )
    for version in (config or {}).get("waiting", []):
        if version["working_days_waiting"] <= CONFIG_WAIT_DAYS:
            continue
        items.append(
            {
                "kind": "config_waiting",
                "rank": 5,
                "title": f"Configuration {version['code']}",
                "detail": f"Waiting for four-eyes approval, requested by "
                f"{version['requested_by'] or 'someone'}",
                "age_days": version["working_days_waiting"],
                "age_unit": "working_days",
                "version_id": version["id"],
            }
        )
    if health["state"] in {"late", "failing", "never"}:
        items.append(
            {
                "kind": "scheduler",
                "rank": 6,
                "title": "Reminder scheduler",
                "detail": {
                    "late": "No run in the last 2 hours of working time",
                    "failing": "The last run stopped with an error",
                    "never": "No run recorded yet",
                }[health["state"]],
                "age_days": None,
                "age_unit": None,
            }
        )
    if health["emails"]["failed"]:
        items.append(
            {
                "kind": "emails_failed",
                "rank": 6,
                "title": "SCCA emails",
                "detail": f"{health['emails']['failed']} failed in the last {EMAIL_DAYS} days",
                "age_days": None,
                "age_unit": None,
            }
        )
    # Most urgent first; inside a kind the oldest (or the soonest to end) first.
    ending = {"days_left"}
    items.sort(
        key=lambda i: (
            i["rank"],
            (i["age_days"] or 0) if i["age_unit"] in ending else -(i["age_days"] or 0),
        )
    )
    return items


# --- the view ------------------------------------------------------------------------------


def overview(
    filters: monitoring.Filters,
    user: User,
    permissions: set[str] | frozenset[str],
    now: datetime | None = None,
) -> dict:
    """Everything the Overview tab shows. Parts the user may not see are left out (None)."""
    now = now or now_utc()
    today = local_today(now)
    rows = monitoring._load(filters)
    cards = monitoring.overview(filters, now)["cards"]
    renewal_rows = monitoring.renewals(filters, rows, today)
    renewals = _renewals(renewal_rows)
    board, board_rows = _board(filters, user, now) if BOARD in permissions else (None, None)
    exceptions = _exceptions(rows, filters, today) if EXCEPTIONS in permissions else None
    config = _config(now) if CONFIG in permissions else None
    health = _health(now)
    attention = _attention(
        board_rows, exceptions, renewal_rows, rows, filters, config, health, today
    )
    overdue = next(b for b in renewals["buckets"] if b["bucket"] == "overdue")
    return {
        "generated_at": _iso(now),
        "today": today.isoformat(),
        "kpis": {
            "drafts": cards["drafts"],
            "waiting_submission": cards["waiting_submission"],
            "need_revision": cards["need_revision"],
            "in_revision": cards["in_revision"],
            "in_approval": cards["in_approval"],
            "escalated": cards["escalated"],
            "overdue": cards["overdue"],
            "overdue_no_draft": overdue["no_draft"],
            "due_30": cards["due_30"],
            "due_90": cards["due_90"],
            "active": cards["active"],
            "active_exceptions": exceptions["active"] if exceptions else None,
            "expiring_exceptions": exceptions["expiring"] if exceptions else None,
        },
        "windows": _windows(rows, filters, today),
        "board": board,
        "exceptions": exceptions,
        "renewals": renewals,
        "config": config,
        "health": {**health, "outbox_link": OUTBOX in permissions},
        "attention": {"total": len(attention), "items": attention[:ATTENTION_SHOWN]},
    }
