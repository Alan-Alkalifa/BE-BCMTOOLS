import pytest

from app.models.ra import NOT_APPLICABLE, RATING_INPUTS
from app.services.ra.calculator import (
    combine,
    hazard_issues,
    hazard_warnings,
    rate_hazard,
    risk_level,
    summarise,
)
from tests.ra.ra_seed import SAMPLE, SEED, config_from_seed, sample_inputs, sample_texts

CONFIG = config_from_seed()
NA = NOT_APPLICABLE

# RA Summary sheet: rows are probability 1-5, columns impact 1-5.
MATRIX = {
    1: ["Low", "Low", "Medium", "Medium", "Medium"],
    2: ["Low", "Low", "Medium", "Medium", "Medium"],
    3: ["Low", "Medium", "Medium", "High", "High"],
    4: ["Medium", "Medium", "Medium", "High", "High"],
    5: ["Medium", "Medium", "High", "High", "High"],
}

# LRP(rating) heat maps for Griya CIMB Niaga 2, as (probability, impact) -> hazard codes.
GROSS_HEAT_MAP = {
    (5, 3): ["H28"], (4, 2): ["H22"], (3, 1): ["H06"], (3, 2): ["H25"], (3, 3): ["H29"],
    (3, 4): ["H03"], (2, 2): ["H27", "H33"], (2, 3): ["H07", "H10"],
    (1, 3): ["H01", "H11", "H19", "H26"], (1, 4): ["H14"],
}  # fmt: skip
RESIDUAL_HEAT_MAP = {
    (5, 2): ["H28"], (3, 1): ["H06"], (3, 2): ["H22", "H29"], (2, 1): ["H07", "H33"],
    (2, 2): ["H10", "H25"], (2, 3): ["H03"], (1, 2): ["H01", "H11", "H19", "H26", "H27"],
    (1, 3): ["H14"],
}  # fmt: skip


def full(value=1, **overrides):
    return {name: value for name in RATING_INPUTS} | overrides


def sample_results():
    return {
        row["code"]: rate_hazard(sample_inputs(row), CONFIG.matrix) for row in SAMPLE["ratings"]
    }


def test_seed_matches_workbook_shape():
    assert len(SEED["categories"]) == 6
    assert len(SEED["hazards"]) == 33
    assert {g["scale"] for g in SEED["guides"]} == {
        "historical", "probability", "monetary", "human", "reputation", "infrastructure",
    }  # fmt: skip
    assert len(SEED["guides"]) == 30


@pytest.mark.parametrize("probability", range(1, 6))
@pytest.mark.parametrize("impact", range(1, 6))
def test_every_matrix_cell(probability, impact):
    assert risk_level(CONFIG.matrix, probability, impact) == MATRIX[probability][impact - 1]


def test_probability_two_impact_five_is_medium():
    # The workbook's heat map colours this cell red; the RA Summary table (agreed) says Medium.
    assert risk_level(CONFIG.matrix, 2, 5) == "Medium"


def test_combine_follows_excel_max():
    assert combine([2, 4]) == 4
    assert combine([NA, 2]) == 2
    assert combine([NA, NA]) == NA
    assert combine([3, None]) is None


@pytest.mark.parametrize("row", SAMPLE["ratings"], ids=lambda row: row["code"])
def test_sample_hazard_matches_workbook(row):
    result = rate_hazard(sample_inputs(row), CONFIG.matrix)
    assert {
        "gross_probability": result.gross_probability,
        "gross_impact": result.gross_impact,
        "residual_probability": result.residual_probability,
        "residual_impact": result.residual_impact,
    } == row["expected"]


def test_sample_heat_maps_and_summary_match_workbook():
    results = sample_results()
    issues = {
        row["code"]: hazard_issues(sample_inputs(row), sample_texts(row), results[row["code"]])
        for row in SAMPLE["ratings"]
    }
    summary = summarise(CONFIG, results, issues)

    assert summary.heat_maps["gross"] == GROSS_HEAT_MAP
    assert summary.heat_maps["residual"] == RESIDUAL_HEAT_MAP
    # RA Report: residual Low and Medium hazards, none High.
    assert summary.counts["residual"] == {
        "Low": 10, "Medium": 5, "High": 0, "not_applicable": 18, "unrated": 0,
    }  # fmt: skip
    assert summary.highest_gross_level == "High"
    assert summary.highest_residual_level == "Medium"
    assert summary.rated == summary.total == 33
    assert summary.complete


def test_blank_rating_leaves_hazard_unrated():
    result = rate_hazard(full(monetary=None), CONFIG.matrix)
    assert result.gross_impact is None
    assert result.gross_level is None
    assert not result.is_rated
    issues = hazard_issues(full(monetary=None), {"mitigation": "x"}, result)
    assert [issue.field for issue in issues] == ["monetary"]


def test_all_not_applicable_is_rated_but_off_the_heat_map():
    result = rate_hazard(full(NA), CONFIG.matrix)
    assert result.is_rated
    assert (result.gross_probability, result.gross_impact, result.gross_level) == (0, 0, None)
    assert hazard_issues(full(NA), {}, result) == []


def test_probability_without_impact_is_an_issue():
    inputs = full(NA, probability=2)
    result = rate_hazard(inputs, CONFIG.matrix)
    assert result.gross_level is None
    assert "probability" in [issue.field for issue in hazard_issues(inputs, {}, result)]


def test_gross_one_one_needs_no_mitigation():
    inputs = full(1)
    result = rate_hazard(inputs, CONFIG.matrix)
    assert hazard_issues(inputs, {}, result) == []


@pytest.mark.parametrize(
    ("probability", "impact", "needed"),
    [(1, 4, False), (4, 1, False), (2, 2, True), (5, 3, True)],
)
def test_existing_mitigation_is_needed_only_when_probability_and_impact_are_two_or_more(
    probability, impact, needed
):
    """BCM's rule (Dec 2026): a gross risk with a probability or an impact of 1 needs no
    existing mitigation measures."""
    inputs = full(impact, historical=probability, probability=probability)
    result = rate_hazard(inputs, CONFIG.matrix)
    assert (result.gross_probability, result.gross_impact) == (probability, impact)
    fields = [i.field for i in hazard_issues(inputs, {"mitigation": "  "}, result)]
    assert fields == (["mitigation"] if needed else [])
    assert hazard_issues(inputs, {"mitigation": "Genset"}, result) == []


def test_a_hazard_not_applicable_needs_no_existing_mitigation():
    inputs = full(NA)
    result = rate_hazard(inputs, CONFIG.matrix)
    assert hazard_issues(inputs, {"mitigation": None}, result) == []


def test_action_plan_is_optional():
    inputs = full(4, residual_probability=4, residual_monetary=4)
    result = rate_hazard(inputs, CONFIG.matrix)
    assert result.residual_level == "High"
    assert hazard_issues(inputs, {"mitigation": "x"}, result) == []


def test_residual_above_gross_is_a_warning():
    inputs = full(2, residual_probability=3)
    warnings = hazard_warnings(rate_hazard(inputs, CONFIG.matrix))
    assert [w.field for w in warnings] == ["residual_probability"]


def test_summary_without_ratings():
    summary = summarise(CONFIG, {}, {})
    assert summary.rated == 0
    assert not summary.complete
    assert summary.counts["gross"]["unrated"] == 33
    assert summary.highest_residual_level is None
