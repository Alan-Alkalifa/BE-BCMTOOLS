"""Demo BIAs for trying Manage and Approval (`flask bianca seed-demo --owner X --count N`).

Monitoring's demo, one BIA per Group in every state, is demo.py.

Made through the same service the web form uses, from the application systems and office
locations already in the database, so they are as valid as a real BIA. A mix: complete drafts
(ready to submit), drafts left incomplete on purpose (to see the problem list), and a few
already submitted. Every demo BIA's group description starts with DEMO_MARK so `--reset` can
find them again without touching real ones.
"""

from __future__ import annotations

import random

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, User
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import AssessmentIn
from . import assessments, attachments, config, lookups, submit

DEMO_MARK = "[DEMO] "
FUNCTIONS = (
    "Payment processing", "Customer onboarding", "Loan disbursement", "Card operations",
    "Treasury settlement", "Trade finance", "Contact centre", "Fraud monitoring",
    "Branch cash management", "Regulatory reporting", "Payroll services", "Collections",
    "Remittance", "Credit analysis", "Digital banking support",
)  # fmt: skip
CITIES_FLOORS = ("3", "5", "7", "12", "15", "21")
# (how many of each) complete drafts, incomplete drafts, submitted; excel marks every 3rd.
PLAN = ("complete",) * 5 + ("incomplete",) * 3 + ("submitted",) * 2


def _pick(rng: random.Random, items):
    return items[rng.randrange(len(items))]


def _function(rng: random.Random, name: str, apps: list) -> dict:
    steps = [rng.randint(1, 20) * 1_000_000 for _ in c.PERIODS]
    loss, total = [], rng.randint(1, 5) * 1_000_000
    for step in steps:  # cumulative: never goes down
        total += step * rng.choice((1, 3, 10, 40))
        loss.append(total)
    scores = sorted(rng.choice(c.SCORES) for _ in c.PERIODS)
    suggested = _pick(rng, c.SUGGESTED_MTD[:5])
    expected = _pick(
        rng, [m for m in c.EXPECTED_MTD if m in ("4 hours", "8 hours", "1 day", "2 days")]
    )
    it_rows = [
        {
            "application_id": app.id,
            "workaround": _pick(rng, c.YES_NO),
            "backlog_hours": rng.choice((0, 1, 2, 4, 8)),
            "system_usage": _pick(rng, c.SYSTEM_USAGE),
            "gaps": "Manual processing by the back office until the system is restored.",
        }
        for app in rng.sample(apps, k=min(len(apps), rng.randint(1, 3)))
    ]
    if rng.random() < 0.3:
        it_rows.append({"application_name": "NA"})
    if rng.random() < 0.25:
        it_rows.append(
            {
                "application_name": "Legacy reporting tool",
                "is_other": True,
                "rto": "30 hrs",
                "rpo": "LST",
                "workaround": "Yes",
                "backlog_hours": 2,
                "system_usage": "Partial Dependency",
            }
        )
    it_rows = it_rows[: c.IT_SLOTS]
    dependencies = [{"up_name": "NA", "down_name": "NA"}]
    if rng.random() < 0.5:
        dependencies = [
            {
                "up_name": "Core Banking team",
                "up_capacity": "80%",
                "up_mtd": "1 day",
                "up_sla": "SLA 4 hrs",
                "up_outsourced": "No",
                "up_material": "Yes",
                "down_name": "Regulator reporting",
                "down_capacity": "100%",
                "down_mtd": "2 days",
                "down_sla": "Daily",
                "down_outsourced": "No",
                "down_material": "No",
            }
        ]
    seats = rng.randint(5, 40)
    return {
        "name": name,
        "loss": loss,
        "regulatory_scores": scores,
        "customer_scores": sorted(rng.choice(c.SCORES) for _ in c.PERIODS),
        "suggested_mtd": suggested,
        "expected_mtd": expected,
        "it_dependencies": it_rows,
        "planned_capacity": _pick(rng, ("50%", "70%", "100%")),
        "dependencies": dependencies,
        "total_staff": seats,
        "staff_required": max(2, seats // 2),
        "recovery_level": _pick(rng, ("50%", "70%", "100%")),
        "prioritization_strategy": "Critical customer transactions first, then back-office work.",
        "outstanding_strategy": "Clear the backlog in two shifts once the system is back.",
        "alt_site_strategy": _pick(rng, c.ALT_SITE_STRATEGIES),
        "seats_current": seats,
        "seats_required": max(2, seats // 2),
        "res_pc": seats,
        "res_phone": seats // 2,
        "res_fax": rng.randint(0, 2),
        "res_copier": rng.randint(1, 3),
        "res_others": "Headset and secure token",
        "vital_record": "Signed customer contracts",
        "vital_record_location": "Fireproof cabinet, main floor",
        "description": f"{name} for the Group's customers and internal units.",
        "frequency": _pick(rng, c.FREQUENCIES),
        "critical_timings": "Cut-off 15:00 on working days",
        "critical_activity": "Release of end-of-day batch",
    }


def content(index: int, locations: list, apps: list) -> dict:
    """The content of demo BIA number `index` (0-based); the same number gives the same BIA."""
    rng = random.Random(1000 + index)  # noqa: S311 (demo data, not security)
    first, second = rng.sample(locations, k=min(2, len(locations)))
    names = rng.sample(FUNCTIONS, k=rng.randint(1, 4))
    data = {
        "group_description": f"{DEMO_MARK}Demo BIA {index + 1}: daily operations of the Group.",
        "main_location_id": first.id,
        "main_floor": _pick(rng, CITIES_FLOORS),
        "alt_location_id": second.id,
        "alt_floor": _pick(rng, CITIES_FLOORS),
        "recovery_strategy": "Move critical staff to the alternate location within the MTD.",
        "bcm_coordinator": f"Demo Coordinator {index + 1}",
        "bcm_coordinator_nik": f"{70000 + index}",
        "bcm_coordinator_phone": f"0812000000{index:02d}",
        "bcm_coordinator_email": f"coordinator{index + 1}@example.com",
        "bcm_alternate": f"Demo Alternate {index + 1}",
        "bcm_alternate_nik": f"{80000 + index}",
        "bcm_alternate_phone": f"0813000000{index:02d}",
        "bcm_alternate_email": f"alternate{index + 1}@example.com",
        "ra_considers_bc": True,
        "ra_tools": "Group risk assessment tool",
        "ra_controls_included": True,
        "staff_senior": rng.randint(0, 2),
        "staff_middle": rng.randint(1, 5),
        "staff_manager": rng.randint(2, 10),
        "staff_non_staff": rng.randint(5, 40),
        "staff_others": rng.randint(0, 3),
        "staff_others_note": "Contractors",
        "ra_completed": True,
        "loss_formula": "Average hourly fee income multiplied by the hours of downtime.",
        "justification_regulatory": "Regulator reporting deadlines apply.",
        "justification_customer": "Customers can't transact while the function is down.",
        "justification_rto": "Accepted by management; the system owner is speeding up recovery.",
        "justification_dependency": "The upstream team has lower capacity; a workaround exists.",
        "functions": [_function(rng, name, apps) for name in names],
    }
    # A function has at most the Group's staff (RA questionnaire).
    grades = ("staff_senior", "staff_middle", "staff_manager", "staff_non_staff", "staff_others")
    personnel = sum(data[grade] for grade in grades)
    for fn in data["functions"]:
        fn["total_staff"] = min(fn["total_staff"], personnel)
        fn["staff_required"] = min(fn["staff_required"], fn["total_staff"])
    return data


def _make_incomplete(data: dict, index: int) -> dict:
    """Leave out things a coordinator typically forgets."""
    data["bcm_coordinator_email"] = None
    data["alt_floor"] = None
    data["functions"][0]["description"] = None
    if index % 2:
        data["functions"][-1]["frequency"] = None
        data["justification_rto"] = None
    return data


def reset_all() -> int:
    """Every Manage demo BIA, whoever owns it (`flask bianca reset-demo`)."""
    rows = db.session.scalars(
        db.select(BiancaAssessment).where(BiancaAssessment.group_description.like(f"{DEMO_MARK}%"))
    ).all()
    for row in rows:
        db.session.delete(row)
    db.session.flush()
    return len(rows)


def reset(owner: User) -> int:
    rows = db.session.scalars(
        db.select(BiancaAssessment).where(
            BiancaAssessment.created_by_id == owner.id,
            BiancaAssessment.group_description.like(f"{DEMO_MARK}%"),
        )
    ).all()
    for row in rows:
        db.session.delete(row)
    db.session.flush()
    return len(rows)


def _signers(owner: User) -> tuple[dict[str, int], bool]:
    """The approvers of the sign-off steps the BCM Coordinator chooses (BIA configuration):
    other active users with BIANCA access, taking turns; the owner when there is nobody else."""
    users = db.session.scalars(
        db.select(User).where(User.is_active.is_(True), User.id != owner.id).order_by(User.id)
    ).all()
    people = [user.id for user in users if config.signer_problem(user.id) is None][:10]
    used_owner_fallback = False
    if not people and config.signer_problem(owner.id) is None:
        people = [owner.id]
        used_owner_fallback = True
    if not people:
        return {}, False
    steps = [s for s in config.load().SIGNOFF_STEPS[1:] if s["signer_mode"] != "fixed"]
    assigned = {step["code"]: people[i % len(people)] for i, step in enumerate(steps)}
    return assigned, used_owner_fallback


# A tiny placeholder for the demo BIAs' organisation structure.
DEMO_ORG_PDF = b"%PDF-1.4\n% BIANCA demo organisation structure\n"


def seed(owner: User, count: int = 10) -> list[BiancaAssessment]:
    """Make `count` demo BIAs owned by `owner` (their Group), from the database masters."""
    config.seed()  # the BIA configuration (its first version, if there is none yet)
    apps = lookups.applications(limit=200)
    places = lookups.locations(limit=200)
    if not apps:
        raise ValidationFailed({"applications": "Add at least one active application first."})
    if not places:
        raise ValidationFailed({"locations": "Add at least one approved office location first."})
    signers, used_owner_fallback = _signers(owner)
    made = []
    for index in range(count):
        kind = PLAN[index % len(PLAN)]
        data = content(index, places, apps)
        if signers:
            data["signoff_users"] = signers
        if kind == "incomplete":
            data = _make_incomplete(data, index)
        bia = assessments.create(
            AssessmentIn.model_validate(data),
            owner,
            input_method="excel" if index % 3 == 2 else "web",
            enforce_signer_sod=not used_owner_fallback,
            check_window=False,
            check_period=False,
        )
        # The demo mark finds the BIA again for --reset: keep it over the master description.
        bia.group_description = data["group_description"]
        if kind != "incomplete":
            # Submit needs the Group's organisation structure: a placeholder file.
            attachments.store_org_structure(
                bia, owner, "demo-organisation-structure.pdf", DEMO_ORG_PDF
            )
        if kind == "submitted":
            submit.submit(bia, owner, enforce_sod=not used_owner_fallback, check_period=False)
        made.append(bia)
    return made
