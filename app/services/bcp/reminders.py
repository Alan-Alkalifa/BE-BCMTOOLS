"""BCP reminders sent by hand from BCP > Monitoring, as BIA Monitoring's:

- Approval: to the signer of the BCP's current sign-off step (the Group's BCM coordinator when
  the step has no signer with an email).
- Renewals: to the BCP's coordinator and alternate, when the final BCP is due for review or
  overdue.

Each reminder is a `bcp_events` row ("reminded" / "renewal_notice"), so the count per step needs
no new column. The automatic reminders and escalation belong to the BCP approval module.
"""

from __future__ import annotations

import logging
from html import escape

from flask import current_app

from ...extensions import db
from ...models import BcpEvent, BcpPlan, User
from ..admin import audit, mail
from ..scca.workdays import local_today, now_utc, working_days_between
from . import monitoring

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


def _body(plan: BcpPlan, lines: list[str]) -> str:
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    paragraphs = "".join(f"<p>{line}</p>" for line in lines)
    details = (
        f"{paragraphs}"
        f"<p><b>Group:</b> {escape(plan.org_group or '—')}<br>"
        f"<b>Directorate:</b> {escape(plan.directorate or '—')}<br>"
        f"<b>BCP ref. no.:</b> {escape(plan.ref_no)}<br>"
        f"<b>Source BIA:</b> {escape(plan.bia_ref_no or '—')}</p>"
    )
    return mail.layout(
        _title(plan), details, f"{base}/bcp/monitoring/{plan.id}", "Open BCP in BCM Tools"
    )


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
            detail={"ref_no": plan.ref_no, "step": step.step_code, "reminders_sent": count},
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
                detail={"due": due.isoformat(), "days_left": days_left, "sent": sent},
                created_at=now,
            )
        )
        audit.record(
            "bcp.renewal_reminded",
            actor,
            target=plan,
            detail={"ref_no": plan.ref_no, "renewal_date": due.isoformat(), "days_left": days_left},
        )
        reminded.append(
            {"id": plan.id, "ref_no": plan.ref_no, "group": plan.org_group or "—", "sent": sent}
        )
    db.session.commit()
    return {"reminded": reminded, "skipped": skipped}
