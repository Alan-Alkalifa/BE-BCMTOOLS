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
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ...extensions import db
from ...models import BcpEvent, BcpPlan, BiancaAssessment, BiancaFunction, BiancaItDependency, User
from ..admin import rbac
from ..scca.workdays import now_utc
from . import attachments, config, demo, plans, submit

DEMO_PREFIX = "BIA-DMON-"

OPS = ("Operations, Technology, Analytics & AI", "Central Operations")
RETAIL = ("Retail Banking", "Branch Network")
WHOLESALE = ("Wholesale Banking", "Transaction Banking")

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


def seed(owner: User) -> list[str]:
    """Create one Group per Monitoring status. Returns one line per Group."""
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
    return lines
