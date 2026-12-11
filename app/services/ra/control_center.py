"""RA HO and RA Branch > BCM Control Center, as SCCA's (services/scca/control_center.py): one
helicopter view of one RA module for BCM Admin, read in one request.

Every count is built from the services the other RA pages use, so the numbers agree with
Monitoring, the BCM board and the window exceptions for the same filters:

- KPIs and the renewal pipeline from `monitoring` (its overview cards and Renewals rows).
- The BCM board summary from `monitoring.bottlenecks`, as the board tab (needs `ra.manage` /
  `ra_branch.manage`).
- The window exceptions summary from `window_exceptions` (needs `ra.window.exception` /
  `ra_branch.window.exception`).
- The window campaign from the module's live windows (`windows`) and its window emails.
- Configuration status from the module's configuration versions (needs `ra.config.view`).
- Reminder and email health from `ra_job_runs` (one job for both modules) and the email outbox.

The org, highest residual and reason filters apply to everything built from buildings
(branches) and RAs; configuration status and health always cover the whole module.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from ...extensions import db
from ...models import (
    EmailOutbox,
    RaAssessment,
    RaFormulaVersion,
    RaLocation,
    RaSettings,
    RaWindowException,
    RaWindowNotice,
    User,
)
from ...models.ra import REASONS, RENEWAL_REASON
from ..admin.mail import MAX_ATTEMPTS
from ..scca.workdays import in_window, local, local_today, now_utc, working_days_between
from . import access, approvals, job_runs, monitoring, window_exceptions, windows
from .formula import active_version
from .texts import default_steps, role_short, role_title, steps

EXCEPTIONS = {"head_office": "ra.window.exception", "branch": "ra_branch.window.exception"}
CONFIG = "ra.config.view"
OUTBOX = "admin.audit.view"  # Administration > Audit log > Email outbox

LONGEST_WAITING = 5
EXPIRING_SHOWN = 5
ATTENTION_SHOWN = 50
GRACE_SOON_DAYS = 3
CONFIG_WAIT_DAYS = 3  # working days a configuration draft may wait for its second person
EMAIL_DAYS = 7
LATE_AFTER = timedelta(hours=2)  # the scheduler runs every 30 minutes
# The RA emails of a module: those linked to one of its RAs or buildings (branches).
EMAIL_RECORDS = ("ra_assessments", "ra_locations")
RENEWAL_BUCKETS = ("overdue", "due_30", "due_90")


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _person(user: User | None) -> str | None:
    return (user.display_name or user.email) if user is not None else None


def _has_filter(filters: monitoring.Filters) -> bool:
    return bool(filters.reason or filters.level or filters.org() or filters.region)


# --- KPIs and renewals ---------------------------------------------------------------------


def _renewals(rows: list[monitoring.LocationRow]) -> dict:
    """Overdue, due in 30 days and due in 31-90 days, each split into with and without an
    open RA (a draft or one in approval), as Monitoring > Renewals lists them."""
    counts: dict[str, dict[str, int]] = {
        key: {"total": 0, "with_draft": 0, "no_draft": 0} for key in RENEWAL_BUCKETS
    }
    for row in rows:
        if row.bucket not in counts:
            continue
        bucket = counts[row.bucket]
        bucket["total"] += 1
        bucket["with_draft" if row.open is not None else "no_draft"] += 1
    return {
        "buckets": [
            {"bucket": key, "label": monitoring.BUCKET_LABELS[key], **counts[key]}
            for key in RENEWAL_BUCKETS
        ]
    }


# --- window campaign -----------------------------------------------------------------------


def _notices(kind: str, run: windows.Occurrence, today: date) -> list[dict]:
    """The window's emails: open, then each reminder day before the end. A reminder day that
    falls before the window opens is skipped; one still ahead is scheduled."""
    sent: dict[tuple[str, int], list] = defaultdict(lambda: [0, None])
    for notice, days_before, count, first in db.session.execute(
        db.select(
            RaWindowNotice.notice,
            RaWindowNotice.days_before,
            db.func.count(RaWindowNotice.id),
            db.func.min(RaWindowNotice.sent_at),
        )
        .where(RaWindowNotice.kind == kind, RaWindowNotice.window_key == run.notice_key)
        .group_by(RaWindowNotice.notice, RaWindowNotice.days_before)
    ):
        sent[(notice, days_before)] = [count, first]
    planned = [("open", 0, run.starts_on)] + [
        ("reminder", day, run.ends_on - timedelta(days=day))
        for day in sorted(run.reminder_days, reverse=True)
    ]
    items = []
    for notice, day, on in planned:
        count, first = sent[(notice, day)]
        if count:
            state = "sent"
        elif notice == "reminder" and on < run.starts_on:
            state = "skipped"
        elif on >= today:
            state = "scheduled"
        else:
            state = "none_due"  # the day passed and nobody had anything due
        items.append(
            {
                "kind": notice,
                "days_before": day,
                "planned_on": on.isoformat(),
                "state": state,
                "emails": count,
                "first_sent_at": _iso(first),
            }
        )
    return items


def _approved_on(assessment: RaAssessment) -> date | None:
    return local(assessment.approved_at).date() if assessment.approved_at else None


def _campaign(
    kind: str, run: windows.Occurrence, rows: list[monitoring.LocationRow], today: date
) -> dict:
    """Annual review progress of the buildings (branches) in the run's scope: their final RA
    before the window opened is due by the cut-off (default: the window's end). Each is Not
    started, Draft, In approval, or Final (approved since the window opened)."""
    cutoff = run.due_by or run.ends_on
    counts = {"not_started": 0, "draft": 0, "in_approval": 0, "final": 0}
    for row in rows:
        finals = [ra for ra in row.location.assessments if ra.status == "approved"]
        before = [ra for ra in finals if (_approved_on(ra) or date.min) < run.starts_on]
        base = max(before, key=lambda ra: (_approved_on(ra) or date.min, ra.id), default=None)
        due = monitoring.renewal_date(base) if base is not None else None
        if due is None or due > cutoff:
            continue
        renewed = any((_approved_on(ra) or date.min) >= run.starts_on for ra in finals)
        if renewed:
            counts["final"] += 1
        elif row.open is None:
            counts["not_started"] += 1
        else:
            counts["in_approval" if row.open.status == "in_signoff" else "draft"] += 1
    total = sum(counts.values())
    started = total - counts["not_started"]
    return {
        "cut_off": cutoff.isoformat(),
        "in_scope": total,
        **counts,
        "started_percent": round(started * 100 / total) if total else None,
        "notices": _notices(kind, run, today),
        "open_drafts": len(windows.drafts_started_in(kind, run)),
    }


def _windows(kind: str, rows: list[monitoring.LocationRow], today: date) -> dict:
    version = active_version(kind)
    if version is None:
        return {"off": True, "reasons": [], "campaign": None}
    live = windows.live_windows(kind)
    reasons, campaign = [], None
    for code, label in REASONS.items():
        if not windows.windowed(version, code):
            continue
        now = windows.open_window(kind, code, today, live)
        upcoming = windows.next_window(kind, code, today, live)
        view = windows.window_view(now)
        if view is not None and now is not None:
            view["days_left"] = (now.ends_on - today).days
        reasons.append(
            {"code": code, "label": label, "open": view, "next": windows.window_view(upcoming)}
        )
        run = now if now is not None else upcoming
        if code == RENEWAL_REASON and run is not None:
            campaign = {
                "reason": code,
                "label": label,
                "window": windows.window_view(run),
                "phase": "open" if now else "next",
                "days_left": (run.ends_on - today).days if now else None,
                **_campaign(kind, run, rows, today),
            }
    return {"off": not reasons, "reasons": reasons, "campaign": campaign}


# --- BCM board -----------------------------------------------------------------------------


def _board(
    filters: monitoring.Filters, now: datetime, serialise: Callable[[Any], dict]
) -> tuple[dict, list[monitoring.SignoffRow]]:
    """The board tab's rows for the Overview's filters (its org filters, reason and highest
    residual), longest waiting first: waiting per step, the oldest wait and the escalated."""
    rows = monitoring.bottlenecks(
        filters.kind, now=now, filters=filters, reason=filters.reason, level=filters.level
    )
    version = active_version(filters.kind)
    by_step: dict[str, dict] = {}

    def blank(code: str, version) -> dict:
        return {
            "step": code,
            "step_title": role_title(version, code) or code,
            "step_short": role_short(version, code) or code,
            "waiting": 0,
            "oldest_working_days": None,
            "escalated": 0,
        }

    # In the active version's signing order; a step only an older version has comes after.
    order = steps(version) if version is not None else default_steps(filters.kind)
    for item in order:
        by_step[item.code] = blank(item.code, version)
    for row in rows:
        step = by_step.setdefault(row.role, blank(row.role, row.assessment.formula_version))
        step["waiting"] += 1
        step["oldest_working_days"] = max(
            step["oldest_working_days"] or 0, row.working_days_waiting
        )
        step["escalated"] += row.level == "escalated"
    return (
        {
            "total": len(rows),
            "escalated": sum(1 for row in rows if row.level == "escalated"),
            "steps": [step for step in by_step.values() if step["waiting"]],
            "longest": [serialise(row) for row in rows[:LONGEST_WAITING]],
        },
        rows,
    )


# --- window exceptions ---------------------------------------------------------------------


def _exception_rows(
    kind: str, rows: list[monitoring.LocationRow], filters: monitoring.Filters
) -> list[RaWindowException]:
    """Every exception of the module, or with a filter only those of buildings in it (a New
    building exception for one not registered yet then drops out)."""
    query = db.select(RaWindowException).where(RaWindowException.kind == kind)
    if filters.reason:
        query = query.where(RaWindowException.reason == filters.reason)
    found = list(db.session.scalars(query))
    if not (filters.org() or filters.region or filters.level):
        return found
    in_filter = {row.location.id for row in rows}
    return [row for row in found if row.location_id in in_filter]


def _exceptions(
    kind: str, rows: list[monitoring.LocationRow], filters: monitoring.Filters, today: date
) -> dict:
    items = window_exceptions.views(_exception_rows(kind, rows, filters), today)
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


def _config(kind: str, now: datetime) -> dict:
    active = active_version(kind)
    waiting = db.session.scalars(
        db.select(RaFormulaVersion).where(
            RaFormulaVersion.kind == kind,
            RaFormulaVersion.status == "draft",
            RaFormulaVersion.requested_at.is_not(None),
        )
    ).all()
    drafts = (
        db.select(db.func.count(RaAssessment.id))
        .join(RaLocation, RaAssessment.location_id == RaLocation.id)
        .where(RaLocation.kind == kind, RaAssessment.status == "draft")
    )
    if active is not None:
        drafts = drafts.where(RaAssessment.formula_version_id != active.id)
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


def _email_counts(kind: str, since: datetime) -> dict[str, int]:
    """The module's emails of the last 7 days: those linked to one of its RAs (sign-off,
    reminders, escalation, renewal) or buildings (branches) (approval)."""
    counts = {"sent": 0, "retrying": 0, "failed": 0}
    of_assessment = (
        db.select(RaAssessment.id)
        .join(RaLocation, RaAssessment.location_id == RaLocation.id)
        .where(RaLocation.kind == kind)
    )
    of_location = db.select(RaLocation.id).where(RaLocation.kind == kind)
    mine = db.or_(
        (EmailOutbox.related_type == EMAIL_RECORDS[0]) & EmailOutbox.related_id.in_(of_assessment),
        (EmailOutbox.related_type == EMAIL_RECORDS[1]) & EmailOutbox.related_id.in_(of_location),
    )
    for status, attempts, count in db.session.execute(
        db.select(EmailOutbox.status, EmailOutbox.attempts, db.func.count(EmailOutbox.id))
        .where(EmailOutbox.created_at >= since, mine)
        .group_by(EmailOutbox.status, EmailOutbox.attempts)
    ):
        if status == "sent":
            counts["sent"] += count
        elif status == "failed" and (attempts or 0) >= MAX_ATTEMPTS:
            counts["failed"] += count
        else:
            counts["retrying"] += count
    return counts


def _health(kind: str, now: datetime) -> dict:
    """The reminder job's last run (`flask ra run-reminders` serves both modules) and the
    module's emails of the last 7 days."""
    settings = db.session.scalars(db.select(RaSettings)).first()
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
        "emails": {"days": EMAIL_DAYS, **_email_counts(kind, now - timedelta(days=EMAIL_DAYS))},
    }


# --- needs attention -----------------------------------------------------------------------


def _waiting_locations(kind: str, rows_in_filter: set[int] | None, now: datetime) -> list[dict]:
    """The buildings (branches) waiting for approval (new, or to make inactive) longer than the
    reminder days, as Task Management lists them."""
    settings = db.session.scalars(db.select(RaSettings)).first()
    after = settings.reminder_after_days if settings else 3
    noun = approvals.KIND_NOUNS[kind]
    items = []
    for task in approvals.tasks("building", kind=kind, now=now):
        location = task.record
        if task.working_days <= after:
            continue
        if rows_in_filter is not None and location.id not in rows_in_filter:
            continue
        action = approvals.ACTIONS.get(task.action, task.action).format(noun=noun)
        items.append(
            {
                "kind": "location_waiting",
                "rank": 5,
                "title": f"{location.code or noun.capitalize()}  ·  {location.name}",
                "detail": f"{action}, waiting for approval, requested by "
                f"{_person(task.requested_by) or 'someone'}",
                "age_days": task.working_days,
                "age_unit": "working_days",
                "location_id": location.id,
            }
        )
    return items


def _attention(
    kind: str,
    board_rows: list[monitoring.SignoffRow] | None,
    exceptions: dict | None,
    rows: list[monitoring.LocationRow],
    filters: monitoring.Filters,
    config: dict | None,
    health: dict,
    today: date,
    now: datetime,
) -> list[dict]:
    """What needs BCM Admin, most urgent first, as SCCA's: escalated sign-off steps (oldest
    first), exceptions ending within 7 days with no RA started, drafts whose last edit day is
    within 3 days, overdue renewals with no open RA and no active exception, buildings
    (branches) waiting for approval longer than the reminder days, a configuration draft waiting
    for its second person for more than 3 working days, and email or scheduler problems."""
    items: list[dict] = []
    for waiting in board_rows or []:
        if waiting.level != "escalated":
            continue
        assessment = waiting.assessment
        signer = waiting.signer.display_name if waiting.signer is not None else None
        items.append(
            {
                "kind": "escalated",
                "rank": 1,
                "title": f"{assessment.ref_no or 'RA'}  ·  {assessment.location.name}",
                "detail": f"{role_title(assessment.formula_version, waiting.role)}  ·  "
                f"{signer or 'no signer'}",
                "age_days": waiting.working_days_waiting,
                "age_unit": "working_days",
                "assessment_id": assessment.id,
            }
        )
    for item in (exceptions or {}).get("expiring_items", []):
        if item["assessments"]:
            continue
        items.append(
            {
                "kind": "exception_ending",
                "rank": 2,
                "title": f"{item['location_code'] or item['location_name']}  ·  exception",
                "detail": f"Ends {item['ends_on']}, no RA started",
                "age_days": item["days_left"],
                "age_unit": "days_left",
                "exception_id": item["id"],
                "ends_on": item["ends_on"],
            }
        )
    for row in rows:
        draft = row.open
        if draft is None or draft.status != "draft" or draft.edit_until is None:
            continue
        if not today <= draft.edit_until <= today + timedelta(days=GRACE_SOON_DAYS):
            continue
        items.append(
            {
                "kind": "draft_closing",
                "rank": 3,
                "title": f"{draft.ref_no or 'Draft'}  ·  {row.location.name}",
                "detail": f"Last day to edit and submit: {draft.edit_until.isoformat()}",
                "age_days": (draft.edit_until - today).days,
                "age_unit": "days_left",
                "assessment_id": draft.id,
            }
        )
    opened = set(
        db.session.scalars(
            db.select(RaWindowException.location_id).where(
                RaWindowException.kind == kind,
                RaWindowException.revoked_at.is_(None),
                RaWindowException.ends_on >= today,
                RaWindowException.location_id.is_not(None),
            )
        )
    )
    for row in rows:
        if row.bucket != "overdue" or row.open is not None or row.location.id in opened:
            continue
        items.append(
            {
                "kind": "overdue_renewal",
                "rank": 4,
                "title": f"{row.location.code or ''}  ·  {row.location.name}".strip(" ·"),
                "detail": "Overdue renewal, no draft, no exception",
                "age_days": -(row.days_left or 0),
                "age_unit": "days_overdue",
                "location_id": row.location.id,
            }
        )
    in_filter = {row.location.id for row in rows} if _has_filter(filters) else None
    items += _waiting_locations(kind, in_filter, now)
    for version in (config or {}).get("waiting", []):
        if version["working_days_waiting"] <= CONFIG_WAIT_DAYS:
            continue
        items.append(
            {
                "kind": "config_waiting",
                "rank": 6,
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
                "rank": 7,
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
                "rank": 7,
                "title": f"{monitoring.MODULE_TITLES[kind]} emails",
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
    permissions: set[str] | frozenset[str],
    serialise: Callable[[Any], dict],
    now: datetime | None = None,
) -> dict:
    """Everything the Overview tab shows for `filters.kind`. Parts the user may not see are left
    out (None). `serialise` gives a board row the board tab's shape."""
    now = now or now_utc()
    today = local_today(now)
    kind = filters.kind
    rows = monitoring.location_rows(filters, today)
    cards = monitoring.overview(filters, today)["cards"]
    renewals = _renewals(rows)
    board, board_rows = (
        _board(filters, now, serialise)
        if access.code(kind, "manage") in permissions
        else (None, None)
    )
    exceptions = (
        _exceptions(kind, rows, filters, today) if EXCEPTIONS[kind] in permissions else None
    )
    config = _config(kind, now) if CONFIG in permissions else None
    health = _health(kind, now)
    attention = _attention(kind, board_rows, exceptions, rows, filters, config, health, today, now)
    overdue = next(b for b in renewals["buckets"] if b["bucket"] == "overdue")
    # The campaign counts every Annual review building in the org filters, whatever the
    # highest residual or reason filter (an Annual review is due by the date alone).
    campaign_rows = (
        monitoring.location_rows(replace(filters, reason=None, level=None), today)
        if filters.reason or filters.level
        else rows
    )
    return {
        "kind": kind,
        "generated_at": _iso(now),
        "today": today.isoformat(),
        "kpis": {
            # Draft is every draft (Waiting for submission, Need revision, In revision), as
            # Monitoring's Draft group.
            "drafts": cards["drafts"] + cards["need_revision"] + cards["in_revision"],
            "waiting_submission": cards["waiting_submission"],
            "need_revision": cards["need_revision"],
            "in_revision": cards["in_revision"],
            "in_approval": cards["in_signoff"],
            "escalated": cards["escalated"],
            "overdue": cards["overdue"],
            "overdue_no_draft": overdue["no_draft"],
            "due_30": cards["due_30"],
            "due_90": cards["due_90"],
            "final": cards["assessed"],
            "active_exceptions": exceptions["active"] if exceptions else None,
            "expiring_exceptions": exceptions["expiring"] if exceptions else None,
        },
        "windows": _windows(kind, campaign_rows, today),
        "board": board,
        "exceptions": exceptions,
        "renewals": renewals,
        "config": config,
        "health": {**health, "outbox_link": OUTBOX in permissions},
        "attention": {"total": len(attention), "items": attention[:ATTENTION_SHOWN]},
    }
