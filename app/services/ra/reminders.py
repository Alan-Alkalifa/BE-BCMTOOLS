"""RA approval reminders, escalation and renewal notices, like SCCA's. Run by
`flask ra run-reminders` every 30 minutes (Docker Compose `scheduler` service, or Windows Task
Scheduler).

- A waiting sign-off step gets a reminder after `reminder_after_days` working days, then every
  `reminder_every_days`; a reminder sent from the BCM board counts as one. After
  `escalate_after_days` the signer, BCM (everyone with `ra.manage`) and the extra addresses
  get one escalation email.
- The current approved RA of each active building gets renewal notices
  `renewal_notice_days` before its renewal date (until a new assessment is started), and an
  overdue notice every `overdue_repeat_days` once the date has passed and no renewal is
  approved.
- A returned RA its assessor hasn't accepted yet (Need revision) reminds the assessor once each
  working day, from the working day after the return, until they accept it.
- Buildings and disasters waiting for approval remind their approvers (approvals.py, Task
  Management): buildings like a sign-off step, disasters every few hours at any hour. While the
  Sites menu is off (Administration > Menus) disasters and incidents send nothing; buildings
  keep their reminders.
- Annual review assessment windows: an email when a window opens and on its reminder days
  (window_notices.py).
- Emails go out on weekdays inside the sending window (WIB), except disaster reminders. Every
  send is recorded (on the sign-off step or the waiting record, or as an `ra_notices` row), so
  running the command twice sends nothing new.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from ...extensions import db
from ...models import EmailOutbox, RaAssessment, RaNotice, RaSignoff, User
from ...models.ra import KINDS
from ..admin import rbac
from ..scca.workdays import in_window, local, local_today, now_utc, working_days_between
from . import approvals, monitoring, notifications, signoff, window_notices
from .admin_config import settings


@dataclass
class RunResult:
    reminded: int = 0
    escalated: int = 0
    approvals_reminded: int = 0
    approvals_escalated: int = 0
    revision_reminders: int = 0
    renewal_notices: int = 0
    overdue_notices: int = 0
    window_notices: int = 0
    skipped: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def bcm_users() -> list[User]:
    """Escalation recipients: every active user who can use the RA BCM board."""
    return list(
        db.session.scalars(
            db.select(User).where(User.id.in_(rbac.users_with("ra.manage")), User.is_active)
        )
    )


def run(now: datetime | None = None, *, ignore_window: bool = False) -> RunResult:
    now = now or now_utc()
    config = settings()
    result = RunResult()
    if not config.reminders_enabled:
        result.skipped = "Reminders are off in RA configuration."
        return result
    # Waiting buildings and disasters: disasters at any hour, buildings inside the window.
    waiting = approvals.run(config, now, ignore_window=ignore_window)
    result.approvals_reminded, result.approvals_escalated = waiting.reminded, waiting.escalated
    if not ignore_window and not in_window(now, config.window_start_hour, config.window_end_hour):
        result.skipped = "Outside the sending window."
        db.session.commit()
        return result
    bcm = bcm_users()
    for kind in KINDS:
        _approvals(kind, now, config, bcm, result)
        _renewals(kind, now, config, result)
    _revisions(now, result)
    result.window_notices = window_notices.run(now)
    db.session.commit()
    return result


def _step(assessment: RaAssessment) -> RaSignoff | None:
    role = assessment.current_signoff_role
    return next((row for row in assessment.signoffs if row.role == role), None)


def _approvals(kind: str, now, config, bcm, result: RunResult) -> None:
    for row in monitoring.bottlenecks(kind, now=now):
        step = _step(row.assessment)
        if step is None:
            continue
        days = row.working_days_waiting
        if days >= config.escalate_after_days and step.escalated_at is None:
            notifications.escalation(
                row.assessment, step.signer, days, bcm, list(config.extra_escalation_emails or [])
            )
            step.escalated_at = now
            result.escalated += 1
        if days < config.reminder_after_days or step.signer is None:
            continue
        due = (step.reminders_sent or 0) == 0 or (
            step.last_reminded_at is not None
            and working_days_between(step.last_reminded_at, now) >= config.reminder_every_days
        )
        if not due:
            continue
        notifications.reminder(row.assessment, step.signer, days)
        step.reminders_sent = (step.reminders_sent or 0) + 1
        step.last_reminded_at = now
        result.reminded += 1
        db.session.flush()


def _revisions(now, result: RunResult) -> None:
    """Need revision: remind the assessor once a working day until they accept the return."""
    today = local_today(now)
    waiting = db.session.scalars(
        db.select(RaAssessment).where(
            RaAssessment.status == "draft",
            RaAssessment.returned_at.is_not(None),
            RaAssessment.revision_accepted_at.is_(None),
        )
    )
    for assessment in waiting:
        days = working_days_between(assessment.returned_at, now)
        if days < 1:
            continue  # returned today: the return email was enough
        last = assessment.revision_reminded_at
        if last is not None and local(last).date() >= today:
            continue  # already reminded today
        notifications.revision_reminder(assessment, signoff.assessor_of(assessment), days)
        assessment.revision_reminded_at = now
        result.revision_reminders += 1
        db.session.flush()


def _renewals(kind: str, now, config, result: RunResult) -> None:
    today = local_today(now)
    thresholds = sorted({int(day) for day in (config.renewal_notice_days or []) if int(day) >= 0})
    extra = list(config.extra_escalation_emails or [])
    for row in monitoring.location_rows(monitoring.Filters(kind=kind), today):
        approved = row.approved
        if approved is None or row.renewal_date is None:
            continue
        days_left = row.days_left
        renewal = row.renewal_date.strftime("%d %b %Y")
        sent = db.session.scalars(
            db.select(RaNotice)
            .where(RaNotice.assessment_id == approved.id)
            .order_by(RaNotice.sent_at.desc())
        ).all()
        if days_left >= 0:
            if row.open is not None:
                continue  # a renewal is being worked on: notices stop
            applicable = [day for day in thresholds if days_left <= day]
            if not applicable:
                continue
            kind_code = f"renewal_{min(applicable)}"
            if any(notice.kind == kind_code for notice in sent):
                continue
            notifications.renewal_notice(approved, renewal, days_left)
            _record(approved, kind_code, now)
            result.renewal_notices += 1
        else:
            last = next((notice for notice in sent if notice.kind == "overdue"), None)
            if last is not None and (today - local(last.sent_at).date()).days < max(
                config.overdue_repeat_days, 1
            ):
                continue
            notifications.overdue_notice(approved, renewal, -days_left, bcm_users(), extra)
            _record(approved, "overdue", now)
            result.overdue_notices += 1


def _record(assessment: RaAssessment, kind: str, now: datetime) -> None:
    outbox_id = db.session.scalars(
        db.select(EmailOutbox.id).order_by(EmailOutbox.id.desc())
    ).first()
    db.session.add(
        RaNotice(assessment_id=assessment.id, kind=kind, sent_at=now, email_outbox_id=outbox_id)
    )
    db.session.flush()


def nudge_problem(assessment: RaAssessment, now: datetime | None = None) -> str | None:
    """Why the waiting signer can't be reminded now, or None: the RA isn't in sign-off, its step
    has no signer, or the signer was already reminded today (as SCCA's, once a day)."""
    now = now or now_utc()
    step = _step(assessment)
    if assessment.status != "in_signoff" or step is None:
        return "This RA is no longer in sign-off."
    if step.signer is None:
        return "The waiting step has no signer."
    if step.last_reminded_at and local(step.last_reminded_at).date() == local(now).date():
        return "The signer was already reminded today."
    return None


def nudge(assessment: RaAssessment, actor: User | None, now: datetime | None = None) -> bool:
    """A reminder sent now from the BCM board; it counts as one for the reminder clock."""
    now = now or now_utc()
    step = _step(assessment)
    if assessment.status != "in_signoff" or step is None or step.signer is None:
        return False
    waiting = next(
        (row for row in monitoring.bottlenecks(assessment.formula_version.kind, now=now)
         if row.assessment.id == assessment.id),
        None,
    )  # fmt: skip
    days = waiting.working_days_waiting if waiting else 0
    sent = notifications.reminder(assessment, step.signer, days, actor)
    step.reminders_sent = (step.reminders_sent or 0) + 1
    step.last_reminded_at = now
    db.session.commit()
    return sent
