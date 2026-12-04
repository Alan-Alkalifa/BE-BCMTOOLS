"""Demo applications and SCCAs for every case in Manage, Approval and Monitoring
(`flask scca seed-demo`). Never in production.

Everything it makes is marked: application codes start with DEMO-, users are demo.*@example.com,
window names and window exception notes end with "(demo)". `reset()` removes exactly that.
Dates are relative to the day it runs, so the renewal buckets and the waiting times stay right:

- Manage (drafts the signer contributes to): M1 a half-filled new application (in its window's
  grace days when the windows are on), M2 a complete annual review with gaps, M3 a system
  change returned by Enterprise Architecture.
- Approval: the signer's inbox (A1 at step 1, A2 at the BCM reviewer step and escalated),
  Coming up (A3, the signer signs step 6), the BCM board (A4, reminder due, one step
  reassigned), and the signer's history (F4 approved steps, F5 approved on their behalf, A4
  reassigned away from them).
- Monitoring: renewals overdue (F1), due in 30 days (F2) and in 31-90 days (F3), not due (F4,
  F5), an older final (F6), and sign-off times over the last months for the bottleneck chart.
- Directorate scope: two directorates, OTAAI (Operations, Technology, Analytics & AI) and CEBB
  (Consumer & Emerging Business Banking), each with a D-1 and a D-2 head (supervisor chain
  staff → D-2 → D-1). OTAAI has the assessor (D-4), the IT PIC (D-5) and a D-3; CEBB has the
  business owner (D-4). Each directorate has an overdue renewal, one due in 30 days and one in
  31-90 days, an Active final application free for a System change (KYC, PL), and an annual
  review its D-2 generated (G1 TRS, G2 MRT). The example D-3 rule opens OTAAI's overdue and
  due-in-30 Normal/Important applications for an Annual review (LOS).
- Assessment windows (W-cases): the active configuration version gets Annual review and New
  application "Windows only" and three windows marked "(demo)": an Annual review window open
  now (applications due within 90 days), a New application window that closed 3 days ago (its
  grace days still run: M1 and A3 started in it) and the next one. W1 is a New application draft
  from an earlier window, read-only now; W2 an Annual review started in the open window (CC);
  W3 an early Annual review under a BCM window exception (FX, not due by the cut-off); W4 a
  System change on an overdue application under an exception (SAV); W5 a New application not
  in the list yet, opened by an exception by code, whose planned go-live date has passed.
  Window exceptions also include a revoked and an ended one. `--no-windows` leaves the
  configuration as it is (no W-cases).
- Every Annual review and System change renews an earlier final SCCA (B-cases: the base finals,
  dated 2023-2025 so the 2026 numbers stay as before: SCCA-2026-0009 is CBS's early annual
  review). The history predates the access scope, so it is seeded as BCM would.
- No timestamp is in the future.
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
    SccaAccessRule,
    SccaApprovalEvent,
    SccaAssessment,
    SccaAssessmentWindow,
    SccaSignoff,
    SccaWindowException,
    SccaWindowNotice,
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
from . import approval, assessments, dr, notifications, renewals, windows
from . import config as scca_config
from . import signers as signer_rules
from .assessments import _add_months
from .calculator import calculate
from .formula import active_version, load_config
from .workdays import local, local_today, now_utc

PREFIX = "DEMO-"
TAG = "(demo)"  # ends the name of each demo window and the note of each demo exception
EMAIL_DOMAIN = "example.com"
EVIDENCE = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
# Where the demo users work (Graha CIMB Niaga, Jl. Jend. Sudirman Kav. 58): all of it, so the
# user search's City, Province and District filters have values.
HEAD_OFFICE = {
    "city": "Jakarta",
    "province": "DKI Jakarta",
    "district": "Kebayoran Baru",
    "office_location": "Graha Niaga",
}

OTAAI = "Operations, Technology, Analytics & AI"
CEBB = "Consumer & Emerging Business Banking"
# key, display name, Job Name, department, role, directorate, sub directorate, division,
# organization level, NIP, direct supervisor (key)
USERS = (
    ("d1_ot", "Darma Director OTAAI (demo)", "Director of Operations, Technology, Analytics & AI",
     "Directorate Office", "bcm_user", OTAAI, "Information Technology", "OTAAI Office", "D-1",
     "DEMO-1001", None),
    ("d2_ot", "Dewi Head OTAAI (demo)", "Head of IT Application", "IT Application", "bcm_user",
     OTAAI, "Information Technology", "IT Application", "D-2", "DEMO-1002", "d1_ot"),
    ("d3_ot", "Dodi Group Head OTAAI (demo)", "Head of IT Governance", "IT Governance",
     "bcm_user", OTAAI, "Information Technology", "IT Governance", "D-3", "DEMO-1003", "d2_ot"),
    ("assessor", "Dian Assessor (demo)", "SCCA Assessor", "IT Governance", "bcm_user", OTAAI,
     "Information Technology", "IT Governance", "D-4", "DEMO-1004", "d2_ot"),
    ("itpic", "Irfan IT PIC (demo)", "Application Support Officer", "IT Application",
     "bcm_user", OTAAI, "Information Technology", "IT Application", "D-5", "DEMO-1005", "d2_ot"),
    ("owner_ot", "Olivia Owner OTAAI (demo)", "Operations Business Owner", "Operations",
     "bcm_user", OTAAI, "Operations", "Operations Support", "D-4", "DEMO-1006", "d2_ot"),
    ("ea", "Eka Architect (demo)", "Enterprise Architect", "IT Architecture", "bcm_user", OTAAI,
     "Information Technology", "IT Architecture", "D-4", "DEMO-1007", "d2_ot"),
    ("slm", "Sari Service Level (demo)", "Service Level Manager", "IT Service Management",
     "bcm_user", OTAAI, "Information Technology", "IT Service Management", "D-4", "DEMO-1008",
     "d2_ot"),
    ("d1_ce", "Citra Director CEBB (demo)",
     "Director of Consumer & Emerging Business Banking", "Directorate Office", "bcm_user", CEBB,
     "Consumer Banking", "CEBB Office", "D-1", "DEMO-2001", None),
    ("d2_ce", "Candra Head CEBB (demo)", "Head of Retail Banking", "Retail Banking", "bcm_user",
     CEBB, "Consumer Banking", "Retail Banking", "D-2", "DEMO-2002", "d1_ce"),
    ("owner", "Oktavia Owner (demo)", "Business Owner", "Retail Banking", "bcm_user", CEBB,
     "Consumer Banking", "Retail Banking", "D-4", "DEMO-2003", "d2_ce"),
    ("lead_ce", "Lukas User Lead CEBB (demo)", "Retail Operations Lead", "Retail Operations",
     "bcm_user", CEBB, "Consumer Banking", "Retail Operations", "D-4", "DEMO-2004", "d2_ce"),
    ("itsup", "Indra IT Support (demo)", "Application Support Lead", "IT Application",
     "bcm_user", OTAAI, "Information Technology", "IT Application", "D-4", "DEMO-1009",
     "d2_ot"),
    ("bcm", "Bima BCM (demo)", "BCM Analyst", "Business Continuity", "bcm_admin",
     "Risk Management", "Enterprise Risk", "Business Continuity", "D-4", "DEMO-3001", None),
)  # fmt: skip
# Per directorate: the assessor (who is the application owner), the user lead (step 1), its
# D-2 and D-1 (the Application owner D-2 and D-1 steps). The contributor of every SCCA is the
# IT support ("itsup") unless a case says otherwise.
HEADS = {
    OTAAI: {"assessor": "assessor", "owner": "owner_ot", "d2": "d2_ot", "d1": "d1_ot"},
    CEBB: {"assessor": "owner", "owner": "lead_ce", "d2": "d2_ce", "d1": "d1_ce"},
}
APP_DIRECTORATE = {
    **dict.fromkeys(("CBS", "PAY", "LOS", "TRS", "RPT", "ATM", "MOB", "DMS", "WALLET"), OTAAI),
    **dict.fromkeys(("KYC", "HRIS", "LEGACY"), OTAAI),
    **dict.fromkeys(("CRM", "SAV", "CC", "MRT", "PL", "FX", "FAX"), CEBB),
    "QRIS": OTAAI,
}
NAMES = {
    "CBS": "Core Banking System",
    "PAY": "Payment Gateway",
    "LOS": "Loan Origination",
    "TRS": "Treasury",
    "RPT": "Regulatory Reporting",
    "CRM": "Customer CRM",
    "KYC": "e-KYC Onboarding",
    "SAV": "Savings Account",
    "CC": "Credit Card Platform",
    "MRT": "Mortgage Origination",
    "PL": "Personal Loan",
    "FX": "Foreign Exchange Dealing",
    "FAX": "eFax Gateway",
    "QRIS": "QRIS Merchant Hub",
    "PILOT": "Branch Pilot Kiosk",
}
D3_RULE = "D-3 overdue annual reviews (demo)"
# Who signs each step unless a case says otherwise.
# "owner", "d2" and "d1" are those of the application's directorate (HEADS).
DEFAULT_SIGNERS = {
    "system_user_lead": "owner",
    "it_support_pic": "itpic",
    "bcm_reviewer": "bcm",
    "enterprise_architecture": "ea",
    "service_level_mgmt": "slm",
    "app_owner_d2": "d2",
    "app_owner_d1": "d1",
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

# code, name, category, RTO (hours), RPO, active: rows BCM keeps in Administration > Applications
# without an SCCA. The other applications come from their first (base) final SCCA.
MASTER = (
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
    signer_profile: str = "kept"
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


def reset(all_sccas: bool = False) -> dict[str, int]:
    """Delete the demo SCCAs (with everything attached) and the DEMO- applications; with
    `all_sccas`, every SCCA in the database. The users stay, so their passwords keep working."""
    ids = (
        list(db.session.scalars(db.select(SccaAssessment.id)))
        if all_sccas
        else demo_assessment_ids()
    )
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
    # Before the applications: the demo exceptions point at them.
    _reset_windows()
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
    for rule in db.session.scalars(
        db.select(SccaAccessRule).where(SccaAccessRule.name.like("%(demo)"))
    ):
        db.session.delete(rule)
    db.session.commit()
    return removed


def _demo_windows() -> list[SccaAssessmentWindow]:
    return list(
        db.session.scalars(
            db.select(SccaAssessmentWindow).where(SccaAssessmentWindow.name.like(f"%{TAG}"))
        )
    )


def _reset_windows() -> None:
    """Remove the demo windows, their emails and the demo window exceptions. A reason left
    "Windows only" with no window at all could never be started: it goes back to All year."""
    db.session.execute(
        db.delete(SccaWindowException).where(
            db.or_(
                SccaWindowException.note.like(f"%{TAG}"),
                SccaWindowException.application_code.like(f"{PREFIX}%"),
            )
        )
    )
    found = _demo_windows()
    keys = [row.key for row in found]
    if keys:
        db.session.execute(db.delete(SccaWindowNotice).where(SccaWindowNotice.window_key.in_(keys)))
    for row in found:
        db.session.delete(row)
    db.session.flush()
    version = active_version()
    if version is None or not found:
        return
    covered = {code_ for row in version.windows for code_ in (row.reasons or [])}
    for item in version.list_items:
        attrs = item.attrs or {}
        if (
            item.list == "assessment_reason"
            and attrs.get("availability") == windows.WINDOWS
            and item.code not in covered
        ):
            item.attrs = {**attrs, "availability": windows.ALL_YEAR}
    scca_config.forget()


# --- users and applications ------------------------------------------------------------------


def _users(ctx: Context, password: str | None) -> None:
    roles = {role.code: role for role in db.session.scalars(db.select(Role))}
    for key, name, title, department, role_code, *_org in USERS:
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
    db.session.flush()
    for (
        key,
        _name,
        title,
        department,
        _role,
        directorate,
        sub_dir,
        division,
        level,
        nip,
        boss,
    ) in USERS:
        user = ctx.users[key]
        _profile(user, title, department, directorate, sub_dir, division, level, nip)
        _supervise(user, ctx.users[boss] if boss else None)
    db.session.commit()


def _profile(user, title, department, directorate, sub_dir, division, level, nip=None) -> None:
    """The HR fields (Administration > Users > Import from HR file fills the same)."""
    user.job_title, user.department = title, department
    user.directorate, user.sub_directorate, user.division = directorate, sub_dir, division
    user.org_group, user.org_level = sub_dir, level
    for name, value in HEAD_OFFICE.items():
        setattr(user, name, value)
    if nip:
        # Clear the NIP from any other user that may have inherited it from a previous partial run
        # (e.g. fill_dummy_profiles or a reset that left users intact) to avoid uq_employee_id.
        db.session.execute(
            db.update(User)
            .where(User.employee_id == nip, User.id != user.id)
            .values(employee_id=None)
        )
        user.employee_id = nip


def _supervise(user: User, boss: User | None) -> None:
    user.supervisor = boss
    user.supervisor_nip = boss.employee_id if boss else None
    user.supervisor_name = boss.display_name if boss else None
    user.supervisor_email = boss.email if boss else None


def _signer_profile(ctx: Context) -> None:
    """The --signer user becomes OTAAI's D-2 only when their HR fields are empty."""
    signer = ctx.signer
    if any(
        (signer.directorate, signer.sub_directorate, signer.division, signer.org_level)
    ) or signer.email.endswith(f"@{EMAIL_DOMAIN}"):
        ctx.signer_profile = "kept"
        return
    _profile(
        signer,
        signer.job_title or "Head of IT Application",
        signer.department or "IT Application",
        OTAAI,
        "Information Technology",
        "IT Application",
        "D-2",
    )
    _supervise(signer, ctx.users["d1_ot"])
    ctx.signer_profile = f"set to {OTAAI} D-2"
    db.session.commit()


def fill_dummy_profiles(ctx: Context) -> int:
    """Give every user dummy HR fields where theirs are empty (NIP, Job Name, department,
    mobile, Directorate … DS NIP / name / email), placed in OTAAI under its D-2 (a D-2 under
    the D-1), and link the supervisor's account. Returns how many users changed."""
    d2, d1 = ctx.users["d2_ot"], ctx.users["d1_ot"]
    changed = 0
    for user in db.session.scalars(db.select(User).order_by(User.id)):
        before = _profile_snapshot(user)
        name = (
            user.display_name
            or (user.email or user.username).split("@")[0].replace(".", " ").title()
        )
        defaults = {
            "display_name": name,
            "job_title": "Staff (dummy)",
            "department": "IT Application",
            "employee_id": f"DMY{user.id:05d}",
            "mobile_phone": f"+62 812 0000 {user.id:04d}",
            "directorate": OTAAI,
            "sub_directorate": "Information Technology",
            "org_group": "Information Technology",
            "division": "IT Application",
            "org_level": "D-4",
            **HEAD_OFFICE,
        }
        for name_, value in defaults.items():
            # A district of the head office only fits a user who is in its city.
            if name_ == "district" and user.city != HEAD_OFFICE["city"]:
                continue
            if not getattr(user, name_):
                if (
                    name_ == "employee_id"
                    and db.session.scalars(db.select(User.id).filter_by(employee_id=value)).first()
                ):
                    continue
                setattr(user, name_, value)
        if user.supervisor_id is None and user.org_level != "D-1":
            boss = d1 if user.org_level == "D-2" else d2
            if boss.id != user.id:
                _supervise(user, boss)
        if _profile_snapshot(user) != before:
            changed += 1
    db.session.commit()
    return changed


def _profile_snapshot(user: User) -> tuple:
    return tuple(
        getattr(user, field)
        for field in (
            "display_name", "job_title", "department", "employee_id", "mobile_phone",
            "directorate", "sub_directorate", "org_group", "division", "org_level", "city",
            "province", "district", "office_location", "supervisor_id",
        )
    )  # fmt: skip


def _rules() -> None:
    """The default rule (as the migration seeds it) when there is none, and the example D-3
    rule."""
    if db.session.scalar(db.select(db.func.count(SccaAccessRule.id))) == 0:
        db.session.add(
            SccaAccessRule(
                name="Directorate heads",
                levels=["D-1", "D-2"],
                directorates=[],
                reasons=["annual_review", "system_change"],
                categories=[],
                renewal_statuses=[],
                contributor_levels=["D-2"],
                user_ids=[],
                can_generate=True,
                is_active=True,
                sort_order=0,
            )
        )
    if not db.session.scalars(db.select(SccaAccessRule).filter_by(name=D3_RULE)).first():
        db.session.add(
            SccaAccessRule(
                name=D3_RULE,
                levels=["D-3"],
                directorates=[],
                reasons=["annual_review"],
                categories=["Normal", "Important"],
                renewal_statuses=["overdue", "due_30"],
                contributor_levels=["D-2"],
                user_ids=[],
                can_generate=False,
                is_active=True,
                sort_order=10,
            )
        )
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
            directorate=APP_DIRECTORATE[short],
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
        "business_stakeholders": "Retail Banking, Operations",
        "country": "Indonesia",
        "vendor_name": "Demo Vendor",
        "deployment_model": "On-premise",
        "customer_facing": True,
        "business_days": "Mon-Fri",
        "business_hours": "08-18",
    }
    if reason == "new_application":
        # Required before Submit and never in the past (assessment windows PRD).
        values["planned_go_live"] = local_today() + timedelta(days=90)
    if short in ctx.apps and reason != "new_application":
        values["application_id"] = ctx.apps[short].id
        values["application_name"] = ctx.apps[short].application_name
    else:
        name = name or NAMES[short]
        values["application_code"] = code(short)
        values["application_name"] = name
        values["application_description"] = f"{name} (demo data)."
    values["_short"] = short
    return values


def _perms(user: User) -> list[str]:
    return rbac.permission_codes(user)


def _assessor(ctx: Context, short: str) -> User:
    """The application owner of the directorate assesses its SCCAs."""
    return ctx.users[HEADS[APP_DIRECTORATE[short]]["assessor"]]


def _create(ctx: Context, header: dict, check_window: bool = False, **children) -> SccaAssessment:
    """`check_window`: the W-cases start like a user would (window or exception); the other
    cases are history from before the windows."""
    version = active_version()
    header = dict(header)
    assessor = _assessor(ctx, header.pop("_short"))
    children.setdefault("contributor_id", ctx.users["itsup"].id)
    data = AssessmentCreate(**header, **children)
    # The history predates the access scope: seeded as BCM would (the reason rules still hold).
    row = assessments.create(
        data,
        version,
        assessor,
        [*_perms(assessor), "scca.view_all"],
        check_date=False,
        require_final_links=False,
        check_window=check_window,
    )
    if row.application is not None and row.application.application_code.startswith(PREFIX):
        short = row.application.application_code.removeprefix(PREFIX)
        ctx.apps.setdefault(short, row.application)
    ctx.made.append(row.ref_no)
    return row


def _signers(ctx: Context, row: SccaAssessment, overrides: dict[str, str] | None = None) -> None:
    cfg = scca_config.for_assessment(row)
    picks = {**DEFAULT_SIGNERS, **(overrides or {})}
    heads = HEADS[APP_DIRECTORATE[row.application_code.removeprefix(PREFIX)]]
    current = {item.role: item.user_id for item in row.signoffs}
    items = []
    for step in cfg.steps:
        key = picks.get(step.code, "bcm")
        key = heads.get(key, key)
        user = ctx.signer if key == "signer" else ctx.users[key]
        if step.signer_mode == "fixed":
            # Set by BCM (SCCA configuration > Sign-off steps): the SCCA keeps that signer.
            if current.get(step.code) != user.id:
                ctx.kept_fixed.add(step.title)
            items.append(SignoffIn(role=step.code, user_id=current.get(step.code)))
            continue
        items.append(SignoffIn(role=step.code, user_id=user.id))
    assessor = row.created_by
    assessments.update(row, AssessmentUpdate(signoffs=items), assessor, _perms(assessor))


def _contributor(ctx: Context, row: SccaAssessment) -> None:
    """The --signer user contributes to the Manage cases (so they see them in Manage)."""
    assessor = row.created_by
    assessments.update(
        row, AssessmentUpdate(contributor_id=ctx.signer.id), assessor, _perms(assessor)
    )


def _signer_of(row: SccaAssessment, role: str) -> User:
    return next(item.user for item in row.signoffs if item.role == role)


def _approve_until(ctx: Context, row: SccaAssessment, stop_before: str | None = None, **special):
    """Submit, then approve each step in order until `stop_before` (None: to final).
    `special` maps a step to "on_behalf" or ("reassign", user_key)."""
    assessor = row.created_by
    if (dr.current(row) or {}).get("status") == "needs_answer":
        assessments.update(
            row,
            AssessmentUpdate(
                dr_alt_process=True, dr_alt_process_note="Manual process (demo data)."
            ),
            assessor,
            _perms(assessor),
        )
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


# --- assessment windows ------------------------------------------------------------------------


def _windows_on(version, today: date) -> dict[str, SccaAssessmentWindow]:
    """Annual review and New application "Windows only" in the active version, and the demo
    windows: Annual review open now (due within 90 days), New application earlier (closed
    long ago), past (closed 3 days ago, 7 grace days) and next."""
    from .scope import reason_kind

    cfg = scca_config.for_version(version)
    kinds = {item.code: reason_kind(cfg, item.code) for item in cfg.items("assessment_reason")}
    annual = next((code_ for code_, kind in kinds.items() if kind == "annual"), None)
    new = next((code_ for code_, kind in kinds.items() if kind == "new"), None)
    if not annual or not new:
        raise DemoError("The active version needs an Annual review and a New application reason.")
    plan = {
        "annual": ("Annual review now", [annual], -20, 25, 5, today + timedelta(days=90)),
        "new_earlier": ("New applications earlier", [new], -100, -70, 0, None),
        "new_past": ("New applications last", [new], -40, -3, 7, None),
        "new_next": ("New applications next", [new], 30, 60, 0, None),
    }
    made: dict[str, SccaAssessmentWindow] = {}
    for key, (name, reasons, start, end, grace, due_by) in plan.items():
        starts_on, ends_on = today + timedelta(days=start), today + timedelta(days=end)
        for row in version.windows:
            if set(row.reasons or []) & set(reasons) and (
                row.starts_on <= ends_on and starts_on <= row.ends_on
            ):
                raise DemoError(
                    f"The active version's window {row.name} overlaps the demo windows. Run"
                    " with --no-windows."
                )
        made[key] = SccaAssessmentWindow(
            name=f"{name} {TAG}",
            reasons=reasons,
            starts_on=starts_on,
            ends_on=ends_on,
            grace_days=grace,
            reminder_days=[30, 14, 3] if key == "annual" else [],
            due_by=due_by,
            sort_order=len(version.windows) + len(made),
        )
    for item in version.list_items:
        if item.list == "assessment_reason" and item.code in {annual, new}:
            item.attrs = {**(item.attrs or {}), "availability": windows.WINDOWS}
    version.windows.extend(made.values())
    db.session.commit()
    scca_config.forget()
    return made


def _started_in(row: SccaAssessment, window: SccaAssessmentWindow) -> None:
    """Record that a seeded SCCA was started in a window (as if it was, back then)."""
    windows.stamp(row, windows.Start(window=window, edit_until=windows.grace_end(window)))
    db.session.commit()


def _exception(
    ctx: Context,
    reason: str,
    ends_on: date,
    note: str,
    *,
    app: Application | None = None,
    short: str | None = None,
    granted_days_ago: int = 3,
    revoked: bool = False,
) -> SccaWindowException:
    bcm = ctx.users["bcm"]
    row = SccaWindowException(
        reason=reason,
        application=app,
        application_code=None if app else code(short or ""),
        application_name=None if app else NAMES.get(short or "", short),
        ends_on=ends_on,
        note=f"{note} {TAG}",
        granted_by=bcm,
        granted_at=now_utc() - timedelta(days=granted_days_ago),
    )
    if revoked:
        row.revoked_by = bcm
        row.revoked_at = now_utc() - timedelta(hours=6)
    db.session.add(row)
    db.session.commit()
    return row


# --- the cases ---------------------------------------------------------------------------------


def seed(
    signer_email: str,
    password: str | None = None,
    fill_users: bool = False,
    with_windows: bool = True,
) -> dict:
    """Create the demo data. `signer_email` is the user who sees the Approval cases.
    `with_windows`: turn on the assessment windows in the active version (W-cases)."""
    if (
        demo_assessment_ids()
        or db.session.scalars(
            db.select(Application).where(Application.application_code.like(f"{PREFIX}%"))
        ).first()
        or _demo_windows()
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
        _signer_profile(ctx)
        filled = fill_dummy_profiles(ctx) if fill_users else 0
        _rules()
        _master(ctx)
        wins = _windows_on(version, today) if with_windows else {}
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

        # B-cases: the base finals the later reviews and changes renew (2023-2025).
        # RPT renews in 25 days. "A month from today" would be 28-31 days and land
        # outside the 30-day bucket at month ends, so anchor it in days.
        base = {}
        for short, assessed, category in (
            ("CBS", _add_months(today, -27), "Critical"),
            ("PAY", _add_months(today, -14), "Very Important"),
            ("LOS", _add_months(today, -20), "Very Important"),
            ("TRS", _add_months(today, -40), "Important"),
            ("RPT", _add_months(today + timedelta(days=25), -version.renewal_months), "Important"),
            ("CRM", _add_months(today, -22), "Necessary"),
        ):
            base[short] = final(
                _header(ctx, "new_application", assessed, short=short),
                category,
                _at_nine(assessed),
            )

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

        # F2: LOS, a system change due in 12 days (Important: the example D-3 rule opens it).
        f2 = final(
            _header(
                ctx,
                "system_change",
                _add_months(today, -5),
                short="LOS",
                due=today + timedelta(days=12),
            ),
            "Important",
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
        if wins:
            _started_in(a3, wins["new_past"])  # submitted in the last window; approval goes on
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

        # M1: WALLET, a new application, half filled. With the windows: started in the New
        # application window that closed 3 days ago, so it is in its grace days.
        m1 = _create(
            ctx,
            _header(
                ctx,
                "new_application",
                today - timedelta(days=5) if wins else today,
                short="WALLET",
                name="Digital Wallet",
            ),
            answers=_answers(ratings["Very Important"], only=6),
            recovery_values=_recovery("Very Important", partial=True),
        )
        _contributor(ctx, m1)
        if wins:
            _started_in(m1, wins["new_past"])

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

        # Directorate cases. OTAAI: KYC, an Active final free for a System change.
        def new_final(short, assessed, category):
            return final(
                _header(ctx, "new_application", assessed, short=short),
                category,
                _at_nine(assessed),
            )

        kyc = new_final("KYC", _add_months(today, -8), "Important")
        # CEBB: SAV overdue, CC due in 20 days, MRT in 75 days, PL Active.
        months = version.renewal_months
        sav = new_final("SAV", _add_months(today, -(months + 1)), "Very Important")
        cc = new_final("CC", _add_months(today + timedelta(days=20), -months), "Important")
        mrt = new_final("MRT", _add_months(today + timedelta(days=75), -months), "Important")
        pl = new_final("PL", _add_months(today, -6), "Necessary")

        # G1, G2: each directorate's D-2 generates an annual review (they are its assessor),
        # with the other directorate's D-2 as contributor.
        generated = {}
        for case, source, by, contributor in (
            ("G1", f3, "d2_ot", "d2_ce"),
            ("G2", mrt, "d2_ce", "d2_ot"),
        ):
            actor = ctx.users[by]
            result = renewals.generate(
                [source.id],
                ctx.users[contributor].id,
                actor,
                _perms(actor),
                version,
                check_window=False,
            )
            if not result["created"]:
                problem = (result["refused"] or result["skipped"] or [{}])[0].get("reason")
                raise DemoError(f"Couldn't generate {case} from {source.ref_no}: {problem}")
            generated[case] = db.session.get(SccaAssessment, result["created"][0]["id"])
            ctx.made.append(generated[case].ref_no)

        window_cases = _window_cases(ctx, wins, ratings, new_final, cc, sav) if wins else {}
        _no_future()

    cases = {
        **{f"B-{short}": row for short, row in base.items()},
        "F6": f6, "F1": f1, "F2": f2, "F3": f3, "F4": f4, "F5": f5,
        "A1": a1, "A2": a2, "A3": a3, "A4": a4, "M1": m1, "M2": m2, "M3": m3,
        "KYC": kyc, "SAV": sav, "CC": cc, "MRT": mrt, "PL": pl, **generated, **window_cases,
    }  # fmt: skip
    return {
        "applications": len(ctx.apps),
        "sccas": {name: row.ref_no for name, row in cases.items()},
        "users": [user.email for user in ctx.users.values()],
        "fixed_steps": sorted(ctx.kept_fixed),
        "signer_profile": ctx.signer_profile,
        "users_filled": filled,
        "windows": [
            f"{row.name}: {row.starts_on.isoformat()} to {row.ends_on.isoformat()}"
            for row in wins.values()
        ],
    }


def _window_cases(ctx: Context, wins, ratings, new_final, cc, sav) -> dict[str, SccaAssessment]:
    """FX's final, W1-W5 (see the module docstring) and two more window exceptions (revoked,
    ended)."""
    today = local_today()

    def draft(header, category, check_window=True, contributor=False):
        row = _create(
            ctx,
            header,
            check_window=check_window,
            answers=_answers(ratings[category]),
            recovery_values=_recovery(category),
        )
        _signers(ctx, row)
        if contributor:
            _contributor(ctx, row)
        return row

    # W1: FAX, a New application draft from the earlier window: read-only since it closed.
    earlier = wins["new_earlier"]
    w1 = draft(
        _header(ctx, "new_application", earlier.starts_on + timedelta(days=5), short="FAX"),
        "Necessary",
        check_window=False,
        contributor=True,
    )
    _started_in(w1, earlier)
    w1.created_at = w1.updated_at = _at_nine(earlier.starts_on + timedelta(days=5))
    # W2: CC (due in 20 days), an Annual review started in the open window.
    w2 = draft(_header(ctx, "annual_review", today, short="CC"), "Important")
    # W3: FX is due in 18 months, past the cut-off: BCM opened it for an early review.
    fx = new_final("FX", _add_months(today, -6), "Necessary")
    _exception(
        ctx,
        w2.assessment_reason,
        today + timedelta(days=14),
        "Audit finding: review before the year-end closing.",
        app=fx.application,
    )
    w3 = draft(_header(ctx, "annual_review", today, short="FX"), "Necessary")
    # W4: SAV is overdue, so a System change needs an exception.
    _exception(
        ctx,
        "system_change",
        today + timedelta(days=7),
        "Urgent interface patch; the annual review follows in the window.",
        app=sav.application,
    )
    w4 = draft(
        _header(ctx, "system_change", today, short="SAV", due=_add_months(today, 12)),
        "Very Important",
    )
    # W5: QRIS, not in the application list yet: opened by code; its go-live date has passed.
    _exception(
        ctx,
        "new_application",
        today + timedelta(days=10),
        "Go-live moved up by the regulator.",
        short="QRIS",
    )
    header = _header(ctx, "new_application", today, short="QRIS")
    header["planned_go_live"] = today - timedelta(days=5)
    w5 = draft(header, "Important", contributor=True)
    # More exceptions for the Window exceptions page: revoked and ended.
    _exception(
        ctx,
        w2.assessment_reason,
        today + timedelta(days=30),
        "Asked for an early review; it moved into the open window instead.",
        app=cc.application,
        granted_days_ago=10,
        revoked=True,
    )
    _exception(
        ctx,
        "new_application",
        today - timedelta(days=10),
        "Pilot launch before the last window.",
        short="PILOT",
        granted_days_ago=40,
    )
    return {"FX": fx, "W1": w1, "W2": w2, "W3": w3, "W4": w4, "W5": w5}


def _no_future() -> None:
    """Nothing the demo made may be dated after now (working-day arithmetic can overshoot)."""
    now = now_utc()
    ids = demo_assessment_ids()
    if not ids:
        return
    for model, columns, owner in (
        (
            SccaAssessment,
            ("created_at", "submitted_at", "finalised_at", "updated_at"),
            SccaAssessment.id,
        ),
        (SccaApprovalEvent, ("created_at",), SccaApprovalEvent.assessment_id),
        (
            SccaSignoff,
            ("decided_at", "pending_since", "last_reminded_at"),
            SccaSignoff.assessment_id,
        ),
    ):
        for name in columns:
            column = getattr(model, name)
            values = {name: now}
            if model is SccaAssessment and name != "updated_at":
                values["updated_at"] = SccaAssessment.updated_at  # not the onupdate default
            db.session.execute(
                db.update(model)
                .where(owner.in_(ids), column > now)
                .values(values)
                .execution_options(synchronize_session=False)
            )
    db.session.execute(
        db.update(AuditEvent)
        .where(
            AuditEvent.target_type == "scca_assessments",
            AuditEvent.target_id.in_(ids),
            AuditEvent.created_at > now,
        )
        .values(created_at=now)
        .execution_options(synchronize_session=False)
    )
    db.session.commit()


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
