"""Demo applications and SCCAs for every case in Manage, Approval and Monitoring
(`flask scca seed-demo`). Never in production.

Everything it makes is marked: application codes start with DEMO-, users are demo.*@example.com.
`reset()` removes exactly that. Dates are relative to the day it runs, so the renewal buckets
and the waiting times stay right:

- Manage (drafts the signer contributes to): M1 a half-filled new application, M2 a complete
  annual review with gaps, M3 a system change returned by Enterprise Architecture.
- Approval: the signer's inbox (A1 at step 1, A2 at the BCM reviewer step and escalated),
  Coming up (A3, the signer signs step 6), the BCM board (A4, reminder due, one step
  reassigned), and the signer's history (F4 approved steps, F5 approved on their behalf, A4
  reassigned away from them).
- Monitoring: renewals overdue (F1), due in 30 days (F2) and in 31-90 days (F3), not due (F4,
  F5), an older final (F6), and sign-off times over the last months for the bottleneck chart.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Application,
    AuditEvent,
    Role,
    SccaApprovalEvent,
    SccaAssessment,
    User,
)
from ...schemas.scca.assessment import (
    AnswerIn,
    AssessmentCreate,
    AssessmentUpdate,
    InterdependencyIn,
    RecoveryValueIn,
    SignoffIn,
)
from ..admin import rbac
from ..auth import users as user_service
from . import approval, assessments, notifications
from . import config as scca_config
from . import signers as signer_rules
from .assessments import _add_months
from .calculator import calculate
from .formula import active_version, load_config
from .workdays import local, local_today, now_utc

PREFIX = "DEMO-"
EMAIL_DOMAIN = "example.com"
EVIDENCE = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"

# key, display name, job title, department, role
USERS = (
    ("assessor", "Dian Assessor (demo)", "SCCA Assessor", "IT Governance", "bcm_user"),
    ("owner", "Oktavia Owner (demo)", "Business Owner", "Retail Banking", "bcm_user"),
    ("itpic", "Irfan IT PIC (demo)", "Application Support Head", "IT Application", "bcm_user"),
    ("ea", "Eka Architect (demo)", "Enterprise Architect", "IT Architecture", "bcm_user"),
    (
        "slm",
        "Sari Service Level (demo)",
        "Service Level Manager",
        "IT Service Management",
        "bcm_user",
    ),
    ("bcm", "Bima BCM (demo)", "BCM Analyst", "Business Continuity", "bcm_admin"),
)
# Who signs each step unless a case says otherwise.
DEFAULT_SIGNERS = {
    "system_user_lead": "owner",
    "it_support_pic": "itpic",
    "bcm_reviewer": "bcm",
    "enterprise_architecture": "ea",
    "service_level_mgmt": "slm",
    "app_owner_d2": "owner",
    "app_owner_d1": "owner",
    "it_support_approval": "itpic",
    "bcm_acknowledgement": "bcm",
}
# Working days each step takes on the demo timeline: Enterprise Architecture is the slow one.
STEP_DAYS = {
    "system_user_lead": 1.5,
    "it_support_pic": 1.0,
    "bcm_reviewer": 2.0,
    "enterprise_architecture": 6.0,
    "service_level_mgmt": 1.5,
    "app_owner_d2": 1.0,
    "app_owner_d1": 1.0,
    "it_support_approval": 2.0,
    "bcm_acknowledgement": 0.5,
}

# code, name, category, RTO (hours), RPO, active: rows BCM keeps in Administration > Applications.
MASTER = (
    ("CBS", "Core Banking System", "Critical", "2", "LST", True),
    ("LOS", "Loan Origination", "Very Important", "8", "LDB", True),
    ("TRS", "Treasury", "Important", "12", "LDB", True),
    ("RPT", "Regulatory Reporting", "Important", "24", "LDB", True),
    ("CRM", "Customer CRM", "Necessary", "48", "LDB", True),
    ("PAY", "Payment Gateway", "Very Important", "4", "LST", True),
    ("HRIS", "HR Information System", "Necessary", "48", "LDB", True),
    ("LEGACY", "Legacy Teller", "Other", "NA", "NA", False),
)

# Final characteristics by category: availability, MTD, RTO, RPO, HA, DR capacity (final list).
CHARACTERISTICS = {
    "Critical": ("99.9", "2", "2", "LST", "Active - Active", "100%"),
    "Very Important": ("99.5", "4", "4", "LST", "Active - Passive", "100%"),
    "Important": ("99", "12", "12", "LDB", "Active - Passive", "50% - 50%"),
    "Necessary": ("98", "48", "48", "LDB", "No", "50% - 50%"),
    "Other": ("95", "72", "72", "NA", "No", "NA"),
}


class DemoError(Exception):
    pass


@dataclass
class Context:
    signer: User
    users: dict[str, User] = field(default_factory=dict)
    apps: dict[str, Application] = field(default_factory=dict)
    made: list[str] = field(default_factory=list)
    # Steps whose signer is fixed by BCM, so a case couldn't put its own signer there.
    kept_fixed: set[str] = field(default_factory=set)


def code(short: str) -> str:
    return f"{PREFIX}{short}"


def email(key: str) -> str:
    return f"demo.{key}@{EMAIL_DOMAIN}"


@contextmanager
def _quiet():
    """No emails while seeding: the demo is for looking at, not for notifying anyone."""
    original = notifications.send_mail
    notifications.send_mail = lambda *args, **kwargs: False
    try:
        yield
    finally:
        notifications.send_mail = original


# --- reset -------------------------------------------------------------------------------------


def demo_assessment_ids() -> list[int]:
    return list(
        db.session.scalars(
            db.select(SccaAssessment.id).where(SccaAssessment.application_code.like(f"{PREFIX}%"))
        )
    )


def reset() -> dict[str, int]:
    """Delete the demo SCCAs (with everything attached) and the DEMO- applications. The demo
    users stay, so their passwords keep working."""
    ids = demo_assessment_ids()
    removed = {"sccas": len(ids), "applications": 0}
    if ids:
        db.session.execute(
            db.delete(AuditEvent).where(
                AuditEvent.target_type == "scca_assessments", AuditEvent.target_id.in_(ids)
            )
        )
        db.session.execute(
            db.update(Application)
            .where(Application.final_assessment_id.in_(ids))
            .values(final_assessment_id=None)
        )
        db.session.execute(
            db.update(SccaAssessment).where(SccaAssessment.id.in_(ids)).values(renewal_of_id=None)
        )
        for row in db.session.scalars(db.select(SccaAssessment).where(SccaAssessment.id.in_(ids))):
            db.session.delete(row)
        db.session.flush()
    apps = list(
        db.session.scalars(
            db.select(Application).where(Application.application_code.like(f"{PREFIX}%"))
        )
    )
    for app in apps:
        db.session.execute(
            db.delete(AuditEvent).where(
                AuditEvent.target_type == "applications", AuditEvent.target_id == app.id
            )
        )
        db.session.delete(app)
    removed["applications"] = len(apps)
    db.session.commit()
    return removed


# --- users and applications ------------------------------------------------------------------


def _users(ctx: Context, password: str | None) -> None:
    roles = {role.code: role for role in db.session.scalars(db.select(Role))}
    for key, name, title, department, role_code in USERS:
        user = user_service.get_by_username(email(key))
        if user is None:
            user, _sent = user_service.create(
                {
                    "email": email(key),
                    "display_name": name,
                    "job_title": title,
                    "department": department,
                },
                [roles[role_code].id],
                None,
                password or user_service.temporary_password(),
            )
        elif password:
            try:
                user_service.set_password(user, password, temporary=False)
            except ValidationFailed:
                pass  # the same password as before: keep it
        if password:
            user.must_change_password = False
        user.is_active = True
        ctx.users[key] = user
    db.session.commit()


def _master(ctx: Context) -> None:
    for short, name, category, rto, rpo, active in MASTER:
        row = Application(
            application_code=code(short),
            application_name=name,
            category=category,
            rto_hours=rto,
            rpo=rpo,
            description=f"{name} (demo data).",
            is_active=active,
        )
        db.session.add(row)
        ctx.apps[short] = row
    db.session.commit()


# --- building blocks ---------------------------------------------------------------------------


def _ratings_by_category(version) -> dict[str, dict[str, int]]:
    """A set of ratings for each category: tried from simple patterns (each dimension rated
    the same), keeping the first that lands on each category."""
    config = load_config(version)
    dims = ("C", "I", "A", "P")

    def nearest(code_: str, rating: int) -> int:
        allowed = sorted(config.allowed_ratings.get(code_, {1, 2, 3, 4, 5}))
        return min(allowed, key=lambda value: (abs(value - rating), -value))

    found: dict[str, dict[str, int]] = {}
    levels = (5, 4, 3, 2, 1)
    for c in levels:
        for i in levels:
            for a in levels:
                for p in levels:
                    pick = dict(zip(dims, (c, i, a, p), strict=True))
                    ratings = {
                        code_: nearest(code_, pick[dim])
                        for dim in dims
                        for code_ in config.questions[dim]
                    }
                    result = calculate(config, ratings)
                    if result is not None and result.category not in found:
                        found[result.category] = ratings
                    if len(found) == 5:
                        return found
    return found


def _answers(ratings: dict[str, int], only: int | None = None) -> list[AnswerIn]:
    items = [
        AnswerIn(code=code_, rating=rating, justification=f"Demo: rated {rating} for {code_}.")
        for code_, rating in ratings.items()
    ]
    return items[:only] if only is not None else items


def _recovery(category: str, *, it_rto: str | None = None, partial: bool = False):
    sla, mtd, rto, rpo, ha, dr = CHARACTERISTICS[category]
    percent = "100" if dr == "100%" else "50" if dr.startswith("50") else "0"
    rows = [
        RecoveryValueIn(
            kind="current_it",
            availability_sla=sla,
            rto=it_rto or rto,
            rpo=rpo,
            ha=ha if ha != "No" else "Yes (Prod)",
            dr_capacity=percent,
            instance_type="Different",
        )
    ]
    if partial:
        return rows
    rows += [
        RecoveryValueIn(
            kind="business", availability_sla=sla, mtd=mtd, rto=rto, rpo=rpo, dr_capacity=percent
        ),
        RecoveryValueIn(kind="regulatory", mtd="NA", rto="NA", rpo="NA"),
        RecoveryValueIn(
            kind="cimbn_standard",
            availability_sla=sla,
            rto=rto,
            rpo=rpo,
            ha=ha if ha != "No" else "Yes (Prod)",
            dr_capacity=percent,
            dr_type="Hot DR" if category in {"Critical", "Very Important"} else "Warm DR",
        ),
        RecoveryValueIn(
            kind="final", availability_sla=sla, mtd=mtd, rto=rto, rpo=rpo, ha=ha, dr_capacity=dr
        ),
    ]
    return rows


def _link(ctx: Context, direction: str, short: str, **values) -> InterdependencyIn:
    """An upstream/downstream row filled like the form does: from the application's master."""
    app = ctx.apps[short]
    row = {
        "direction": direction,
        "application_id": app.id,
        "criticality_category": app.category or "Important",
        "rto": app.rto_hours if app.rto_hours not in (None, "NA") else "24",
        "rpo": app.rpo or "LDB",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "Partial",
        "workaround": "Manual processing at the branch until it is back.",
    }
    row.update(values)
    return InterdependencyIn(**row)


def _header(
    ctx: Context,
    reason: str,
    assessed: date,
    *,
    short: str | None = None,
    name: str | None = None,
    due: date | None = None,
) -> dict:
    values = {
        "assessment_reason": reason,
        "assessment_date": assessed,
        "due_date": due,
        "application_owner": ctx.users["owner"].display_name,
        "it_support": ctx.users["itpic"].display_name,
        "business_stakeholders": "Retail Banking, Operations",
        "country": "Indonesia",
        "vendor_name": "Demo Vendor",
        "deployment_model": "On-premise",
        "customer_facing": True,
        "business_days": "Mon-Fri",
        "business_hours": "08-18",
    }
    if short in ctx.apps and reason != "new_application":
        values["application_id"] = ctx.apps[short].id
        values["application_name"] = ctx.apps[short].application_name
    else:
        values["application_code"] = code(short)
        values["application_name"] = name
        values["application_description"] = f"{name} (demo data)."
    return values


def _perms(user: User) -> list[str]:
    return rbac.permission_codes(user)


def _create(ctx: Context, header: dict, **children) -> SccaAssessment:
    version = active_version()
    assessor = ctx.users["assessor"]
    data = AssessmentCreate(**header, **children)
    row = assessments.create(data, version, assessor)
    if row.application is not None and row.application.application_code.startswith(PREFIX):
        short = row.application.application_code.removeprefix(PREFIX)
        ctx.apps.setdefault(short, row.application)
    ctx.made.append(row.ref_no)
    return row


def _signers(ctx: Context, row: SccaAssessment, overrides: dict[str, str] | None = None) -> None:
    cfg = scca_config.for_assessment(row)
    picks = {**DEFAULT_SIGNERS, **(overrides or {})}
    current = {item.role: item.user_id for item in row.signoffs}
    items = []
    for step in cfg.steps:
        key = picks.get(step.code, "bcm")
        user = ctx.signer if key == "signer" else ctx.users[key]
        if step.signer_mode == "fixed":
            # Set by BCM (SCCA configuration > Sign-off steps): the SCCA keeps that signer.
            if current.get(step.code) != user.id:
                ctx.kept_fixed.add(step.title)
            items.append(SignoffIn(role=step.code, user_id=current.get(step.code)))
            continue
        items.append(SignoffIn(role=step.code, user_id=user.id))
    assessor = ctx.users["assessor"]
    assessments.update(row, AssessmentUpdate(signoffs=items), assessor, _perms(assessor))


def _contributor(ctx: Context, row: SccaAssessment) -> None:
    assessor = ctx.users["assessor"]
    assessments.update(
        row, AssessmentUpdate(contributor_id=ctx.signer.id), assessor, _perms(assessor)
    )


def _signer_of(row: SccaAssessment, role: str) -> User:
    return next(item.user for item in row.signoffs if item.role == role)


def _approve_until(ctx: Context, row: SccaAssessment, stop_before: str | None = None, **special):
    """Submit, then approve each step in order until `stop_before` (None: to final).
    `special` maps a step to "on_behalf" or ("reassign", user_key)."""
    assessor = ctx.users["assessor"]
    approval.submit(row, assessor, _perms(assessor))
    while row.status == "in_approval" and row.pending_role != stop_before:
        role = row.pending_role
        action = special.get(role)
        if isinstance(action, tuple) and action[0] == "reassign":
            approval.reassign(row, ctx.users["bcm"], ctx.users[action[1]].id, "Away on leave.")
        if action == "on_behalf":
            approval.approve_on_behalf(
                row,
                ctx.users["bcm"],
                "Approved by email, attached.",
                "approval-email.pdf",
                EVIDENCE,
            )
            continue
        approval.approve(row, _signer_of(row, role), "Checked, fine for the demo.")


# --- timeline ------------------------------------------------------------------------------------


def _add_working(moment: datetime, days: float) -> datetime:
    whole, fraction = int(days), days - int(days)
    for _ in range(whole):
        moment += timedelta(days=1)
        while local(moment).weekday() >= 5:
            moment += timedelta(days=1)
    moment += timedelta(hours=24 * fraction)
    while local(moment).weekday() >= 5:
        moment += timedelta(days=1)
    return moment


def _sub_working(moment: datetime, days: float) -> datetime:
    whole, fraction = int(days), days - int(days)
    for _ in range(whole):
        moment -= timedelta(days=1)
        while local(moment).weekday() >= 5:
            moment -= timedelta(days=1)
    moment -= timedelta(hours=24 * fraction)
    while local(moment).weekday() >= 5:
        moment -= timedelta(days=1)
    return moment


def _at_nine(day: date) -> datetime:
    """09:00 WIB on `day` (02:00 UTC), moved to the next weekday."""
    moment = datetime.combine(day, datetime.min.time()) + timedelta(hours=2)
    while local(moment).weekday() >= 5:
        moment += timedelta(days=1)
    return moment


def _retime(row: SccaAssessment, start: datetime, waiting: float | None = None) -> None:
    """Spread the SCCA's approval events from `start`: each step takes its STEP_DAYS. With
    `waiting`, the timeline is shifted so the current step has waited that many working days."""
    events = sorted(row.events, key=lambda event: event.id)
    if waiting is not None:
        spent = sum(
            STEP_DAYS.get(event.role, 1.0)
            for event in events
            if event.action in {"approved", "approved_on_behalf", "rejected"}
        )
        start = _sub_working(_sub_working(now_utc(), waiting), spent)
    moment = start
    step_started = start
    signoffs = {item.role: item for item in row.signoffs}
    for event in events:
        if event.action == "submitted":
            moment = step_started = start
            row.submitted_at = moment
        elif event.action in {"approved", "approved_on_behalf", "rejected"}:
            moment = _add_working(step_started, STEP_DAYS.get(event.role, 1.0))
            step_started = moment
            item = signoffs.get(event.role)
            if item is not None:
                item.decided_at = moment
        elif event.action in {"reassigned", "nudged"}:
            moment = _add_working(step_started, 0.3)
            if event.action == "nudged":
                item = signoffs.get(event.role)
                if item is not None:
                    item.last_reminded_at = moment
        elif event.action == "finalised":
            row.finalised_at = moment
        event.created_at = moment
    current = signoffs.get(row.pending_role) if row.pending_role else None
    if current is not None:
        current.pending_since = step_started
    row.created_at = start - timedelta(days=3)
    row.updated_at = moment
    for audit_row in db.session.scalars(
        db.select(AuditEvent).where(
            AuditEvent.target_type == "scca_assessments", AuditEvent.target_id == row.id
        )
    ):
        audit_row.created_at = min(audit_row.created_at or moment, moment)
    db.session.commit()


# --- the cases ---------------------------------------------------------------------------------


def seed(signer_email: str, password: str | None = None) -> dict:
    """Create the demo data. `signer_email` is the user who sees the Approval cases."""
    if (
        demo_assessment_ids()
        or db.session.scalars(
            db.select(Application).where(Application.application_code.like(f"{PREFIX}%"))
        ).first()
    ):
        raise DemoError("Demo data already exists. Run with --reset to make it again.")
    signer = user_service.get_by_username(signer_email)
    if signer is None:
        raise DemoError(f"No user {signer_email}. Pick a user who can sign in.")
    if "scca.access" not in rbac.permission_codes(signer):
        raise DemoError(f"{signer_email} has no SCCA access. Give them a role first.")
    version = active_version()
    if version is None:
        raise DemoError("No active SCCA configuration version.")
    _found, no_fixed = signer_rules.fixed_signers(scca_config.for_version(version))
    if no_fixed:
        raise DemoError(
            "These sign-off steps have a fixed signer but nobody who may sign is set: "
            + ", ".join(no_fixed)
            + ". Set them in SCCA configuration > Sign-off steps first."
        )

    ctx = Context(signer=signer)
    today = local_today()
    with _quiet():
        _users(ctx, password)
        _master(ctx)
        ratings = _ratings_by_category(version)
        missing = [name for name in CHARACTERISTICS if name not in ratings]
        if missing:
            raise DemoError("Couldn't find ratings for: " + ", ".join(missing))

        def final(header, category, start, links=(), signers=None, **special):
            row = _create(
                ctx,
                header,
                answers=_answers(ratings[category]),
                recovery_values=_recovery(category),
                interdependencies=list(links),
            )
            _signers(ctx, row, signers)
            _approve_until(ctx, row, **special)
            _retime(row, start)
            return row

        # F6, then F1: ATM, an older final and the overdue renewal of it.
        f6 = final(
            _header(
                ctx, "new_application", _add_months(today, -50), short="ATM", name="ATM Switching"
            ),
            "Very Important",
            _at_nine(_add_months(today, -50)),
            links=[_link(ctx, "upstream", "CBS", dependency="Full", workaround=None)],
        )
        f1 = final(
            _header(ctx, "annual_review", _add_months(today, -26), short="ATM"),
            "Very Important",
            _at_nine(_add_months(today, -26)),
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "downstream", "RPT", dependency="No", workaround=None),
            ],
        )
        f1.renewal_of = f6
        db.session.commit()

        # F2: LOS, a system change due in 12 days.
        f2 = final(
            _header(
                ctx,
                "system_change",
                _add_months(today, -5),
                short="LOS",
                due=today + timedelta(days=12),
            ),
            "Very Important",
            _at_nine(_add_months(today, -5)),
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "upstream", "CRM"),
                _link(ctx, "downstream", "RPT", dependency="No", workaround=None),
            ],
        )

        # F3: TRS, renewal in 60 days.
        assessed = _add_months(today + timedelta(days=60), -version.renewal_months)
        f3 = final(
            _header(ctx, "annual_review", assessed, short="TRS"),
            "Important",
            _at_nine(assessed),
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "downstream", "RPT"),
            ],
        )

        # F4: CBS, final 3 months ago; the signer signed steps 1, 3 and 9.
        f4 = final(
            _header(ctx, "annual_review", _add_months(today, -3), short="CBS"),
            "Critical",
            _at_nine(_add_months(today, -3)),
            links=[
                _link(ctx, "upstream", "PAY", dependency="Full", workaround=None),
                _link(ctx, "downstream", "LOS"),
                _link(ctx, "downstream", "TRS"),
                _link(ctx, "downstream", "RPT", dependency="No", workaround=None),
            ],
            signers={
                "system_user_lead": "signer",
                "bcm_reviewer": "signer",
                "bcm_acknowledgement": "signer",
            },
        )

        # F5: MOB, a new application final 5 months ago; its last step (the signer's) was
        # approved on their behalf.
        f5 = final(
            _header(
                ctx, "new_application", _add_months(today, -5), short="MOB", name="Mobile Banking"
            ),
            "Critical",
            _at_nine(_add_months(today, -5) + timedelta(days=7)),
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "upstream", "PAY", dependency="Full", workaround=None),
            ],
            signers={"bcm_acknowledgement": "signer"},
            bcm_acknowledgement="on_behalf",
        )

        def in_approval(header, category, waiting, stop_before, links=(), signers=None, **special):
            row = _create(
                ctx,
                header,
                answers=_answers(ratings[category]),
                recovery_values=_recovery(category),
                interdependencies=list(links),
            )
            _signers(ctx, row, signers)
            _approve_until(ctx, row, stop_before=stop_before, **special)
            _retime(row, now_utc(), waiting=waiting)
            return row

        # A1: CRM at step 1, the signer's, 1 working day.
        a1 = in_approval(
            _header(ctx, "annual_review", today - timedelta(days=5), short="CRM"),
            "Necessary",
            1.0,
            "system_user_lead",
            links=[_link(ctx, "upstream", "CBS", dependency="No", workaround=None)],
            signers={"system_user_lead": "signer"},
        )
        # A2: RPT at the BCM reviewer step, the signer's, 12 working days, nudged twice.
        a2 = in_approval(
            _header(ctx, "annual_review", today - timedelta(days=30), short="RPT"),
            "Important",
            12.0,
            "bcm_reviewer",
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "upstream", "TRS"),
            ],
            signers={"bcm_reviewer": "signer"},
        )
        approval.nudge(a2, ctx.users["bcm"])
        step = next(item for item in a2.signoffs if item.role == a2.pending_role)
        step.last_reminded_at = (step.last_reminded_at or now_utc()) - timedelta(days=2)
        db.session.commit()
        approval.nudge(a2, ctx.users["bcm"])
        _retime(a2, now_utc(), waiting=12.0)

        # A3: DMS, a new application at step 2; the signer signs step 6 (Coming up).
        a3 = in_approval(
            _header(
                ctx,
                "new_application",
                today - timedelta(days=10),
                short="DMS",
                name="Document Management",
            ),
            "Other",
            2.0,
            "it_support_pic",
            links=[_link(ctx, "upstream", "HRIS", dependency="No", workaround=None)],
            signers={"app_owner_d2": "signer"},
        )
        # A4: MOB system change at step 8, 5 working days; step 4 was the signer's and was
        # handed to Enterprise Architecture.
        a4 = in_approval(
            _header(
                ctx,
                "system_change",
                today - timedelta(days=20),
                short="MOB",
                due=_add_months(today, 12),
            ),
            "Critical",
            5.0,
            "it_support_approval",
            links=[
                _link(ctx, "upstream", "CBS", dependency="Full", workaround=None),
                _link(ctx, "upstream", "PAY", dependency="Full", workaround=None),
            ],
            signers={"enterprise_architecture": "signer"},
            enterprise_architecture=("reassign", "ea"),
        )

        # M1: WALLET, a new application, half filled.
        m1 = _create(
            ctx,
            _header(ctx, "new_application", today, short="WALLET", name="Digital Wallet"),
            answers=_answers(ratings["Very Important"], only=6),
            recovery_values=_recovery("Very Important", partial=True),
        )
        _contributor(ctx, m1)

        # M2: CBS annual review, complete, with gaps: an upstream application slower than
        # this one, IT RTO longer than the business RTO, and an A3 rating that doesn't follow
        # the interdependencies.
        m2 = _create(
            ctx,
            _header(ctx, "annual_review", today, short="CBS"),
            answers=_answers(ratings["Critical"]),
            recovery_values=_recovery("Critical", it_rto="4"),
            interdependencies=[
                _link(ctx, "upstream", "PAY", rto="24", dependency="Full", workaround=None),
                _link(ctx, "downstream", "LOS", dependency="Partial", workaround=None),
                _link(ctx, "downstream", "RPT", dependency="No", workaround=None),
            ],
        )
        _signers(ctx, m2)
        _contributor(ctx, m2)

        # M3: PAY system change, returned at Enterprise Architecture.
        m3 = _create(
            ctx,
            _header(
                ctx,
                "system_change",
                today - timedelta(days=15),
                short="PAY",
                due=_add_months(today, 18),
            ),
            answers=_answers(ratings["Very Important"]),
            recovery_values=_recovery("Very Important"),
            interdependencies=[_link(ctx, "upstream", "CBS", dependency="Full", workaround=None)],
        )
        _signers(ctx, m3)
        _contributor(ctx, m3)
        _approve_until(ctx, m3, stop_before="enterprise_architecture")
        approval.reject(
            m3,
            ctx.users["ea"],
            "The DR design changed: update the Recovery tab (HA and DR capacity) and resubmit.",
        )
        _retime(m3, _at_nine(today - timedelta(days=14)))

    cases = {
        "F6": f6, "F1": f1, "F2": f2, "F3": f3, "F4": f4, "F5": f5,
        "A1": a1, "A2": a2, "A3": a3, "A4": a4, "M1": m1, "M2": m2, "M3": m3,
    }  # fmt: skip
    return {
        "applications": len(ctx.apps),
        "sccas": {name: row.ref_no for name, row in cases.items()},
        "users": [user.email for user in ctx.users.values()],
        "fixed_steps": sorted(ctx.kept_fixed),
    }


def describe_events(row: SccaAssessment) -> list[str]:
    """For debugging a timeline: "submitted 2026-10-01 02:00", ..."""
    return [
        f"{event.action} {event.role or ''} {event.created_at:%Y-%m-%d %H:%M}"
        for event in db.session.scalars(
            db.select(SccaApprovalEvent)
            .filter_by(assessment_id=row.id)
            .order_by(SccaApprovalEvent.id)
        )
    ]
