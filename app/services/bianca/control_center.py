"""BIA > BCM Control Center (MoM 14 Dec), as SCCA's and RA's (services/scca/control_center.py):
one helicopter view of the BIA module for BCM Admin, read in one request.

Every count is built from the services the other BIA pages use, so the numbers agree with
Monitoring, the BCM board and the window exceptions for the same filters:

- KPIs and the renewal pipeline from `monitoring` (its overview cards and group rows).
- The BCM board summary from `approval.board` (needs `bianca.approval.manage`).
- The window exceptions summary from the exceptions themselves (needs `bianca.window.exception`).
- The window campaign from the live configuration's windows (`windows`) and its window emails.
- Configuration status from the BIA configuration versions (needs `bianca.config.view`).
- Reminder and email health from `bianca_job_runs` and the email outbox (whole bank).

The org (Directorate, Sub Directorate, Group), category and reason filters apply to everything
built from Groups and BIAs; configuration status and health always cover the whole bank.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaConfigVersion,
    BiancaWindowException,
    BiancaWindowNotice,
    EmailOutbox,
    User,
)
from ...models.bianca import BIA_WINDOW_REASONS
from ..admin.mail import MAX_ATTEMPTS
from ..assessment_windows import fmt
from ..scca.workdays import in_window, local, local_today, now_utc, working_days_between
from . import approval, job_runs, monitoring, renewal, windows
from . import config as bianca_config
from . import settings as bianca_settings

BOARD = "bianca.approval.manage"
EXCEPTIONS = "bianca.window.exception"
CONFIG = "bianca.config.view"
OUTBOX = "admin.audit.view"  # Administration > Audit log > Email outbox

LONGEST_WAITING = 5
EXPIRING_SHOWN = 5
EXPIRING_DAYS = 7
ATTENTION_SHOWN = 50
GRACE_SOON_DAYS = 3
CONFIG_WAIT_DAYS = 3  # working days a configuration draft may wait for its second person
EMAIL_DAYS = 7
LATE_AFTER = timedelta(hours=2)  # the scheduler runs every 30 minutes
RENEWAL_BUCKETS = {
    "overdue": "Overdue",
    "due_30": "Due in 30 days",
    "due_60": "Due in 31-60 days",
    "due_90": "Due in 61-90 days",
}
REASON_LABELS = dict(BIA_WINDOW_REASONS)

Org = tuple[str, str, str]


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _key(directorate: str | None, sub_directorate: str | None, org_group: str | None) -> Org:
    return (
        (directorate or "").strip().casefold(),
        (sub_directorate or "").strip().casefold(),
        (org_group or "").strip().casefold(),
    )


def _row_key(row: dict) -> Org:
    group = row["group"]
    return _key(group["directorate"], group["sub_directorate"], group["name"])


def _has_filter(filters: monitoring.Filters) -> bool:
    return bool(
        filters.directorate
        or filters.sub_directorate
        or filters.org_group
        or filters.category
        or filters.reason
    )


def _person(user_id: int | None) -> str | None:
    user = db.session.get(User, user_id) if user_id else None
    return (user.display_name or user.email) if user is not None else None


# --- KPIs and renewals ---------------------------------------------------------------------


def _renewals(rows: list[dict]) -> dict:
    """Overdue and due in 30, 60 and 90 days (as Monitoring > Renewals), each split into with
    and without an open BIA (a draft or one in approval)."""
    counts = {key: {"total": 0, "with_draft": 0, "no_draft": 0} for key in RENEWAL_BUCKETS}
    for row in rows:
        bucket = row.get("bucket")
        if not row["approved"] or bucket not in counts:
            continue
        counts[bucket]["total"] += 1
        counts[bucket]["with_draft" if row["open"] else "no_draft"] += 1
    return {
        "buckets": [
            {"bucket": key, "label": label, **counts[key]} for key, label in RENEWAL_BUCKETS.items()
        ]
    }


# --- window campaign -----------------------------------------------------------------------


def _notices(run: windows.Occurrence, today: date) -> list[dict]:
    """The window's emails: open, then each reminder day before the end. A reminder day that
    falls before the window opens is skipped; one still ahead is scheduled."""
    sent: dict[tuple[str, int], list] = defaultdict(lambda: [0, None])
    for kind, days_before, count, first in db.session.execute(
        db.select(
            BiancaWindowNotice.kind,
            BiancaWindowNotice.days_before,
            db.func.count(BiancaWindowNotice.id),
            db.func.min(BiancaWindowNotice.sent_at),
        )
        .where(BiancaWindowNotice.window_key == run.notice_key)
        .group_by(BiancaWindowNotice.kind, BiancaWindowNotice.days_before)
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


def _finals_by_group() -> dict[Org, list[BiancaAssessment]]:
    found: dict[Org, list[BiancaAssessment]] = defaultdict(list)
    for bia in db.session.scalars(
        db.select(BiancaAssessment).where(BiancaAssessment.status == "final")
    ):
        found[_key(bia.directorate, bia.sub_directorate, bia.org_group)].append(bia)
    return found


def _campaign(run: windows.Occurrence, rows: list[dict], today: date) -> dict:
    """Annual review progress of the Groups in the run's scope: their final BIA before the
    window opened is due by the cut-off (default: the window's end). Each is Not started,
    Draft, In approval, or Final (renewed since the window opened)."""
    cutoff = run.due_by or run.ends_on
    counts = {"not_started": 0, "draft": 0, "in_approval": 0, "final": 0}
    finals = _finals_by_group()
    for row in rows:
        mine = finals.get(_row_key(row), [])
        before = [bia for bia in mine if (renewal.final_date(bia) or today) < run.starts_on]
        base = max(before, key=lambda bia: renewal.final_date(bia) or date.min, default=None)
        due = renewal.due_date(base) if base is not None else None
        if due is None or due > cutoff:
            continue
        renewed = any((renewal.final_date(bia) or date.min) >= run.starts_on for bia in mine)
        opened = row["open"]
        if renewed:
            counts["final"] += 1
        elif opened is None:
            counts["not_started"] += 1
        else:
            counts["in_approval" if opened.get("raw_status") == "in_approval" else "draft"] += 1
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


def _windows(rows: list[dict], today: date) -> dict:
    cfg = windows._live_cfg()
    if cfg is None:
        return {"off": True, "reasons": [], "campaign": None}
    live = windows.live_windows()
    reasons, campaign = [], None
    for code, label in BIA_WINDOW_REASONS:
        if not windows.windowed(cfg, code):
            continue
        now = windows.open_window(code, today, live)
        upcoming = windows.next_window(code, today, live)
        view = windows.window_view(now)
        if view is not None and now is not None:
            view["days_left"] = (now.ends_on - today).days
        reasons.append(
            {"code": code, "label": label, "open": view, "next": windows.window_view(upcoming)}
        )
        run = now if now is not None else upcoming
        if code == "annual_review" and run is not None:
            campaign = {
                "reason": code,
                "label": label,
                "window": windows.window_view(run),
                "phase": "open" if now else "next",
                "days_left": (run.ends_on - today).days if now else None,
                **_campaign(run, rows, today),
            }
    return {"off": not reasons, "reasons": reasons, "campaign": campaign}


# --- BCM board -----------------------------------------------------------------------------


def _board(
    filters: monitoring.Filters, keys: set[Org] | None, user: User
) -> tuple[dict, list[dict]]:
    rows = [
        row
        for row in approval.board(user, category=filters.category)
        if keys is None
        or _key(row["directorate"], row["sub_directorate"], row["org_group"]) in keys
    ]
    steps: dict[str, dict] = {}
    for option in approval.board_step_options():
        steps[option["code"]] = {
            "step": option["code"],
            "step_title": option["title"],
            "waiting": 0,
            "oldest_working_days": None,
            "escalated": 0,
        }
    for row in rows:
        step = steps.setdefault(
            row["step"] or "",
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


def _exception_state(row: BiancaWindowException, used: bool, today: date) -> str:
    """Revoked; active (expiring when it ends within 7 days); or, once ended, used (a BIA was
    started under it) or unused."""
    if row.revoked_at is not None:
        return "revoked"
    if row.ends_on >= today:
        return "expiring" if row.ends_on <= today + timedelta(days=EXPIRING_DAYS) else "active"
    return "used" if used else "unused"


def _exceptions(
    filters: monitoring.Filters, keys: set[Org] | None, today: date
) -> tuple[dict, list[dict]]:
    query = db.select(BiancaWindowException)
    if filters.reason:
        query = query.where(BiancaWindowException.reason == filters.reason)
    rows = [
        row
        for row in db.session.scalars(query)
        if keys is None or _key(row.directorate, row.sub_directorate, row.org_group) in keys
    ]
    started: dict[int, list[dict]] = defaultdict(list)
    if rows:
        for bia_id, ref_no, exception_id in db.session.execute(
            db.select(
                BiancaAssessment.id, BiancaAssessment.ref_no, BiancaAssessment.exception_id
            ).where(BiancaAssessment.exception_id.in_([row.id for row in rows]))
        ):
            started[exception_id].append({"id": bia_id, "ref_no": ref_no})
    items = []
    for row in rows:
        view = windows.exception_view(row) or {}
        view["reason_label"] = REASON_LABELS.get(row.reason, row.reason)
        view["state"] = _exception_state(row, bool(started[row.id]), today)
        view["days_left"] = (row.ends_on - today).days
        view["bias"] = started[row.id]
        items.append(view)
    month_start = today.replace(day=1)
    expiring = sorted(
        (item for item in items if item["state"] == "expiring"), key=lambda item: item["ends_on"]
    )
    return (
        {
            "active": sum(1 for item in items if item["state"] in {"active", "expiring"}),
            "expiring": len(expiring),
            "unused": sum(1 for item in items if item["state"] == "unused"),
            "granted_this_month": sum(
                1
                for row in rows
                if row.granted_at is not None and local(row.granted_at).date() >= month_start
            ),
            "expiring_items": expiring[:EXPIRING_SHOWN],
        },
        items,
    )


# --- configuration -------------------------------------------------------------------------


def _config(now: datetime) -> dict:
    active = bianca_config.active_version()
    waiting = db.session.scalars(
        db.select(BiancaConfigVersion).where(
            BiancaConfigVersion.status == "draft", BiancaConfigVersion.requested_at.is_not(None)
        )
    ).all()
    drafts = db.select(db.func.count(BiancaAssessment.id)).where(BiancaAssessment.status == "draft")
    if active is not None:
        drafts = drafts.where(BiancaAssessment.config_version_id != active.id)
    return {
        "active": {
            "code": active.code,
            "name": active.name,
            "published_at": _iso(active.published_at),
            "published_by": _person(active.published_by_id),
            "requested_by": _person(active.requested_by_id),
        }
        if active is not None
        else None,
        "waiting": [
            {
                "id": version.id,
                "code": version.code,
                "name": version.name,
                "requested_by": _person(version.requested_by_id),
                "requested_at": _iso(version.requested_at),
                "working_days_waiting": working_days_between(version.requested_at, now),
            }
            for version in waiting
        ],
        "drafts_on_older_versions": int(db.session.scalar(drafts) or 0) if active else 0,
    }


# --- reminder and email health -------------------------------------------------------------


def _health(now: datetime) -> dict:
    """The reminder job's last run and the BIA emails of the last 7 days (emails linked to a
    BIA record: approval, reminder, escalation, renewal and window emails)."""
    settings = bianca_settings.get()
    start_hour = int(settings.get("window_start_hour", 8))
    end_hour = int(settings.get("window_end_hour", 17))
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
        .where(EmailOutbox.created_at >= since, EmailOutbox.related_type.like("bianca%"))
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
        "reminders_enabled": bool(settings.get("reminders_enabled", True)),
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
    exception_items: list[dict] | None,
    rows: list[dict],
    keys: set[Org] | None,
    config: dict | None,
    health: dict,
    today: date,
) -> list[dict]:
    """What needs BCM Admin, most urgent first: escalated sign-offs (oldest first), exceptions
    ending within 7 days with no BIA started, drafts whose last edit day is within 3 days,
    overdue renewals with no open BIA and no active exception, a configuration draft waiting
    for its second person for more than 3 working days, and email or scheduler problems."""
    items: list[dict] = []
    for row in board_rows or []:
        if row["level"] != "escalated":
            continue
        items.append(
            {
                "kind": "escalated",
                "rank": 1,
                "title": f"{row['ref_no'] or 'BIA'}  ·  {row['org_group'] or '—'}",
                "detail": f"{row['step_title'] or row['step']}  ·  "
                f"{row['approver'] or 'no approver'}",
                "age_days": row["working_days_waiting"],
                "age_unit": "working_days",
                "assessment_id": row["id"],
                "can_act": row.get("can_act", True),
            }
        )
    for item in exception_items or []:
        if item["state"] != "expiring" or item["bias"]:
            continue
        items.append(
            {
                "kind": "exception_ending",
                "rank": 2,
                "title": f"{item['org_group']}  ·  {item['reason_label']} exception",
                "detail": f"Ends {fmt(date.fromisoformat(item['ends_on']))}, no BIA started",
                "age_days": item["days_left"],
                "age_unit": "days_left",
                "exception_id": item["id"],
                "ends_on": item["ends_on"],
            }
        )
    closing = db.session.scalars(
        db.select(BiancaAssessment)
        .where(
            BiancaAssessment.status == "draft",
            BiancaAssessment.submitted_at.is_(None),
            BiancaAssessment.edit_until.is_not(None),
            BiancaAssessment.edit_until >= today,
            BiancaAssessment.edit_until <= today + timedelta(days=GRACE_SOON_DAYS),
        )
        .order_by(BiancaAssessment.edit_until)
    ).all()
    for bia in closing:
        if (
            keys is not None
            and _key(bia.directorate, bia.sub_directorate, bia.org_group) not in keys
        ):
            continue
        until = bia.edit_until
        assert until is not None
        items.append(
            {
                "kind": "draft_closing",
                "rank": 3,
                "title": f"{bia.ref_no or 'Draft'}  ·  {bia.org_group or '—'}",
                "detail": f"Last day to edit and submit: {fmt(until)}",
                "age_days": (until - today).days,
                "age_unit": "days_left",
                "assessment_id": bia.id,
            }
        )
    opened = {
        _key(row.directorate, row.sub_directorate, row.org_group)
        for row in db.session.scalars(
            db.select(BiancaWindowException).where(
                BiancaWindowException.revoked_at.is_(None), BiancaWindowException.ends_on >= today
            )
        )
    }
    for row in rows:
        if row.get("bucket") != "overdue" or not row["approved"] or row["open"]:
            continue
        if _row_key(row) in opened:
            continue
        group = row["group"]
        items.append(
            {
                "kind": "overdue_renewal",
                "rank": 4,
                "title": f"{group['name']}  ·  {group['sub_directorate'] or group['directorate']}",
                "detail": "Overdue renewal, no draft, no exception",
                "age_days": -(row.get("days_left") or 0),
                "age_unit": "days_overdue",
                "assessment_id": row["approved"]["id"],
                "org_group": group["name"],
                "directorate": group["directorate"],
                "sub_directorate": group["sub_directorate"],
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
                "detail": "Waiting for four-eyes approval, requested by "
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
                "title": "BIA emails",
                "detail": f"{health['emails']['failed']} failed in the last {EMAIL_DAYS} days",
                "age_days": None,
                "age_unit": None,
            }
        )
    # Most urgent first; inside a kind the oldest (or the soonest to end) first.
    items.sort(
        key=lambda i: (
            i["rank"],
            (i["age_days"] or 0) if i["age_unit"] == "days_left" else -(i["age_days"] or 0),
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
    rows = [
        row for row in monitoring._load_group_rows(filters) if monitoring._matches(row, filters)
    ]
    keys = {_row_key(row) for row in rows} if _has_filter(filters) else None
    cards = monitoring.overview(filters)["cards"]
    renewals = _renewals(rows)
    board, board_rows = _board(filters, keys, user) if BOARD in permissions else (None, None)
    exceptions, exception_items = (
        _exceptions(filters, keys, today) if EXCEPTIONS in permissions else (None, None)
    )
    config = _config(now) if CONFIG in permissions else None
    health = _health(now)
    attention = _attention(board_rows, exception_items, rows, keys, config, health, today)
    overdue = next(b for b in renewals["buckets"] if b["bucket"] == "overdue")
    return {
        "generated_at": _iso(now),
        "today": today.isoformat(),
        "kpis": {
            "groups": cards["groups"],
            "not_started": cards["waiting_submission"] - cards["drafts"],
            "drafts": cards["drafts"],
            "need_revision": cards["need_revision"],
            "in_revision": cards["in_revision"],
            "in_approval": cards["in_signoff"],
            "escalated": cards["stuck_approvals"],
            "final": cards["full_approved"],
            "overdue": cards["overdue_renewals"],
            "overdue_no_draft": overdue["no_draft"],
            "due_30": cards["due_30"],
            "due_90": cards["due_in_90_days"],
            "active_exceptions": exceptions["active"] if exceptions else None,
            "expiring_exceptions": exceptions["expiring"] if exceptions else None,
        },
        "windows": _windows(rows, today),
        "board": board,
        "exceptions": exceptions,
        "renewals": renewals,
        "config": config,
        "health": {**health, "outbox_link": OUTBOX in permissions},
        "attention": {"total": len(attention), "items": attention[:ATTENTION_SHOWN]},
    }
