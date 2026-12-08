"""BIANCA approval reminders, escalation and annual renewal notices.

Controlled live by `app/services/bianca/settings.py` (the Reminders and escalation page).
Uses the existing `bianca_signoffs` columns (`pending_since`, `reminders_sent`,
`last_reminded_at`, `escalated_at`) and `bianca_approval_events` so no extra database tables
are required. Safe to run repeatedly: nothing is sent twice.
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
from ...models import BiancaApprovalEvent, BiancaAssessment, User
from ...models.bianca import constants as c
from ..admin import audit, mail, rbac
from ..scca.workdays import in_window, local, local_today, now_utc, working_days_between
from . import activity, approval, config, monitoring, organization
from . import calculator as calc
from . import settings as bianca_settings

logger = logging.getLogger(__name__)


@dataclass
class RunResult:
    reminded: int = 0
    escalated: int = 0
    renewal_notices: int = 0
    overdue_notices: int = 0
    skipped: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def bcm_users() -> list[User]:
    """Active users holding `bianca.approval.manage`."""
    return list(
        db.session.scalars(
            db.select(User).where(
                User.is_active.is_(True),
                User.id.in_(rbac.users_with("bianca.approval.manage")),
            )
        )
    )


def supervisor_email(user: User | None) -> str | None:
    if user is None:
        return None
    if user.supervisor is not None and user.supervisor.is_active and user.supervisor.email:
        return user.supervisor.email
    return user.supervisor_email or None


def _deliver(to_emails: list[str], subject: str, html_body: str, related=None) -> bool:
    clean = sorted({e.strip().lower() for e in to_emails if e and "@" in e})
    if not clean:
        return False
    try:
        return bool(mail.send(clean, subject, html_body, related=related))
    except Exception as error:  # noqa: BLE001
        logger.warning("Could not send BIANCA reminder email to %s: %s", clean, error)
        return False


def _link(bia: BiancaAssessment) -> str:
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000")
    return f"{base}/bianca/monitoring/{bia.id}"


def _title(bia: BiancaAssessment) -> str:
    ref = bia.ref_no or f"BIA #{bia.id}"
    return f"{ref} – {bia.org_group or 'Group'}"


def _body(
    bia: BiancaAssessment,
    lines: list[str],
    bia_cfg=None,
    *,
    action_url: str | None = None,
    action_label: str = "Open BIA in Monitoring",
    actions: list[tuple[str, str, str]] | None = None,
) -> str:
    bia_cfg = bia_cfg or config.load(bia)
    paragraphs = "".join(f"<p>{line}</p>" for line in lines)
    cat = escape(
        calc.highest_category([fn.category for fn in bia.functions], bia_cfg) or "Not rated"
    )
    mtd = escape(calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], bia_cfg) or "—")
    details = (
        f"{paragraphs}"
        f"<p><b>Group:</b> {escape(bia.org_group or '—')}<br>"
        f"<b>Directorate:</b> {escape(bia.directorate or '—')}<br>"
        f"<b>Ref. no.:</b> {escape(bia.ref_no or '—')}<br>"
        f"<b>Highest criticality:</b> {cat} (Shortest MTD: {mtd})</p>"
    )
    return mail.layout(
        _title(bia),
        details,
        action_url or _link(bia),
        action_label,
        actions=actions,
    )


RUN_LOCK = "bcm_tools.bianca_reminders"


@contextmanager
def _run_lock() -> Iterator[bool]:
    """Ensure only one reminder run executes at a time across processes."""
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
    result = RunResult()
    with _run_lock() as mine:
        if not mine:
            result.skipped = "Another reminder run is in progress."
            return result
        db.session.commit()
        _run(now or now_utc(), ignore_window, result)
    return result


def _run(now: datetime, ignore_window: bool, result: RunResult) -> None:
    cfg = bianca_settings.get()
    if not cfg.get("reminders_enabled", True):
        result.skipped = "Reminders are off in BIA settings."
        return
    start_hr = int(cfg.get("window_start_hour", 8))
    end_hr = int(cfg.get("window_end_hour", 17))
    if not ignore_window and not in_window(now, start_hr, end_hr):
        result.skipped = "Outside the sending window."
        return

    bcm = bcm_users()
    _approvals(now, cfg, bcm, result)
    _renewals(now, cfg, bcm, result)
    db.session.commit()


def _coordinator_email(bia: BiancaAssessment) -> str | None:
    """Prefer the linked active directory user's email; fall back to the stored copy."""
    user = bia.coordinator_user
    if user is not None and user.is_active and user.email:
        return user.email
    return bia.bcm_coordinator_email


def _alternate_emails(bia: BiancaAssessment) -> list[str]:
    """Every Alternate's email: the linked active user's, else the stored copy."""
    from . import assessments

    emails = []
    for row in assessments.alternates_of(bia):
        user = row.user
        email = user.email if user is not None and user.is_active and user.email else row.email
        if email:
            emails.append(email)
    return emails


def _send_signer_reminder(
    bia: BiancaAssessment,
    step,
    bia_cfg,
    lead_line: str,
) -> bool:
    """Send an approval reminder solely to the active signer (with action buttons), or fall back
    to the coordinator only when the step has no assigned user email (without action buttons)."""
    recipients: list[str] = []
    actions = None
    action_url = None
    action_label = "Open BIA in Monitoring"
    if step.user and step.user.email:
        recipients.append(step.user.email)
        actions = (
            None
            if approval._is_participant(bia, step.user)
            else approval.email_action_buttons(bia, step, rotate=False)
        )
        base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
        action_url = f"{base}/bianca/approval/{bia.id}"
        action_label = "Review full BIA in BCM Tools"
    elif coord_email := _coordinator_email(bia):
        recipients.append(coord_email)
    prompt = (
        "Choose an action below, or review the full BIA in BCM Tools."
        if actions
        else "Please review it in BCM Tools."
    )
    return _deliver(
        recipients,
        f"Reminder: BIA waiting for your approval – {_title(bia)}",
        _body(
            bia,
            [lead_line, prompt],
            bia_cfg,
            action_url=action_url,
            action_label=action_label,
            actions=actions,
        ),
        related=bia,
    )


def _approvals(now: datetime, cfg: dict, bcm: list[User], result: RunResult) -> None:
    reminder_after = int(cfg.get("reminder_after_days", 3))
    reminder_every = int(cfg.get("reminder_every_days", 2))
    escalate_after = int(cfg.get("escalate_after_days", 7))
    escalate_sup = bool(cfg.get("escalate_to_supervisor", True))
    extra_emails = list(cfg.get("extra_escalation_emails") or [])
    require_delivery = mail.active_provider() is not None

    waiting_ids = list(
        db.session.scalars(
            db.select(BiancaAssessment.id).where(BiancaAssessment.status == "in_approval")
        ).all()
    )

    for bia_id in waiting_ids:
        bia = db.session.get(BiancaAssessment, bia_id)
        if bia is None or bia.status != "in_approval":
            continue
        pending_role = bia.pending_role or "group_head"
        step = next((s for s in bia.signoffs if s.role == pending_role), None)
        if step is None:
            continue
        bia_cfg = config.load(bia)
        since = step.pending_since or bia.submitted_at or bia.created_at or now
        days = max(0, working_days_between(since, now))
        role_label = escape(
            bia_cfg.ROLE_TITLES.get(pending_role, c.ROLE_TITLES.get(pending_role, pending_role))
        )

        # 1. Check escalation
        if days >= escalate_after and step.escalated_at is None:
            recipients = [u.email for u in bcm if u.email] + extra_emails
            sup = supervisor_email(step.user) if escalate_sup else None
            if sup:
                recipients.append(sup)
            coord_email = _coordinator_email(bia)
            if coord_email:
                recipients.append(coord_email)
            esc_sent = _deliver(
                recipients,
                f"Escalated BIA approval ({days} working days): {_title(bia)}",
                _body(
                    bia,
                    [
                        f"This BIA has been waiting <b>{days} working days</b> at step "
                        f"<b>{role_label}</b> ({escape(step.name or 'Unassigned')}).",
                        "It has passed the escalation threshold configured in BIA reminders.",
                    ],
                    bia_cfg,
                ),
                related=bia,
            )
            if esc_sent or not require_delivery:
                step.escalated_at = now
                bia.events.append(
                    BiancaApprovalEvent(
                        action="escalated",
                        role=pending_role,
                        note=f"Escalated after {days} working days.",
                    )
                )
                activity.record(
                    "approval_escalated",
                    bia,
                    None,
                    role=pending_role,
                    working_days=days,
                )
                result.escalated += 1

        # 2. Check reminder
        if days < reminder_after:
            db.session.commit()
            continue
        due = (step.reminders_sent or 0) == 0 or (
            step.last_reminded_at is not None
            and working_days_between(step.last_reminded_at, now) >= reminder_every
        )
        if not due:
            db.session.commit()
            continue

        rem_sent = _send_signer_reminder(
            bia,
            step,
            bia_cfg,
            f"This BIA has been waiting <b>{days} working days</b> for your sign-off "
            f"at step <b>{role_label}</b>.",
        )
        if rem_sent or not require_delivery:
            step.reminders_sent = (step.reminders_sent or 0) + 1
            step.last_reminded_at = now
            bia.events.append(
                BiancaApprovalEvent(
                    action="reminded",
                    role=pending_role,
                    note=f"Reminder #{step.reminders_sent} sent ({days} working days).",
                )
            )
            activity.record(
                "reminded",
                bia,
                None,
                role=pending_role,
                working_days=days,
                count=step.reminders_sent,
            )
            result.reminded += 1
        db.session.commit()


def _renewals(now: datetime, cfg: dict, bcm: list[User], result: RunResult) -> None:
    today = local_today(now)
    thresholds = sorted(
        {int(d) for d in (cfg.get("renewal_notice_days") or [90, 30, 7]) if int(d) >= 0}
    )
    overdue_repeat = max(1, int(cfg.get("overdue_repeat_days", 30)))
    extra_emails = list(cfg.get("extra_escalation_emails") or [])
    require_delivery = mail.active_provider() is not None

    group_rows = monitoring._load_group_rows(monitoring.Filters())
    for row in group_rows:
        app_ref = row.get("approved")
        r_date_str = row.get("renewal_date")
        if not app_ref or not r_date_str:
            continue
        bia = db.session.get(BiancaAssessment, app_ref["id"])
        if bia is None:
            continue
        days_left = row.get("days_left")
        if days_left is None:
            continue

        notice_events = [e for e in bia.events if e.action == "renewal_notice"]
        sent_kinds = {e.note for e in notice_events if e.note}
        coord_emails = [
            e
            for e in (
                _coordinator_email(bia),
                *_alternate_emails(bia),
                organization.assigned_owner_email(bia),
            )
            if e
        ]

        if days_left >= 0:
            if row.get("open") is not None:
                continue  # renewal already started
            applicable = [d for d in thresholds if days_left <= d]
            if not applicable:
                continue
            kind = f"renewal_{min(applicable)}"
            if kind in sent_kinds:
                continue
            sent = _deliver(
                coord_emails,
                f"BIA renewal due in {days_left} days: {_title(bia)}",
                _body(
                    bia,
                    [
                        f"The annual review of <b>{escape(bia.org_group or 'this group')}</b> "
                        f"is due on <b>{escape(r_date_str)}</b> ({days_left} days left).",
                        "Please generate or prepare the annual review in BIANCA.",
                    ],
                ),
                related=bia,
            )
            if sent or not require_delivery:
                bia.events.append(
                    BiancaApprovalEvent(action="renewal_notice", note=kind, created_at=now)
                )
                activity.record(
                    "renewal_notice",
                    bia,
                    None,
                    kind=kind,
                    renewal_date=r_date_str,
                    days_left=days_left,
                )
                result.renewal_notices += 1
        else:
            overdue_events = [e for e in notice_events if e.note == "overdue" and e.created_at]
            last_overdue = (
                max(overdue_events, key=lambda e: e.created_at) if overdue_events else None
            )
            if (
                last_overdue is not None
                and (today - local(last_overdue.created_at).date()).days < overdue_repeat
            ):
                continue
            recipients = coord_emails + [u.email for u in bcm if u.email] + extra_emails
            sent = _deliver(
                recipients,
                f"Overdue BIA annual review ({-days_left} days overdue): {_title(bia)}",
                _body(
                    bia,
                    [
                        f"The BIA of <b>{escape(bia.org_group or 'this group')}</b> passed its "
                        f"annual renewal date on <b>{escape(r_date_str)}</b> "
                        f"(<b>{-days_left} days overdue</b>).",
                        "Please complete the annual review as soon as possible.",
                    ],
                ),
                related=bia,
            )
            if sent or not require_delivery:
                bia.events.append(
                    BiancaApprovalEvent(action="renewal_notice", note="overdue", created_at=now)
                )
                activity.record(
                    "renewal_notice",
                    bia,
                    None,
                    kind="overdue",
                    renewal_date=r_date_str,
                    days_left=days_left,
                )
                result.overdue_notices += 1
        db.session.commit()


def remind_approvals_manual(ids: list[int], actor: User | None) -> dict:
    """Manual reminder (nudge) sent by an operator from Monitoring > Approval."""
    now = now_utc()
    reminded = []
    skipped = []

    for bia_id in ids:
        bia = db.session.get(BiancaAssessment, bia_id)
        if bia is None:
            skipped.append({"id": bia_id, "ref_no": None, "reason": "BIA not found."})
            continue
        if bia.status != "in_approval":
            skipped.append(
                {
                    "id": bia.id,
                    "ref_no": bia.ref_no,
                    "group": bia.org_group,
                    "reason": "Only a BIA in approval can be reminded.",
                }
            )
            continue

        pending_role = bia.pending_role or "group_head"
        step = next((s for s in bia.signoffs if s.role == pending_role), None)
        if step is None:
            skipped.append(
                {
                    "id": bia.id,
                    "ref_no": bia.ref_no,
                    "group": bia.org_group,
                    "reason": "No pending sign-off step found.",
                }
            )
            continue

        bia_cfg = config.load(bia)
        since = step.pending_since or bia.submitted_at or bia.created_at or now
        days = max(0, working_days_between(since, now))
        role_label = escape(
            bia_cfg.ROLE_TITLES.get(pending_role, c.ROLE_TITLES.get(pending_role, pending_role))
        )
        sender_name = escape((actor.display_name or actor.email) if actor else "BCM Administration")

        sent = _send_signer_reminder(
            bia,
            step,
            bia_cfg,
            f"{sender_name} sent a manual reminder for this BIA, which has been waiting "
            f"<b>{days} working days</b> at step <b>{role_label}</b>.",
        )
        step.reminders_sent = (step.reminders_sent or 0) + 1
        step.last_reminded_at = now
        bia.events.append(
            BiancaApprovalEvent(
                action="nudged",
                role=pending_role,
                actor_id=actor.id if actor else None,
                to_user_id=step.user_id,
                note=f"Manual reminder #{step.reminders_sent} sent.",
                created_at=now,
            )
        )
        activity.record(
            "nudged",
            bia,
            actor,
            role=pending_role,
            to_name=step.name,
        )
        audit.record(
            "bianca.approval_nudged",
            actor,
            target=bia,
            detail={
                "ref_no": bia.ref_no,
                "group": bia.org_group,
                "status": bia.status,
                "role": pending_role,
                "reminders_sent": step.reminders_sent,
            },
        )
        reminded.append(
            {
                "id": bia.id,
                "ref_no": bia.ref_no,
                "group": bia.org_group or "—",
                "signer": step.name or role_label,
                "reminders_sent": step.reminders_sent,
                "sent": sent,
            }
        )

    db.session.commit()
    return {"reminded": reminded, "skipped": skipped}


def remind_renewals_manual(ids: list[int], actor: User | None) -> dict:
    """Manual renewal / overdue reminder sent from Monitoring > Renewals."""
    now = now_utc()
    today = local_today(now)
    reminded = []
    skipped = []

    for bia_id in ids:
        bia = db.session.get(BiancaAssessment, bia_id)
        if bia is None:
            skipped.append({"id": bia_id, "ref_no": None, "reason": "BIA not found."})
            continue
        if bia.status != "final":
            skipped.append(
                {
                    "id": bia.id,
                    "ref_no": bia.ref_no,
                    "group": bia.org_group,
                    "reason": "Only a final BIA can receive a renewal reminder.",
                }
            )
            continue

        f_date = monitoring._approved_date(bia) or today
        r_date = monitoring.renewal_due(bia) or monitoring._add_one_year(f_date)
        days_left = (r_date - today).days
        sender_name = escape((actor.display_name or actor.email) if actor else "BCM Administration")
        coord_emails = [
            e
            for e in (
                _coordinator_email(bia),
                *_alternate_emails(bia),
                organization.assigned_owner_email(bia),
            )
            if e
        ]
        if actor and actor.email and not coord_emails:
            coord_emails.append(actor.email)

        if days_left < 0:
            subject = f"Overdue BIA annual review ({-days_left} days overdue): {_title(bia)}"
            line = (
                f"{sender_name} sent a manual reminder: the BIA of "
                f"<b>{escape(bia.org_group or 'this group')}</b> passed its annual renewal date "
                f"on <b>{r_date.isoformat()}</b> (<b>{-days_left} days overdue</b>)."
            )
        else:
            subject = f"BIA renewal due in {days_left} days: {_title(bia)}"
            line = (
                f"{sender_name} sent a manual reminder: the annual review of "
                f"<b>{escape(bia.org_group or 'this group')}</b> is due on "
                f"<b>{r_date.isoformat()}</b> ({days_left} days left)."
            )

        sent = _deliver(
            coord_emails,
            subject,
            _body(
                bia,
                [line, "Please generate or prepare the annual review in BIANCA."],
            ),
            related=bia,
        )
        bia.events.append(
            BiancaApprovalEvent(
                action="renewal_notice",
                actor_id=actor.id if actor else None,
                note="manual_notice",
                created_at=now,
            )
        )
        audit.record(
            "bianca.renewal_nudged",
            actor,
            target=bia,
            detail={
                "ref_no": bia.ref_no,
                "group": bia.org_group,
                "status": bia.status,
                "renewal_date": r_date.isoformat(),
                "days_left": days_left,
            },
        )
        reminded.append(
            {
                "id": bia.id,
                "ref_no": bia.ref_no,
                "group": bia.org_group or "—",
                "coordinator": bia.bcm_coordinator or "—",
                "sent": sent,
            }
        )

    db.session.commit()
    return {"reminded": reminded, "skipped": skipped}
