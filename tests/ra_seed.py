import json
from pathlib import Path

from app.extensions import db
from app.models import (
    RaFormulaVersion,
    RaHazard,
    RaHazardCategory,
    RaMitigationExample,
    RaRatingGuide,
    RaRiskMatrix,
)
from app.models.ra import NOT_APPLICABLE, RATING_INPUTS, RATING_TEXT_FIELDS
from app.services.ra.calculator import RiskConfig

ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "migrations/data/ra_formula_v2025_4.json").read_text(encoding="utf-8"))
# The 2025 workbook as filled in for Griya CIMB Niaga 2, with the workbook's own computed ratings.
SAMPLE = json.loads((ROOT / "tests/data/ra_sample_griya_niaga_2.json").read_text(encoding="utf-8"))


def stored(value):
    return NOT_APPLICABLE if value == "N/A" else value


def sample_inputs(row: dict) -> dict:
    return {name: stored(row[name]) for name in RATING_INPUTS}


def sample_texts(row: dict) -> dict:
    return {name: row.get(name) for name in RATING_TEXT_FIELDS}


def sample_ratings_body() -> list[dict]:
    """The sample as a PUT /ratings body (API form: "N/A" stays a string)."""
    return [
        {"code": row["code"], **{name: row[name] for name in (*RATING_INPUTS, "mitigation")},
         "action_plan": row["action_plan"]}
        for row in SAMPLE["ratings"]
    ]  # fmt: skip


def config_from_seed() -> RiskConfig:
    return RiskConfig(
        hazards=tuple(h["code"] for h in SEED["hazards"]),
        matrix={(m["probability"], m["impact"]): m["level"] for m in SEED["matrix"]},
    )


def seed_ra_formula() -> RaFormulaVersion:
    version = RaFormulaVersion(
        is_active=True,
        instructions="\n".join(SEED["instructions"]),
        signoff_statement=SEED["signoff_statement"],
        risk_summary_note=SEED["risk_summary_note"],
        **SEED["version"],
    )
    categories = {}
    for c in SEED["categories"]:
        categories[c["code"]] = RaHazardCategory(**c)
        version.categories.append(categories[c["code"]])
    for h in SEED["hazards"]:
        version.hazards.append(
            RaHazard(
                category=categories[h["category"]],
                **{k: h[k] for k in ("code", "no", "short_name", "name")},
            )
        )
    version.guides = [RaRatingGuide(**g) for g in SEED["guides"]]
    version.matrix = [RaRiskMatrix(**m) for m in SEED["matrix"]]
    version.mitigation_examples = [RaMitigationExample(**e) for e in SEED["mitigation_examples"]]
    db.session.add(version)
    db.session.commit()
    return version
