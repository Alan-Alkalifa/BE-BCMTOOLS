import json
from pathlib import Path

from app.extensions import db
from app.models import (
    RaFormulaVersion,
    RaHazard,
    RaHazardCategory,
    RaLocation,
    RaMitigationExample,
    RaPlaybook,
    RaPlaybookStep,
    RaRatingGuide,
    RaRiskMatrix,
)
from app.models.ra import NOT_APPLICABLE, PLAYBOOK_PHASES, RATING_INPUTS, RATING_TEXT_FIELDS
from app.services.ra.calculator import RiskConfig

ROOT = Path(__file__).resolve().parents[2]
# Building Data Entry needs the full address.
BRANCH_ADDRESS = {
    "address": "Jl. Jend. Sudirman Kav. 25",
    "province": "DKI Jakarta",
    "city": "Jakarta Selatan",
    "district": "Setiabudi",
    "zip_code": "12920",
    # The test buildings belong to Alan's directorate, so the default access rule opens them.
    "directorate": "OPS",
}
# A head office building also needs its Sub Directorate and Group (a branch's come from the
# region directory).
ADDRESS = {**BRANCH_ADDRESS, "sub_directorate": "Ops Support", "org_group": "Building Management"}
SCOPE_DIRECTORATE = "OPS"


def approve_location(location: dict) -> dict:
    """A building added through the API waits for someone else's approval; most tests skip
    that step. Returns the response body with the approval applied."""
    row = db.session.get(RaLocation, location["id"])
    row.approval_status, row.approval_action = "approved", None
    db.session.commit()
    return {**location, "approval": {**location.get("approval", {}), "status": "approved"}}


SEEDS = {
    kind: json.loads((ROOT / "migrations/data" / name).read_text(encoding="utf-8"))
    for kind, name in (
        ("head_office", "ra_formula_v2025_4.json"),
        ("branch", "ra_formula_branch_v2025_4.json"),
    )
}
SEED = SEEDS["head_office"]
BRANCH_SEED = SEEDS["branch"]
# The 2025 workbook as filled in for Griya CIMB Niaga 2, with the workbook's own computed ratings.
SAMPLE = json.loads((ROOT / "tests/data/ra_sample_griya_niaga_2.json").read_text(encoding="utf-8"))
# The workbook leaves some of these blank; the app requires the role, name and mobile (recovery
# team) and the caller, contact and mobile (call tree), as any text. The division and the home
# phone may stay blank.
for _key, _fields in (
    ("recovery_team", ("role", "name", "mobile")),
    ("call_tree", ("caller", "contact_name", "mobile")),
):
    for _row in SAMPLE[_key]:
        for _field in _fields:
            _row[_field] = _row.get(_field) or "-"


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


def config_from_seed(kind: str = "head_office") -> RiskConfig:
    seed = SEEDS[kind]
    return RiskConfig(
        hazards=tuple(h["code"] for h in seed["hazards"]),
        matrix={(m["probability"], m["impact"]): m["level"] for m in seed["matrix"]},
        kind=kind,
    )


def seed_ra_formula(kind: str = "head_office") -> RaFormulaVersion:
    """The workbook formula of the given kind, as the seed migrations load it."""
    SEED = SEEDS[kind]  # noqa: N806
    version = RaFormulaVersion(
        is_active=True,
        status="active",
        instructions="\n".join(SEED["instructions"]),
        signoff_statement=SEED["signoff_statement"],
        risk_summary_note=SEED["risk_summary_note"],
        **{"kind": kind, **SEED["version"]},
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
    open_ra_scope()
    return version


def open_ra_scope(person: dict | None = None, directorate: str = SCOPE_DIRECTORATE, level="D-2"):
    """The default access rule (as migration e4b9c2a7f1d3 seeds it), and `person` (Alan by
    default) a D-2 of the test buildings' directorate, so it opens them to them."""
    from app.models import RaAccessRule, User
    from tests.conftest import ALAN

    if db.session.scalar(db.select(db.func.count(RaAccessRule.id))) == 0:
        db.session.add(
            RaAccessRule(
                name="Directorate heads",
                levels=["D-1", "D-2"],
                directorates=[],
                kinds=[],
                reasons=["annual_review", "structural_change"],
                renewal_statuses=[],
                user_ids=[],
                can_generate=True,
                is_active=True,
                sort_order=0,
            )
        )
    email = (person or ALAN)["email"].lower()
    user = db.session.scalars(db.select(User).filter_by(username=email)).first()
    if user is not None:
        user.directorate, user.org_level = directorate, level
    db.session.commit()


PLAYBOOK = json.loads(
    (ROOT / "migrations/data/ra_crisis_playbook_starter.json").read_text(encoding="utf-8")
)


def seed_playbook() -> None:
    """The starter crisis playbook (not reviewed), as migration 8f3c2d6e1a94 loads it."""
    for code, phases in PLAYBOOK.items():
        playbook = RaPlaybook(hazard_code=code, reviewed=False)
        for order, phase in enumerate(PLAYBOOK_PHASES):
            for seq, text in enumerate(phases[phase], start=1):
                playbook.steps.append(
                    RaPlaybookStep(phase=phase, phase_order=order, seq=seq, text=text)
                )
        db.session.add(playbook)
    db.session.commit()
