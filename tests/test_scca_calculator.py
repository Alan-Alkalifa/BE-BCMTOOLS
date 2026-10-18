from decimal import Decimal

import pytest

from app.services.scca.calculator import (
    _level,
    calculate,
    missing_codes,
    validate_ratings,
)
from app.services.scca.formula import active_version, load_config
from tests.scca_seed import SAMPLE_RATINGS, SEED, config_from_seed, seed_formula

CONFIG = config_from_seed()
LEVELS = [1, 2, 3, 4, 5]

# The "Chart" sheet of the workbook, rows PoLoss 5..1, columns CIA 1..5.
CHART = {
    5: ["Important", "Very Important", "Very Important", "Critical", "Critical"],
    4: ["Important", "Important", "Very Important", "Very Important", "Critical"],
    3: ["Necessary", "Important", "Important", "Important", "Very Important"],
    2: ["Other", "Necessary", "Important", "Important", "Important"],
    1: ["Other", "Other", "Necessary", "Important", "Important"],
}


def ratings(**overrides):
    return {code: 1 for code in CONFIG.codes} | overrides


def test_workbook_sample():
    result = calculate(CONFIG, SAMPLE_RATINGS)
    assert result.confidentiality_score == Decimal("0.88")
    assert result.confidentiality_weight_set == "C:C1=5"
    assert result.integrity_score == Decimal("0.64")
    assert result.availability_score == Decimal("0.96")
    assert result.cia_score == Decimal("0.84")
    assert result.cia_level == 5
    assert result.poloss_score == Decimal("0.70")
    assert result.poloss_weight_set == "P:TYPE0"
    assert result.poloss_level == 4
    assert result.category == "Critical"


def test_all_lowest_and_all_highest():
    low = calculate(CONFIG, ratings())
    assert (low.cia_score, low.cia_level, low.poloss_level, low.category) == (
        Decimal("0.2"),
        1,
        1,
        "Other",
    )
    high = calculate(CONFIG, {code: 5 for code in CONFIG.codes})
    assert (high.cia_score, high.poloss_score, high.category) == (
        Decimal("1"),
        Decimal("1"),
        "Critical",
    )


def test_confidentiality_uses_type0_without_a_5():
    result = calculate(CONFIG, ratings(C1=3, C2=4, C3=3))
    assert result.confidentiality_weight_set == "C:TYPE0"
    assert result.confidentiality_score == Decimal("0.48")


def test_confidentiality_precedence_follows_question_order():
    result = calculate(CONFIG, ratings(C2=5, C5=5))
    assert result.confidentiality_weight_set == "C:C2=5"
    assert result.confidentiality_score == Decimal("0.82")


def test_reputation_5_switches_poloss_weights():
    result = calculate(CONFIG, ratings(P3=5))
    assert result.poloss_weight_set == "P:P3=5"
    assert result.poloss_score == Decimal("0.832")
    assert result.poloss_level == 5


def test_cia_score_is_rounded_to_2_decimals_before_levelling():
    result = calculate(CONFIG, ratings(I1=3, I2=5, I3=5, I4=5, I5=5, A2=3, A3=5, A4=5))
    assert result.cia_score == Decimal("0.608")
    assert result.cia_level == 4


def test_poloss_level_is_not_rounded():
    assert _level(CONFIG, "POLOSS", Decimal("0.6099")) == 3
    assert _level(CONFIG, "POLOSS", Decimal("0.61")) == 4
    assert _level(CONFIG, "CIA", Decimal("0.21")) == 2
    assert _level(CONFIG, "CIA", Decimal("0.20")) == 1


@pytest.mark.parametrize("poloss", LEVELS)
@pytest.mark.parametrize("cia", LEVELS)
def test_matrix_matches_chart_sheet(cia, poloss):
    assert CONFIG.matrix[(cia, poloss)] == CHART[poloss][cia - 1]


def test_incomplete_ratings_return_none():
    partial = dict(SAMPLE_RATINGS)
    del partial["P4"]
    assert calculate(CONFIG, partial) is None
    assert missing_codes(CONFIG, partial) == ["P4"]


def test_validate_ratings():
    assert validate_ratings(CONFIG, SAMPLE_RATINGS) == {}
    errors = validate_ratings(CONFIG, {"C1": 4, "X9": 1, "I1": 2})
    assert set(errors) == {"C1", "X9"}
    assert "1, 3, 5" in errors["C1"]


def test_seed_weight_sets_sum_to_one():
    for scope, weights in CONFIG.weights.items():
        assert sum(weights.values()) == 1, scope


def test_seed_question_counts_and_options():
    assert [len(CONFIG.questions[d]) for d in "CIAP"] == [5, 5, 4, 4]
    assert CONFIG.allowed_ratings["C1"] == {1, 3, 5}
    assert CONFIG.allowed_ratings["C2"] == {1, 3, 4, 5}
    assert CONFIG.allowed_ratings["A1"] == {1, 3, 4, 5}
    assert CONFIG.allowed_ratings["P3"] == {1, 2, 3, 4, 5}
    assert all(o["guidance"] for q in SEED["questions"] for o in q["options"])


def test_load_config_from_database_matches_seed(app):
    seed_formula()
    config = load_config(active_version())
    assert config == CONFIG
    assert calculate(config, SAMPLE_RATINGS).category == "Critical"
