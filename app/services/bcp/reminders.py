"""BCP reminders, escalation and renewal notices, as BIANCA's (services/bianca/reminders.py).

By hand from BCP > Monitoring (and the approval board's nudge):
- Approval: to the signer of the BCP's current sign-off step (the Group's BCM coordinator when
  the step has no signer with an email).
- Renewals: to the BCP's coordinator and alternate, when the final BCP is due for review or
  overdue (a BCP follows its BIA: it is due when its source BIA is due for renewal).

Automatically by `run()` (`flask bcp run-reminders`, every 30 minutes by the scheduler), by the
rules in Administration > BCP configuration > Reminders and escalation (services/bcp/settings.py):
- reminders to the signer from `reminder_after_days`, then every `reminder_every_days`;
- one escalation per step at `escalate_after_days`, to BCM (bcp.approval.manage), the extra
  addresses, the coordinator and, when set, the signer's supervisor;
- renewal notices at each of `renewal_notice_days` before the review date, then an overdue
  notice every `overdue_repeat_days` (copied to BCM).

Everything is a `bcp_events` row ("reminded", "escalated", "renewal_notice"), so no new column is
needed and nothing is sent twice. Days of approval are working days; renewal days are calendar
days, as BIANCA's.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from html import escape

from flask import current_app
from sqlalchemy import text

from ...extensions import db
from ...models import BcpEvent, BcpPlan, User
from ..admin import audit, mail, rbac
from ..scca.workdays import in_window, local, local_today, now_utc, working_days_between
from . import monitoring
from . import settings as bcp_settings

logger = logging.getLogger(__name__)


def _deliver(to: list[str], subject: str, html: str, related=None) -> bool:
    clean = sorted({e.strip().lower() for e in to if e and "@" in e})
    if not clean:
        return False
    try:
        return bool(mail.send(clean, subject, html, related=related))
    except Exception as error:  # noqa: BLE001
        logger.warning("Could not send BCP reminder email to %s: %s", clean, error)
        return False


def _email(user_id: int | None) -> str | None:
    user = db.session.get(User, user_id) if user_id else None
    return user.email if user is not None and user.is_active and user.email else None


def _title(plan: BcpPlan) -> str:
    return f"{plan.ref_no} – {plan.org_group or 'Group'}"


def _body(
    plan: BcpPlan, lines: list[str], url: str | None = None, label: str = "Open BCP in BCM Tools"
) -> str:
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    paragraphs = "".join(f"<p>{line}</p>" for line in lines)
    details = (
        f"{paragraphs}"
        f"<p><b>Group:</b> {escape(plan.org_group or '—')}<br>"
        f"<b>Directorate:</b> {escape(plan.directorate or '—')}<br>"
        f"<b>BCP ref. no.:</b> {escape(plan.ref_no)}<br>"
        f"<b>Source BIA:</b> {escape(plan.bia_ref_no or '—')}</p>"
    )
    return mail.layout(_title(plan), details, url or f"{base}/bcp/monitoring/{plan.id}", label)


def _sender(actor: User | None) -> str:
    return escape(
        (actor.display_name or actor.email or "BCM Administration")
        if actor
        else "BCM Administration"
    )


def reminders_sent(plan: BcpPlan, step_code: str | None) -> int:
    return sum(
        1
        for e in plan.events
        if e.action == "reminded" and (e.detail or {}).get("step") == step_code
    )


def _skip(plan: BcpPlan | None, plan_id: int, reason: str) -> dict:
    return {
        "id": plan_id,
        "ref_no": plan.ref_no if plan else None,
        "group": plan.org_group if plan else None,
        "reason": reason,
    }


def remind_approvals(ids: list[int], actor: User | None) -> dict:
    """Remind the signer of each BCP's current step (Monitoring > Approval)."""
    now = now_utc()
    reminded, skipped = [], []
    for plan_id in ids:
        plan = db.session.get(BcpPlan, plan_id)
        if plan is None or plan.status != "in_approval":
            skipped.append(_skip(plan, plan_id, "Only a BCP in approval can be reminded."))
            continue
        step = monitoring.pending_signoff(plan)
        if step is None:
            skipped.append(_skip(plan, plan_id, "No pending sign-off step found."))
            continue
        to = _email(step.user_id) or _email(plan.coordinator_id)
        if not to:
            skipped.append(_skip(plan, plan_id, "The signer and coordinator have no email."))
            continue
        days = working_days_between(step.pending_since or plan.submitted_at, now)
        sent = _deliver(
            [to] if to else [],
            f"Reminder: BCP waiting for your approval – {_title(plan)}",
            _body(
                plan,
                [
                    f"{_sender(actor)} sent a reminder: this BCP has been waiting "
                    f"<b>{days} working days</b> at step <b>{escape(step.title)}</b>.",
                    "Please review it in BCM Tools.",
                ],
            ),
            related=plan,
        )
        plan.events.append(
            BcpEvent(
                action="reminded",
                actor_id=actor.id if actor else None,
                detail={"step": step.step_code, "to": to, "sent": sent},
                created_at=now,
            )
        )
        count = reminders_sent(plan, step.step_code)
        audit.record(
            "bcp.approval_reminded",
            actor,
            target=plan,
            detail={
                "ref_no": plan.ref_no,
                "org_group": plan.org_group,
                "directorate": plan.directorate,
                "step": step.step_code,
                "reminders_sent": count,
            },
        )
        reminded.append(
            {
                "id": plan.id,
                "ref_no": plan.ref_no,
                "group": plan.org_group or "—",
                "signer": step.name or step.title,
                "reminders_sent": count,
                "sent": sent,
            }
        )
    db.session.commit()
    return {"reminded": reminded, "skipped": skipped}


def remind_renewals(ids: list[int], actor: User | None) -> dict:
    """Tell each final BCP's coordinator and alternate its review is due (Monitoring >
    Renewals)."""
    now = now_utc()
    today = local_today(now)
    reminded, skipped = [], []
    for plan_id in ids:
        plan = db.session.get(BcpPlan, plan_id)
        due = monitoring.due_date(plan) if plan is not None else None
        if plan is None or due is None:
            reason = "Only a final BCP can receive a renewal reminder."
            skipped.append(_skip(plan, plan_id, reason))
            continue
        to = [e for e in (_email(plan.coordinator_id), _email(plan.alternate_id)) if e]
        if not to:
            skipped.append(_skip(plan, plan_id, "The coordinator and alternate have no email."))
            continue
        days_left = (due - today).days
        group = escape(plan.org_group or "this Group")
        if days_left < 0:
            subject = f"Overdue BCP review ({-days_left} days overdue): {_title(plan)}"
            line = (
                f"{_sender(actor)} sent a reminder: the BCP of <b>{group}</b> passed its review "
                f"date on <b>{due:%d %b %Y}</b> (<b>{-days_left} days overdue</b>)."
            )
        else:
            subject = f"BCP review due in {days_left} days: {_title(plan)}"
            line = (
                f"{_sender(actor)} sent a reminder: the review of the BCP of <b>{group}</b> is "
                f"due on <b>{due:%d %b %Y}</b> ({days_left} days left)."
            )
        sent = _deliver(
            to,
            subject,
            _body(
                plan,
                [
                    line,
                    "The BCP follows its BIA: renew the Group's BIA in BIANCA, then bring the BCP "
                    "up to the new BIA in BCP > Manage.",
                ],
            ),
            related=plan,
        )
        plan.events.append(
            BcpEvent(
                action="renewal_notice",
                actor_id=actor.id if actor else None,
                detail={
                    "kind": "manual",
                    "due": due.isoformat(),
                    "days_left": days_left,
                    "sent": sent,
                },
                created_at=now,
            )
        )
        audit.record(
            "bcp.renewal_reminded",
            actor,
            target=plan,
            detail={
                "ref_no": plan.ref_no,
                "org_group": plan.org_group,
                "directorate": plan.directorate,
                "renewal_date": due.isoformat(),
                "days_left": days_left,
            },
        )
        reminded.append(
            {"id": plan.id, "ref_no": plan.ref_no, "group": plan.org_group or "—", "sent": sent}
        )
    db.session.commit()
    return {"reminded": reminded, "skipped": skipped}


# --- Automatic run (flask bcp run-reminders) --------------------------------------------------


@dataclass
class RunResult:
    reminded: int = 0
    escalated: int = 0
    renewal_notices: int = 0
    overdue_notices: int = 0
    skipped: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def bcm_emails() -> list[str]:
    """Active users who run the BCP approval board (bcp.approval.manage)."""
    return [
        email
        for email in db.session.scalars(
            db.select(User.email).where(
                User.is_active.is_(True), User.id.in_(rbac.users_with("bcp.approval.manage"))
            )
        )
        if email
    ]


def _supervisor_email(user_id: int | None) -> str | None:
    from ..bianca.reminders import supervisor_email

    return supervisor_email(db.session.get(User, user_id)) if user_id else None


def _approval_link(plan: BcpPlan) -> tuple[str, str]:
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    return f"{base}/bcp/approval/{plan.id}", "Review the BCP in BCM Tools"


RUN_LOCK = "bcm_tools.bcp_reminders"


@contextmanager
def _run_lock() -> Iterator[bool]:
    """One run at a time across processes: the scheduler and Run reminders now (any gunicorn
    worker). Each run checks what it already sent, then sends: two at once would both send.

    A MySQL named lock, held on a connection of its own: each email commits the session, which
    hands the session's connection back to the pool, so a lock taken there would not last.
    Timeout 0: a second run doesn't wait, it stops. SQLite (the tests) runs in one process."""
    if db.engine.dialect.name not in ("mysql", "mariadb"):
        yield True
        return
    conn = db.engine.connect()
    try:
        got = conn.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": RUN_LOCK}).scalar()
        try:
            yield bool(got)
        finally:
            if got:
                conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": RUN_LOCK})
    finally:
        conn.close()


def run(now: datetime | None = None, *, ignore_window: bool = False) -> RunResult:
    """Send what is due by the reminder rules. Safe to run often: nothing is sent twice."""
    result = RunResult()
    with _run_lock() as mine:
        if not mine:
            result.skipped = "Another reminder run is in progress."
            return result
        # Read what the run before has committed: end any transaction (MySQL's REPEATABLE READ
        # snapshot) that began before the lock was taken.
        db.session.commit()
        _run(now or now_utc(), ignore_window, result)
    return result


def _run(now: datetime, ignore_window: bool, result: RunResult) -> None:
    rules = bcp_settings.get()
    if not rules.get("reminders_enabled", True):
        result.skipped = "Reminders are off in BCP settings."
        return
    start, end = int(rules.get("window_start_hour", 8)), int(rules.get("window_end_hour", 17))
    if not ignore_window and not in_window(now, start, end):
        result.skipped = "Outside the sending window."
        return
    if mail.active_provider() is None:
        # Every run would otherwise queue a failed email per reminder in the outbox.
        result.skipped = "Email is off: no SMTP provider is active."
        return
    bcm = bcm_emails()
    _approvals(now, rules, bcm, result)
    _renewals(now, rules, bcm, result)
    db.session.commit()


def _approvals(now: datetime, rules: dict, bcm: list[str], result: RunResult) -> None:
    first = int(rules.get("reminder_after_days", 3))
    every = int(rules.get("reminder_every_days", 2))
    escalate = int(rules.get("escalate_after_days", 7))
    extra = list(rules.get("extra_escalation_emails") or [])
    waiting = db.session.scalars(db.select(BcpPlan).where(BcpPlan.status == "in_approval")).all()
    for plan in waiting:
        step = monitoring.pending_signoff(plan)
        if step is None:
            continue
        since = step.pending_since or plan.submitted_at or plan.created_at or now
        days = max(0, working_days_between(since, now))
        title = escape(step.title)

        if days >= escalate and monitoring.escalated_at(plan, step.step_code, since) is None:
            recipients = [*bcm, *extra, _email(plan.coordinator_id)]
            if rules.get("escalate_to_supervisor", True):
                recipients.append(_supervisor_email(step.user_id))
            delivered = _deliver(
                [r for r in recipients if r],
                f"Escalated BCP approval ({days} working days): {_title(plan)}",
                _body(
                    plan,
                    [
                        f"This BCP has been waiting <b>{days} working days</b> at step "
                        f"<b>{title}</b> ({escape(step.name or 'Unassigned')}).",
                        "It has passed the escalation threshold set in BCP reminders.",
                    ],
                ),
                related=plan,
            )
            # Not delivered (SMTP refused, nobody to send to): the next run tries again.
            if delivered:
                plan.events.append(
                    BcpEvent(
                        action="escalated",
                        detail={"step": step.step_code, "working_days": days},
                        created_at=now,
                    )
                )
                audit.record(
                    "bcp.approval_escalated",
                    None,
                    target=plan,
                    detail={
                        "ref_no": plan.ref_no,
                        "org_group": plan.org_group,
                        "directorate": plan.directorate,
                        "step": step.step_code,
                        "working_days": days,
                    },
                )
                result.escalated += 1

        if days < first:
            continue
        sent_at = [
            e.created_at
            for e in plan.events
            if e.action == "reminded"
            and (e.detail or {}).get("step") == step.step_code
            and (e.detail or {}).get("sent", True)
            and e.created_at is not None
            and e.created_at >= since
        ]
        if sent_at and working_days_between(max(sent_at), now) < every:
            continue
        to = _email(step.user_id) or _email(plan.coordinator_id)
        if not to:
            continue
        url, label = _approval_link(plan)
        body = _body(
            plan,
            [
                f"This BCP has been waiting <b>{days} working days</b> for your sign-off at "
                f"step <b>{title}</b>.",
                "Please review it in BCM Tools.",
            ],
            url=url,
            label=label,
        )
        if not _deliver(
            [to], f"Reminder: BCP waiting for your approval – {_title(plan)}", body, related=plan
        ):
            continue  # not delivered: the next run tries again
        plan.events.append(
            BcpEvent(
                action="reminded",
                detail={"step": step.step_code, "to": to, "sent": True, "auto": True},
                created_at=now,
            )
        )
        audit.record(
            "bcp.approval_reminded",
            None,
            target=plan,
            detail={
                "ref_no": plan.ref_no,
                "org_group": plan.org_group,
                "directorate": plan.directorate,
                "step": step.step_code,
                "reminders_sent": reminders_sent(plan, step.step_code),
                "auto": True,
            },
        )
        result.reminded += 1
        db.session.flush()


def _renewals(now: datetime, rules: dict, bcm: list[str], result: RunResult) -> None:
    today = local_today(now)
    thresholds = sorted({int(d) for d in (rules.get("renewal_notice_days") or [90, 30, 7])})
    repeat = max(1, int(rules.get("overdue_repeat_days", 30)))
    extra = list(rules.get("extra_escalation_emails") or [])
    finals = db.session.scalars(db.select(BcpPlan).where(BcpPlan.status == "final")).all()
    for plan in finals:
        due = monitoring.due_date(plan)
        if due is None:
            continue
        days_left = (due - today).days
        notices = [e for e in plan.events if e.action == "renewal_notice"]
        kinds = {(e.detail or {}).get("kind") for e in notices}
        owners = [e for e in (_email(plan.coordinator_id), _email(plan.alternate_id)) if e]
        group = escape(plan.org_group or "this Group")
        if days_left >= 0:
            reached = [d for d in thresholds if days_left <= d]
            if not reached:
                continue
            kind = f"renewal_{min(reached)}"
            if kind in kinds:
                continue
            delivered = _deliver(
                owners,
                f"BCP review due in {days_left} days: {_title(plan)}",
                _body(
                    plan,
                    [
                        f"The review of the BCP of <b>{group}</b> is due on "
                        f"<b>{due:%d %b %Y}</b> ({days_left} days left), when its BIA is due "
                        "for renewal.",
                        "The BCP follows its BIA: renew the Group's BIA in BIANCA, then bring "
                        "the BCP up to the new BIA in BCP > Manage.",
                    ],
                ),
                related=plan,
            )
            if delivered:
                result.renewal_notices += 1
        else:
            last = max(
                (
                    e.created_at
                    for e in notices
                    if (e.detail or {}).get("kind") == "overdue" and e.created_at
                ),
                default=None,
            )
            if last is not None and (today - local(last).date()).days < repeat:
                continue
            kind = "overdue"
            delivered = _deliver(
                [*owners, *bcm, *extra],
                f"Overdue BCP review ({-days_left} days overdue): {_title(plan)}",
                _body(
                    plan,
                    [
                        f"The BCP of <b>{group}</b> passed its review date on "
                        f"<b>{due:%d %b %Y}</b> (<b>{-days_left} days overdue</b>).",
                        "Renew the Group's BIA, then bring the BCP up to it as soon as possible.",
                    ],
                ),
                related=plan,
            )
            if delivered:
                result.overdue_notices += 1
        if not delivered:
            continue  # not delivered: the next run tries again
        plan.events.append(
            BcpEvent(
                action="renewal_notice",
                detail={"kind": kind, "due": due.isoformat(), "days_left": days_left},
                created_at=now,
            )
        )
        audit.record(
            "bcp.renewal_notice",
            None,
            target=plan,
            detail={
                "ref_no": plan.ref_no,
                "org_group": plan.org_group,
                "directorate": plan.directorate,
                "kind": kind,
                "renewal_date": due.isoformat(),
                "days_left": days_left,
            },
        )
        db.session.flush()
