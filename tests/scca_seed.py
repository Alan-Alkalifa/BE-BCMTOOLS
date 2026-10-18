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
