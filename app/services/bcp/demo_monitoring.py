"""Dummy data for BCP > Monitoring (`flask bcp seed-monitoring-demo --owner EMAIL`): one Group per
status of the Monitoring page, spread over three directorates, all coordinated by OWNER.

Draft: Waiting for Submission Task (a fresh draft, and a Group with no BCP yet), Need Revision,
In Revision, plus a draft that needs a sync. In Approval: Waiting for Approval (first step, and
second step after one approval), Escalated. Final: Full Approved (two), Expired (with the newer
final BCP of the same Group), Cancelled, Invalid. In Renewal: Due in 90, 60 and 30 days, Overdue.

The approval module isn't built yet, so the decisions (approved, rejected, final) are written
straight into `bcp_signoffs` and `bcp_events`, the way that module is expected to keep them. The
final BIAs are written straight into the BIA tables, as demo.py does. Every BIA here starts with
DEMO_PREFIX, separate from demo.py's, so `reset()` only removes this data.

With `--remind-to EMAIL` (`seed(..., remind_to=user)`) it is also a reminder test for that one
address: `flask bcp run-reminders --ignore-window` then emails it, and nobody else.
- Reminder Test - Approval: its step's signer (and the BCP's coordinator) is that user, waiting
  just past the first reminder of the reminder rules, before the escalation.
- Reminder Test - Renewal: a final BCP coordinated by that user, its BIA due for renewal within
  the smallest renewal-notice threshold.
- Every other BCP in approval here waits on that user too, so no real colleague who happens to
  be picked as a signer is reminded. The escalated and overdue Groups of the demo count as already
  notified: their emails copy BCM (everyone with bcp.approval.manage), who aren't the tester.
- `with_escalation`: Reminder Test - Escalation, waiting past the escalation, and the demo's
  escalated and overdue Groups send as well. Those emails also go to BCM and the extra addresses
  of the rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ...extensions import db
from ...models import BcpEvent, BcpPlan, BiancaAssessment, BiancaFunction, BiancaItDependency, User
from ..admin import mail, rbac
from ..auth import users
from ..bianca import renewal as bia_renewal
from ..scca.workdays import local_today, now_utc, working_days_between
from . import attachments, config, demo, monitoring, plans, submit
from . import settings as bcp_settings

DEMO_PREFIX = "BIA-DMON-"

OPS = ("Operations, Technology, Analytics & AI", "Central Operations")
RETAIL = ("Retail Banking", "Branch Network")
WHOLESALE = ("Wholesale Banking", "Transaction Banking")
FINANCE = ("Finance", "Financial Control")
RISK = ("Risk Management", "Operational Risk")

FUNCTIONS = {
    "critical": [
        ("Proses transaksi utama", "2 hours", [("Core Banking (SIBS)", "2-4 hrs")]),
        ("Verifikasi dan otorisasi", "4 hours", [("Workflow System", "4-8 hrs")]),
        ("Laporan harian", "1 day", []),
    ],
    "renewal": [
        ("Proses transaksi utama", "1 hour", [("Core Banking (SIBS)", "2-4 hrs")]),
        ("Verifikasi dan otorisasi", "4 hours", [("Workflow System", "4-8 hrs")]),
        ("Rekonsiliasi harian", "4 hours", [("Smartstream TLM", "4-8 hrs")]),
    ],
}


def _bia(owner: User, org: tuple[str, str], group: str, number: int, at: datetime, kind="critical"):
    bia = BiancaAssessment(
        ref_no=f"{DEMO_PREFIX}{number:04d}",
        directorate=org[0],
        sub_directorate=org[1],
        org_group=group,
        group_description=f"Unit {group} (data dummy BCP Monitoring).",
        status="final",
        finalised_at=at,
        bcm_coordinator_id=owner.id,
        created_by_id=owner.id,
    )
    for seq, (name, mtd, apps) in enumerate(FUNCTIONS[kind], 1):
        fn = BiancaFunction(seq=seq, name=name, expected_mtd=mtd, category=demo._category(mtd))
        for slot, (app, rto) in enumerate(apps, 1):
            fn.it_dependencies.append(
                BiancaItDependency(seq=slot, application_name=app, is_other=True, rto=rto)
            )
        bia.functions.append(fn)
    db.session.add(bia)
    db.session.commit()
    return bia


def demo_bias() -> list[BiancaAssessment]:
    return list(
        db.session.scalars(
            db.select(BiancaAssessment).where(BiancaAssessment.ref_no.startswith(DEMO_PREFIX))
        )
    )


def reset() -> int:
    """Remove this dummy data (its BCPs, then its BIAs). Returns how many BCPs went."""
    bias = demo_bias()
    ids = [bia.id for bia in bias]
    removed = 0
    if ids:
        found = db.select(BcpPlan).where(BcpPlan.bia_assessment_id.in_(ids))
        for plan in db.session.scalars(found):
            db.session.delete(plan)
            removed += 1
        db.session.flush()
    for bia in bias:
        db.session.delete(bia)
    db.session.commit()
    return removed


# --- Steps of a BCP's life, back-dated ---------------------------------------------------------


def _event(plan: BcpPlan, action: str, at: datetime, actor: int | None, **detail) -> None:
    plan.events.append(
        BcpEvent(action=action, actor_id=actor, detail=detail or None, created_at=at)
    )


def _complete(plan: BcpPlan, owner: User) -> BcpPlan:
    plan = demo._fill(plan, owner, complete=True)
    attachments.store(plan, f"Lampiran BCP {plan.org_group}.pdf", demo._appendix_pdf(plan), owner)
    return plan


def _submitted(plan: BcpPlan, owner: User, at: datetime) -> BcpPlan:
    """Complete and submit the BCP, as if on `at` (its earlier history spread over 5 days)."""
    plan = submit.submit(_complete(plan, owner), plan.revision, owner)
    demo._backdate(plan, at - timedelta(days=5), at)
    return plan


def _signing(plan: BcpPlan) -> list:
    return [s for s in plan.signoffs if s.status is not None]


def _approve(plan: BcpPlan, upto: int, start: datetime, gap_days: int = 2) -> datetime:
    """Approve the first `upto` signing steps, `gap_days` apart from `start`; the next step (if
    any) becomes pending. Returns when the last approval happened."""
    steps = _signing(plan)
    moment = start
    for index, step in enumerate(steps):
        if index < upto:
            step.pending_since = moment
            moment = moment + timedelta(days=gap_days)
            step.status, step.decided_at = "approved", moment
            _event(plan, "approved", moment, step.user_id, step=step.title)
        elif index == upto:
            step.status, step.pending_since = "pending", moment
            plan.pending_step = step.step_code
        else:
            step.status, step.pending_since = "pending", None
    return moment


def _final(plan: BcpPlan, owner: User, final_at: datetime) -> BcpPlan:
    """Submitted, every step approved, final on `final_at`."""
    steps = len(_signing(plan)) or 1
    submitted_at = final_at - timedelta(days=2 * steps + 1)
    plan = _submitted(plan, owner, submitted_at)
    _approve(plan, len(_signing(plan)), submitted_at)
    plan.status, plan.pending_step, plan.finalised_at = "final", None, final_at
    _event(plan, "finalised", final_at, None)
    plan.updated_at = final_at
    db.session.commit()
    return plan


def _rejected(plan: BcpPlan, owner: User, rejected_at: datetime, *, revised: bool) -> BcpPlan:
    """Submitted, sent back at the first step on `rejected_at`; `revised`: edited since."""
    plan = _submitted(plan, owner, rejected_at - timedelta(days=3))
    step = _signing(plan)[0]
    step.status, step.decided_at = "rejected", rejected_at
    step.note = "Lengkapi prosedur Kondisi 1 dan kontak darurat."
    plan.status, plan.pending_step, plan.revision = "draft", None, plan.revision + 1
    _event(plan, "rejected", rejected_at, step.user_id, step=step.title, note=step.note)
    plan.updated_at = rejected_at
    if revised:
        saved_at = rejected_at + timedelta(days=1)
        _event(plan, "saved", saved_at, owner.id, tab="summary")
        plan.updated_at = saved_at
    db.session.commit()
    return plan


# --- The Groups ----------------------------------------------------------------------------------


def seed(
    owner: User,
    remind_to: User | None = None,
    with_escalation: bool = False,
    many: bool = False,
) -> list[str]:
    """Create one Group per Monitoring status; `many`: several per status over five directorates,
    with the cases around them (see `_many`). Returns one line per Group."""
    if demo_bias():
        raise ValueError("The dummy data is already there. Run with --reset to make it again.")
    codes = rbac.permission_codes(owner)
    if "bcp.access" not in codes or "bcp.create" not in codes:
        raise ValueError(
            "The owner needs bcp.access and bcp.create (the bcm_user or administrator role)."
        )
    others = db.session.scalar(
        db.select(db.func.count(User.id)).where(User.is_active.is_(True), User.id != owner.id)
    )
    if not others:
        raise ValueError(
            "The sign-off steps need signers other than the owner: add or activate another user."
        )
    config.seed()
    db.session.commit()
    now = now_utc().replace(microsecond=0)
    ago = lambda days: now - timedelta(days=days)  # noqa: E731
    lines: list[str] = []
    number = 0

    def plan_for(org, group, bia_days_ago, kind="critical") -> BcpPlan:
        nonlocal number
        number += 1
        bia = _bia(owner, org, group, number, ago(bia_days_ago), kind)
        return plans.create(bia.id, owner)

    def line(plan: BcpPlan, text: str) -> None:
        lines.append(f"{plan.org_group}: {plan.ref_no} {text}")

    # Draft
    number += 1
    bia = _bia(owner, RETAIL, "Branch Service Jakarta", number, ago(3))
    lines.append(f"Branch Service Jakarta: {bia.ref_no} final, no BCP yet (Waiting for Submission)")

    plan = plan_for(RETAIL, "Branch Service Surabaya", 10)
    demo._backdate(plan, ago(9), ago(2))
    line(plan, "draft (Waiting for Submission Task)")

    line(
        _rejected(plan_for(OPS, "Clearing Operations", 25), owner, ago(2), revised=False),
        "rejected 2 days ago (Need Revision)",
    )
    line(
        _rejected(plan_for(OPS, "Custody Operations", 30), owner, ago(6), revised=True),
        "rejected, edited since (In Revision)",
    )

    plan = plan_for(WHOLESALE, "Trade Services", 40)
    demo._backdate(plan, ago(39), ago(20))
    number += 1
    _bia(owner, WHOLESALE, "Trade Services", number, ago(1), "renewal")
    line(plan, "draft behind a newer final BIA (Needs sync)")

    # In Approval
    plan = _submitted(plan_for(OPS, "Settlement Operations", 8), owner, ago(1))
    line(plan, "in approval, first step (Waiting for Approval)")

    plan = _submitted(plan_for(WHOLESALE, "Cash Management", 15), owner, ago(8))
    _approve(plan, 1, ago(8), gap_days=3)
    db.session.commit()
    line(plan, "in approval, second step (Waiting for Approval)")

    plan = _submitted(plan_for(RETAIL, "Contact Center", 30), owner, ago(20))
    for step in _signing(plan):
        if step.step_code == plan.pending_step:
            step.pending_since = ago(18)
    db.session.commit()
    line(plan, "in approval for 18 days (Escalated)")

    # Final
    line(
        _final(plan_for(OPS, "Payment Hub", 70), owner, ago(60)),
        "final 2 months ago (Full Approved)",
    )
    line(
        _final(plan_for(RETAIL, "Consumer Loan Operations", 160), owner, ago(150)),
        "final 5 months ago (Full Approved)",
    )

    old = _final(plan_for(WHOLESALE, "Treasury Services", 420), owner, ago(400))
    old.status = "superseded"
    _event(old, "superseded", ago(30), None)
    db.session.commit()
    line(old, "superseded (Expired)")
    number += 1
    bia = _bia(owner, WHOLESALE, "Treasury Services", number, ago(45))
    newer = _final(plans.create(bia.id, owner), owner, ago(30))
    newer.renewal_of_id, newer.doc_version = old.id, old.doc_version + 1
    db.session.commit()
    line(newer, f"final 1 month ago, renews {old.ref_no} (Full Approved)")

    plan = plan_for(OPS, "Archive Management", 50)
    plan.status = "cancelled"
    _event(plan, "cancelled", ago(10), owner.id)
    db.session.commit()
    line(plan, "cancelled (Cancelled)")

    plan = plan_for(RETAIL, "Branch Service Medan", 60)
    reason = "Organization change: Branch Service Medan merged into Branch Service Sumatera."
    plan.status, plan.invalid_reason, plan.revision = "invalid", reason, plan.revision + 1
    _event(plan, "invalidated", ago(5), None, reason=reason)
    db.session.commit()
    line(plan, "invalid (Invalid)")

    # In Renewal: reviewed 12 months after final.
    for group, org, final_days_ago, label in (
        ("Wealth Operations", RETAIL, 290, "Due in 90 days"),
        ("Fund Transfer Operations", OPS, 315, "Due in 60 days"),
        ("Supply Chain Financing", WHOLESALE, 350, "Due in 30 days"),
        ("ATM Operations", RETAIL, 380, "Overdue"),
    ):
        plan = _final(plan_for(org, group, final_days_ago + 10), owner, ago(final_days_ago))
        line(plan, f"final {final_days_ago} days ago ({label})")
    if many:
        lines += _many(owner, now, number)
        number = len(demo_bias())
    if remind_to is not None:
        lines += _reminder_test(owner, remind_to, now, number, with_escalation)
    return lines


# --- Many Groups (the default of the command; --few: one per status) ----------------------------


def _many(owner: User, now: datetime, number: int) -> list[str]:
    """Several Groups per status, over five directorates, and the cases around them: drafts of
    different ages, Groups still without a BCP, approvals at the first to the last step with
    reminders already sent, escalations already sent, final BCPs of every age (the per-month
    chart), a final BCP behind a renewed BIA, more expired / cancelled / invalid ones, and the
    review buckets with notices already sent."""
    ago = lambda days: now - timedelta(days=days)  # noqa: E731
    lines: list[str] = []

    def plan_for(org, group, bia_days_ago, kind="critical") -> BcpPlan:
        nonlocal number
        number += 1
        bia = _bia(owner, org, group, number, ago(bia_days_ago), kind)
        return plans.create(bia.id, owner)

    def line(plan: BcpPlan, text: str) -> None:
        lines.append(f"{plan.org_group}: {plan.ref_no} {text}")

    def waiting_since(plan: BcpPlan, days: int) -> None:
        for step in _signing(plan):
            if step.step_code == plan.pending_step:
                step.pending_since = _working_days_before(now, days)

    # Draft: no BCP yet, fresh and old drafts, sent back
    for org, group, days in (
        (FINANCE, "General Ledger", 2),
        (RISK, "Fraud Monitoring", 12),
        (OPS, "IT Service Desk", 25),
    ):
        number += 1
        bia = _bia(owner, org, group, number, ago(days))
        lines.append(
            f"{group}: {bia.ref_no} final {days} days ago, no BCP yet (Waiting for Submission)"
        )
    for org, group, made, saved in (
        (FINANCE, "Tax Reporting", 5, 1),
        (RISK, "Credit Review", 45, 30),
        (WHOLESALE, "Corporate Lending Operations", 90, 60),
    ):
        plan = plan_for(org, group, made + 1)
        demo._backdate(plan, ago(made), ago(saved))
        line(plan, f"draft, last saved {saved} days ago (Waiting for Submission Task)")
    for org, group, days, revised in (
        (FINANCE, "Accounts Payable", 1, False),
        (RISK, "Market Risk Control", 9, False),
        (RETAIL, "Credit Card Operations", 4, True),
        (WHOLESALE, "Trade Finance Operations", 15, True),
    ):
        plan = _rejected(plan_for(org, group, days + 20), owner, ago(days), revised=revised)
        line(
            plan,
            f"rejected {days} days ago"
            + (", edited since (In Revision)" if revised else " (Need Revision)"),
        )

    # In Approval: first to last step, waiting 1 to 6 working days, some reminded already
    for org, group, approved, wait, reminded in (
        (FINANCE, "Budget Control", 0, 1, 0),
        (RISK, "Compliance Monitoring", 1, 2, 0),
        (RETAIL, "Mortgage Operations", 2, 4, 1),
        (OPS, "Network Operations", 1, 5, 2),
        (WHOLESALE, "Securities Services", 3, 6, 2),
    ):
        plan = _submitted(plan_for(org, group, 30), owner, ago(20))
        approved = min(approved, max(len(_signing(plan)) - 1, 0))
        _approve(plan, approved, ago(20), gap_days=2)
        waiting_since(plan, wait)
        for n in range(reminded):
            _event(plan, "reminded", ago(n + 1), None, step=plan.pending_step, sent=True)
        db.session.commit()
        line(
            plan,
            f"step {approved + 1}, waiting {wait} working days, {reminded} reminders"
            " (Waiting for Approval)",
        )
    for org, group, wait in (
        (FINANCE, "Payroll Processing", 9),
        (RISK, "Business Continuity Testing", 16),
    ):
        plan = _submitted(plan_for(org, group, 40), owner, ago(30))
        waiting_since(plan, wait)
        _event(plan, "reminded", ago(8), None, step=plan.pending_step, sent=True)
        _event(plan, "escalated", ago(3), None, step=plan.pending_step)
        db.session.commit()
        line(plan, f"waiting {wait} working days, escalated (Escalated)")

    # Final: every age, for the per-month chart; one behind a renewed BIA
    for org, group, days in (
        (FINANCE, "Financial Reporting", 12),
        (RISK, "Operational Risk Management", 40),
        (RETAIL, "Priority Banking", 75),
        (OPS, "Data Center Operations", 110),
        (WHOLESALE, "Cash Pooling", 140),
        (FINANCE, "Fixed Assets", 180),
        (RISK, "Anti Money Laundering", 210),
        (RETAIL, "Digital Banking Support", 240),
    ):
        line(
            _final(plan_for(org, group, days + 10), owner, ago(days)),
            f"final {days} days ago (Full Approved)",
        )
    plan = _final(plan_for(OPS, "Card Production", 100), owner, ago(90))
    number += 1
    _bia(owner, OPS, "Card Production", number, ago(5), "renewal")
    line(plan, "final, its Group has a newer final BIA (Needs sync)")

    # More expired, cancelled and invalid ones
    old = _final(plan_for(FINANCE, "Management Accounting", 430), owner, ago(410))
    old.status = "superseded"
    _event(old, "superseded", ago(20), None)
    db.session.commit()
    line(old, "superseded (Expired)")
    number += 1
    bia = _bia(owner, FINANCE, "Management Accounting", number, ago(30))
    newer = _final(plans.create(bia.id, owner), owner, ago(20))
    newer.renewal_of_id, newer.doc_version = old.id, old.doc_version + 1
    db.session.commit()
    line(newer, f"final, renews {old.ref_no} (Full Approved)")
    plan = plan_for(RISK, "Model Validation", 35)
    plan.status = "cancelled"
    _event(plan, "cancelled", ago(4), owner.id)
    db.session.commit()
    line(plan, "cancelled (Cancelled)")
    plan = plan_for(WHOLESALE, "Global Markets Operations", 70)
    reason = "Organization change: Global Markets Operations renamed Markets Operations."
    plan.status, plan.invalid_reason, plan.revision = "invalid", reason, plan.revision + 1
    _event(plan, "invalidated", ago(2), None, reason=reason)
    db.session.commit()
    line(plan, "invalid (Invalid)")

    # In Renewal: due = the BIA's final date + 12 months; some notified already
    for org, group, bia_age, label, noticed in (
        (FINANCE, "Treasury Accounting", 280, "Due in 90 days", False),
        (RISK, "Information Security", 290, "Due in 90 days", True),
        (OPS, "Print Center", 320, "Due in 60 days", False),
        (RETAIL, "Remittance Operations", 330, "Due in 60 days", True),
        (WHOLESALE, "Escrow Services", 345, "Due in 30 days", True),
        (FINANCE, "Regulatory Reporting", 355, "Due in 30 days", False),
        (RISK, "Credit Risk Analytics", 362, "Due in 30 days", True),
        (OPS, "Mailroom Services", 372, "Overdue", True),
        (RETAIL, "Safe Deposit Box", 400, "Overdue", True),
        (WHOLESALE, "Bank Guarantee", 450, "Overdue", False),
    ):
        plan = _final(plan_for(org, group, bia_age), owner, ago(bia_age - 10))
        if noticed:
            _event(plan, "renewal_notice", ago(3), None, kind="due")
            db.session.commit()
        line(plan, f"its BIA final {bia_age} days ago ({label})")
    return lines


# --- The reminder test (--remind-to) ------------------------------------------------------------


def reminder_target(email: str) -> User:
    """The account the reminder test writes to: the active user with this email, made when there
    is none (without a password: it can't sign in, it only receives)."""
    address = (email or "").strip().lower()
    if "@" not in address or mail.is_dummy_address(address):
        raise ValueError(
            f"{email} can't receive email: give a real address (example.co.id, .test and the "
            "like are never sent)."
        )
    user = db.session.scalar(db.select(User).where(db.func.lower(User.email) == address))
    user = user or users.get_by_username(address)
    if user is None:
        user = User(
            username=users.normalize(address),
            email=address,
            display_name=f"{address.split('@')[0]} (reminder test)",
            must_change_password=True,
        )
        db.session.add(user)
        db.session.commit()
    if not user.is_active:
        raise ValueError(f"The account of {address} is inactive: activate it first.")
    return user


def _working_days_before(now: datetime, days: int) -> datetime:
    """The moment `days` working days before `now` (Monitoring and the reminders count so)."""
    moment = now
    while working_days_between(moment, now) < days:
        moment -= timedelta(days=1)
    return moment


def _wait_on(plan: BcpPlan, user: User, since: datetime) -> None:
    """The BCP's current step waits on `user` since `since`."""
    step = monitoring.pending_signoff(plan)
    step.user_id, step.name, step.position = user.id, user.display_name or user.email, "Tester"
    step.pending_since = since


def _coordinated_by(plan: BcpPlan, user: User) -> None:
    plan.coordinator_id, plan.alternate_id = user.id, None


def _reminder_test(
    owner: User, target: User, now: datetime, number: int, with_escalation: bool
) -> list[str]:
    rules = bcp_settings.get()
    first, escalate = int(rules["reminder_after_days"]), int(rules["escalate_after_days"])
    lines = []

    # Every demo BCP in approval waits on the tester, so no colleague picked as a signer is
    # reminded. Unless asked, the demo's escalation and overdue notice count as already sent:
    # their emails copy BCM.
    demo_ids = [bia.id for bia in demo_bias()]
    for plan in db.session.scalars(
        db.select(BcpPlan).where(BcpPlan.bia_assessment_id.in_(demo_ids))
    ):
        step = monitoring.pending_signoff(plan)
        if step is not None:
            since = step.pending_since or plan.submitted_at
            _wait_on(plan, target, since)
            past = working_days_between(since, now) >= escalate
            if past and not with_escalation:
                _event(plan, "escalated", now, None, step=step.step_code, seeded=True)
        due = monitoring.due_date(plan)
        if due is not None and due < local_today(now) and not with_escalation:
            _event(plan, "renewal_notice", now, None, kind="overdue", seeded=True)
    db.session.commit()

    def group(name: str, bia_at: datetime) -> BcpPlan:
        nonlocal number
        number += 1
        bia = _bia(owner, OPS, name, number, bia_at)
        return plans.create(bia.id, owner)

    # 1. A reminder to the signer: past the first reminder, before the escalation.
    # At the first reminder. (When the rules escalate on that same day, it escalates too.)
    wait = first
    plan = _submitted(group("Reminder Test - Approval", now - timedelta(days=40)), owner, now)
    _wait_on(plan, target, _working_days_before(now, wait))
    _coordinated_by(plan, target)
    db.session.commit()
    lines.append(
        f"Reminder Test - Approval: {plan.ref_no} waits {wait} working days on {target.email} "
        "(approval reminder)"
    )

    # 2. A review notice to the coordinator: its BIA due within the smallest threshold.
    days_left = max(0, min(int(d) for d in rules["renewal_notice_days"]) - 2)
    number += 1
    bia = _bia(owner, OPS, "Reminder Test - Renewal", number, now)
    due = local_today(now) + timedelta(days=days_left)
    made = bia_renewal.add_months(due, -bia_renewal.review_months(bia))
    bia.finalised_at = datetime(made.year, made.month, made.day, 2, 0)
    db.session.commit()
    plan = _final(plans.create(bia.id, owner), owner, bia.finalised_at + timedelta(days=15))
    _coordinated_by(plan, target)
    db.session.commit()
    lines.append(
        f"Reminder Test - Renewal: {plan.ref_no} due for review in {days_left} days, "
        f"coordinated by {target.email} (review notice)"
    )

    # 3. Asked for: an escalation (to BCM and the extra addresses too) and a reminder.
    if with_escalation:
        plan = _submitted(group("Reminder Test - Escalation", now - timedelta(days=60)), owner, now)
        _wait_on(plan, target, _working_days_before(now, escalate + 1))
        _coordinated_by(plan, target)
        db.session.commit()
        lines.append(
            f"Reminder Test - Escalation: {plan.ref_no} waits {escalate + 1} working days "
            f"(escalation to BCM and {target.email}, and a reminder)"
        )
    return lines
