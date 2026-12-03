import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.extensions import db
from app.models import (
    SccaCategoryMatrix,
    SccaFormulaVersion,
    SccaLevelThreshold,
    SccaQuestion,
    SccaQuestionOption,
    SccaRecoveryStandard,
    SccaWeight,
)
from app.services.scca import defaults
from app.services.scca.calculator import FormulaConfig
from app.services.scca.workdays import local_today

SEED_FILE = Path(__file__).resolve().parents[2] / "migrations" / "data" / "scca_formula_v4_2.json"
SEED = json.loads(SEED_FILE.read_text(encoding="utf-8"))

SAMPLE_RATINGS = {
    "C1": 5, "C2": 1, "C3": 3, "C4": 3, "C5": 5,
    "I1": 5, "I2": 5, "I3": 1, "I4": 2, "I5": 3,
    "A1": 5, "A2": 5, "A3": 5, "A4": 4,
    "P1": 3, "P2": 4, "P3": 2, "P4": 5,
}  # fmt: skip


def config_from_seed() -> FormulaConfig:
    questions = {dim: [] for dim in "CIAP"}
    for q in SEED["questions"]:
        questions[q["dimension"]].append(q["code"])
    weights = {}
    for w in SEED["weights"]:
        weights.setdefault(w["scope"], {})[w["key"]] = Decimal(w["weight"])
    thresholds = {}
    for t in SEED["thresholds"]:
        thresholds.setdefault(t["kind"], []).append((Decimal(t["min_score"]), t["level"]))
    for rows in thresholds.values():
        rows.sort(reverse=True)
    return FormulaConfig(
        questions=questions,
        allowed_ratings={
            q["code"]: frozenset(o["rating"] for o in q["options"]) for q in SEED["questions"]
        },
        weights=weights,
        thresholds=thresholds,
        matrix={(m["cia_level"], m["poloss_level"]): m["category"] for m in SEED["matrix"]},
    )


def seed_formula() -> SccaFormulaVersion:
    version = SccaFormulaVersion(status="active", **SEED["version"])
    for q in SEED["questions"]:
        version.questions.append(
            SccaQuestion(
                **{k: q[k] for k in ("dimension", "code", "sort_order", "component", "label")},
                question=q["question"],
                options=[SccaQuestionOption(**o) for o in q["options"]],
            )
        )
    version.weights = [
        SccaWeight(scope=w["scope"], key=w["key"], weight=Decimal(w["weight"]))
        for w in SEED["weights"]
    ]
    version.thresholds = [
        SccaLevelThreshold(kind=t["kind"], level=t["level"], min_score=Decimal(t["min_score"]))
        for t in SEED["thresholds"]
    ]
    version.matrix = [SccaCategoryMatrix(**m) for m in SEED["matrix"]]
    version.recovery_standards = [SccaRecoveryStandard(**s) for s in SEED["recovery_standards"]]
    defaults.apply(version)
    db.session.add(version)
    db.session.commit()
    return version


# The "New CC Omni Channel [SAMPLE]" in SCCA Tools V4.2, as API payloads.
SAMPLE_APPLICATION = {
    "application_code": "CCOMNI",
    "application_name": "New CC Omni Channel",
    "application_description": (
        "Sistem yang digunakan Agent Contact Center CIMB Niaga untuk menangani "
        "kebutuhan/interaksi Nasabah dalam bentuk suara (voice), digital (non voice) "
        "ataupun video banking"
    ),
    "assessment_reason": "new_application",
    "assessment_date": "2026-09-16",
    # Required before Submit for a New application, and never in the past.
    "planned_go_live": (local_today() + timedelta(days=180)).isoformat(),
    "application_owner": "Digital Branch Banking & Contact Center - Desy Marina Hutajulu",
    "it_support": "Customer Engagement Development",
    "business_stakeholders": "Contact Center CIMB Niaga, Application Architect",
    "country": "Indonesia",
    "vendor_name": "KPSG",
    "deployment_model": "SaaS",
    "customer_facing": True,
    "business_days": "Mon-Sun",
    "business_hours": "00-24",
}
SAMPLE_RECOVERY = [
    {
        "kind": "current_it",
        "availability_sla": "99.5",
        "rto": "2",
        "rpo": "LST",
        "ha": "Yes (Prod)",
        "dr_capacity": "100",
        "instance_type": "Different",
    },
    {
        "kind": "business",
        "availability_sla": "99.5",
        "mtd": "4",
        "rto": "2",
        "rpo": "LST",
        "dr_capacity": "100",
    },
    {"kind": "regulatory", "mtd": "NA", "rto": "NA", "rpo": "NA"},
    {
        "kind": "cimbn_standard",
        "availability_sla": "99.5",
        "rto": "2",
        "rpo": "LST",
        "ha": "Yes (Prod)",
        "dr_capacity": "100",
        "dr_type": "Warm DR",
    },
    {
        "kind": "final",
        "availability_sla": "99.5",
        "mtd": "4",
        "rto": "2",
        "rpo": "LST",
        "ha": "Active - Active",
        "dr_capacity": "50% - 50%",
    },
]
SAMPLE_INTERDEPENDENCIES = [
    {
        "direction": "upstream",
        "system_name": "OCTO App (CTC, KYC Online, Livechat)",
        "criticality_category": "Critical",
        "rto": "2",
        "rpo": "LST",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "Partial",
        "workaround": "Customer can still reach the Contact Center from other channels",
    },
    {
        "direction": "upstream",
        "system_name": "VBT",
        "criticality_category": "Important",
        "rto": "12",
        "rpo": "LDB",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "Partial",
        "workaround": "Customer can use another channel",
    },
    {
        "direction": "downstream",
        "system_name": "CIMB One",
        "criticality_category": "Very Important",
        "rto": "6",
        "rpo": "LDB",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "Partial",
        "workaround": "Manual ticketing in CIMB One",
    },
    {
        "direction": "downstream",
        "system_name": "SIBS (via ESB)",
        "criticality_category": "Critical",
        "rto": "2",
        "rpo": "LST",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "Full",
    },
]
# Sign-off users from the workbook's sample, plus the BCM reviewer step.
SAMPLE_SIGNERS = [
    ("system_user_lead", "Kurniawati", "CCBD Head", "DBCC/NDB"),
    ("it_support_pic", "Indrawan", "Application Dev Head", "IT"),
    ("bcm_reviewer", "Bima Reviewer", "BCM Analyst", "BCM"),
    ("enterprise_architecture", "Ronald Alexander", "Application Architect", "IT"),
    ("service_level_mgmt", "Deto Haviron Surjatmoko", "OTAA Management Office Head", None),
    ("app_owner_d2", "Desy Marina Hutajulu", "DBBCC Head", "DBCC/NDB"),
    ("app_owner_d1", "Lusiana Saleh", "Head of DBCC", "DBCC/NDB"),
    ("it_support_approval", "Ferry Kesuma", "Customer Engagement Dev Head", "IT"),
    ("bcm_acknowledgement", "Bernard Budidharma", "BCM Head", None),
]


def signer_claims(role: str) -> dict:
    """The sample signer of `role` as a person (email, name) for `sign_in`."""
    name = next(row[1] for row in SAMPLE_SIGNERS if row[0] == role)
    slug = name.lower().replace(" ", ".")
    return {"email": f"{slug}@example.co.id", "name": name}


def create_signers() -> list[dict]:
    """Store the sample sign-off users (Viewer role) and return the `signoffs` payload."""
    from tests.conftest import make_user

    payload = []
    for role, _name, designation, department in SAMPLE_SIGNERS:
        user = make_user(
            signer_claims(role), roles=("viewer",), job_title=designation, department=department
        )
        payload.append({"role": role, "user_id": user.id})
    return payload


def add_application(code: str, name: str, **fields):
    """An active row of the application master (Administration > Applications)."""
    from app.extensions import db
    from app.models import Application

    row = Application(application_code=code, application_name=name, **fields)
    db.session.add(row)
    db.session.commit()
    return row


# Upstream/downstream applications the tests use, as rows of the application master.
SAMPLE_LINKED_APPLICATIONS = (
    ("OCTO", "OCTO App (CTC, KYC Online, Livechat)"),
    ("VBT", "VBT"),
    ("CIMBONE", "CIMB One"),
    ("SIBS", "SIBS (via ESB)"),
    ("CBS", "Core Banking"),
    ("DWH", "Data Warehouse"),
    ("ESB", "ESB"),
    ("PGW", "Payment Gateway"),
)


def seed_applications() -> None:
    from app.extensions import db
    from app.models import Application

    for code, name in SAMPLE_LINKED_APPLICATIONS:
        db.session.add(Application(application_code=code, application_name=name, is_active=True))
    db.session.commit()


def interdependency(direction: str, name: str, **fields) -> dict:
    """A complete upstream/downstream row (every field but workaround and gaps is required)."""
    row = {
        "direction": direction,
        "system_name": name,
        "criticality_category": "Important",
        "rto": "4",
        "rpo": "LST",
        "dr_capacity": "100",
        "processing_mode": "Online",
        "dependency": "No",
    }
    row.update(fields)
    return row


def configure_cimbn_standard(category: str = "Critical") -> None:
    """Set the active version's CIMBN standard for `category` to the sample's CIMBN block
    (the workbook's), which an SCCA of that category then shows."""
    from app.extensions import db
    from app.services.scca.formula import active_version

    sample = next(row for row in SAMPLE_RECOVERY if row["kind"] == "cimbn_standard")
    standard = next(row for row in active_version().recovery_standards if row.category == category)
    for field in ("rpo", "ha", "dr_capacity", "dr_type"):
        setattr(standard, field, sample.get(field))
    db.session.commit()


def finalise_linked(*rows: dict) -> None:
    """Give the upstream/downstream application of each interdependency payload (default: the
    sample's) a final SCCA with the row's category, RTO and RPO: only an application with a
    final SCCA can be added, and the row then takes these values. Skips one that has one."""
    from app.extensions import db
    from app.models import Application
    from app.services.admin.applications import latest_final

    for row in rows or SAMPLE_INTERDEPENDENCIES:
        application = db.session.scalars(
            db.select(Application).where(Application.application_name == row["system_name"])
        ).one()
        if latest_final(application) is not None:
            continue
        application.rto_hours, application.rpo = row.get("rto"), row.get("rpo")
        give_final(application, category=row.get("criticality_category") or "Normal")


def give_final(
    application, due_date=None, category: str = "Normal", created_by=None, assessment_date=None
):
    """A minimal final SCCA of `application` (the reason rules need one before an Annual review
    or a System change); renewal date in two years unless given."""
    from datetime import datetime, timedelta

    from app.extensions import db
    from app.models import SccaAssessment
    from app.services.scca.formula import active_version

    count = db.session.scalar(db.select(db.func.count(SccaAssessment.id))) or 0
    copied = {
        field: SAMPLE_APPLICATION[field]
        for field in (
            "application_owner",
            "it_support",
            "business_stakeholders",
            "country",
            "vendor_name",
            "deployment_model",
            "customer_facing",
            "business_days",
            "business_hours",
        )
        if field in SAMPLE_APPLICATION
    }
    row = SccaAssessment(
        **copied,
        formula_version=active_version(),
        ref_no=f"SCCA-FIX-{count + 1:04d}",
        application=application,
        application_code=application.application_code,
        application_name=application.application_name,
        assessment_reason="new_application",
        assessment_date=assessment_date or local_today() - timedelta(days=30),
        due_date=due_date or local_today() + timedelta(days=700),
        computed_category=category,
        final_category=category,
        status="final",
        finalised_at=datetime.now() - timedelta(days=29),
        created_by=created_by,
    )
    db.session.add(row)
    db.session.commit()
    return row


def open_scope(user, *applications, directorate: str = "OTAAI", level: str = "D-2"):
    """Put `user` and the applications in one directorate, with the default access rule
    (D-1 and D-2 of their own directorate: Annual review, System change, generate)."""
    from app.extensions import db
    from app.models import SccaAccessRule

    user.directorate, user.org_level = directorate, level
    for application in applications:
        application.directorate = directorate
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
    db.session.commit()
