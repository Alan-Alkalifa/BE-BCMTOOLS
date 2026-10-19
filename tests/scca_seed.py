import json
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
from app.services.scca.calculator import FormulaConfig

SEED_FILE = Path(__file__).resolve().parents[1] / "migrations" / "data" / "scca_formula_v4_2.json"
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
    version = SccaFormulaVersion(is_active=True, **SEED["version"])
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
SAMPLE_SIGNOFFS = [
    {"role": "system_user_lead", "name": "Kurniawati", "designation": "CCBD Head",
     "sub_dir": "DBCC/NDB"},
    {"role": "it_support_pic", "name": "Indrawan", "designation": "Application Dev Head",
     "sub_dir": "IT"},
    {"role": "enterprise_architecture", "name": "Ronald Alexander",
     "designation": "Application Architect", "sub_dir": "IT"},
    {"role": "service_level_mgmt", "name": "Deto Haviron Surjatmoko",
     "designation": "OTAA Management Office Head", "sub_dir": None},
    {"role": "app_owner_d2", "name": "Desy Marina Hutajulu", "designation": "DBBCC Head",
     "sub_dir": "DBCC/NDB"},
    {"role": "app_owner_d1", "name": "Lusiana Saleh", "designation": "Head of DBCC",
     "sub_dir": "DBCC/NDB"},
    {"role": "it_support_approval", "name": "Ferry Kesuma",
     "designation": "Customer Engagement Dev Head", "sub_dir": "IT"},
    {"role": "bcm_acknowledgement", "name": "Bernard Budidharma", "designation": "BCM Head",
     "sub_dir": None},
]  # fmt: skip
