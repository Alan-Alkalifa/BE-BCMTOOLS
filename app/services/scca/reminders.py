"""Approval reminders, escalation and renewal notices. Run by `flask scca run-reminders`
every 30 minutes (Docker Compose `scheduler` service, or Windows Task Scheduler).

- A pending step gets a reminder after `reminder_after_days` working days, then every
  `reminder_every_days`; a Nudge from the BCM board counts as one. After
  `escalate_after_days` the escalation recipients get one escalation email.
- The latest final SCCA of each application gets renewal notices `renewal_notice_days`
  before its renewal date (until a renewal SCCA exists), and an overdue notice every
  `overdue_repeat_days` once the date has passed and no renewal is final.
- Annual review assessment windows: an email when a window opens and on its reminder days
  (services/scca/window_notices.py).
- Emails go out on weekdays inside the sending window (WIB). Every send is recorded (on the
  step, or as an `scca_notices` row), so running the command twice sends nothing new.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from ...extensions import db
from ...models import EmailOutbox, SccaAssessment, SccaNotice, User
from ..admin import rbac
from . import activity, approval, monitoring, notifications, settings, window_notices
from .workdays import in_window, local, local_today, now_utc, working_days_between


@dataclass
class RunResult:
    reminded: int = 0
    escalated: int = 0
    renewal_notices: int = 0
    overdue_notices: int = 0
    window_notices: int = 0
    skipped: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def bcm_users() -> list[User]:
    """Escalation recipients: every active user who can use the BCM approval board."""
    return list(
        db.session.scalars(
            db.select(User).where(User.id.in_(rbac.users_with("scca.approval.manage")))
        )
    )


def supervisor_email(user: User | None) -> str | None:
    """The waiting approver's direct supervisor (linked user first, else the HR DS email)."""
    if user is None:
        return None
    if user.supervisor is not None and user.supervisor.is_active and user.supervisor.email:
        return user.supervisor.email
    return user.supervisor_email or None


def _last_outbox_id() -> int | None:
    return db.session.scalars(db.select(EmailOutbox.id).order_by(EmailOutbox.id.desc())).first()


def run(now: datetime | None = None, *, ignore_window: bool = False) -> RunResult:
    now = now or now_utc()
    config = settings.get()
    result = RunResult()
    if not config.reminders_enabled:
        result.skipped = "Reminders are off in SCCA settings."
        return result
    if not ignore_window and not in_window(now, config.window_start_hour, config.window_end_hour):
        result.skipped = "Outside the sending window."
        return result
    bcm = bcm_users()
    _approvals(now, config, bcm, result)
    _renewals(now, config, bcm, result)
    result.window_notices = window_notices.run(now)
    db.session.commit()
    return result


def _approvals(now, config, bcm, result: RunResult) -> None:
    waiting = db.session.scalars(
        db.select(SccaAssessment).where(SccaAssessment.status == "in_approval")
    ).all()
    for assessment in waiting:
        pending = assessment.pending_role
        step = next((row for row in assessment.signoffs if row.role == pending), None)
        if step is None:
            continue
        since = step.pending_since or assessment.submitted_at
        days = working_days_between(since, now)
        if days >= config.escalate_after_days and step.escalated_at is None:
            extra = list(config.extra_escalation_emails or [])
            supervisor = supervisor_email(step.user) if config.escalate_to_supervisor else None
            if supervisor and supervisor not in extra:
                extra.append(supervisor)
            notifications.escalation(assessment, step.user, days, bcm, extra)
            step.escalated_at = now
            approval._event(
                assessment,
                "escalated",
                None,
                step.role,
                to_user=step.user,
                approver=approval._name(step.user),
                working_days=days,
            )
            result.escalated += 1
        if days < config.reminder_after_days:
            continue
        due = (step.reminders_sent or 0) == 0 or (
            step.last_reminded_at is not None
            and working_days_between(step.last_reminded_at, now) >= config.reminder_every_days
        )
        if not due:
            continue
        notifications.reminder(assessment, step.user, days)
        step.reminders_sent = (step.reminders_sent or 0) + 1
        step.last_reminded_at = now
        approval._event(
            assessment,
            "reminded",
            None,
            step.role,
            to_user=step.user,
            approver=approval._name(step.user),
            working_days=days,
        )
        result.reminded += 1
        db.session.flush()


def _renewals(now, config, bcm, result: RunResult) -> None:
    today = local_today(now)
    thresholds = sorted({int(day) for day in (config.renewal_notice_days or []) if int(day) >= 0})
    for app in monitoring._applications(monitoring._load()):
        final_row = app.latest_final
        if final_row is None or final_row.due_date is None:
            continue
        days_left = (final_row.due_date - today).days
        sent = db.session.scalars(
            db.select(SccaNotice)
            .where(SccaNotice.assessment_id == final_row.id)
            .order_by(SccaNotice.sent_at.desc())
        ).all()
        kinds = {notice.kind for notice in sent}
        final = db.session.get(SccaAssessment, final_row.id)
        owner = final.application_owner_user
        if days_left >= 0:
            if app.open is not None:
                continue  # a renewal exists: notices stop
            applicable = [day for day in thresholds if days_left <= day]
            if not applicable:
                continue
            kind = f"renewal_{min(applicable)}"
            if kind in kinds:
                continue
            notifications.renewal_notice(final, days_left, owner)
            _record(final, kind, now, days_left=days_left)
            result.renewal_notices += 1
        else:
            last = next((notice for notice in sent if notice.kind == "overdue"), None)
            if last is not None and (today - local(last.sent_at).date()).days < max(
                config.overdue_repeat_days, 1
            ):
                continue
            notifications.overdue_notice(
                final, -days_left, owner, bcm, list(config.extra_escalation_emails or [])
            )
            _record(final, "overdue", now, days_overdue=-days_left)
            result.overdue_notices += 1


def _record(final: SccaAssessment, kind: str, now: datetime, **detail) -> None:
    outbox_id = _last_outbox_id()
    db.session.add(
        SccaNotice(assessment_id=final.id, kind=kind, sent_at=now, email_outbox_id=outbox_id)
    )
    activity.log("renewal_notice", final, None, kind=kind, **detail)
    db.session.flush()
