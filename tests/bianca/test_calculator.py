"""BIANCA arithmetic: the workbook's formulas and the notes' rules."""

import pytest

from app.models.bianca import constants as c
from app.services.bianca import calculator as calc


# The RTO and RPO values as the real application master (App. Systems) holds them.
@pytest.mark.parametrize(
    ("raw", "hours", "warns"),
    [
        ("6-12 hrs", 12, True),
        ("12-24 hrs", 24, True),
        ("12 - 24 hrs", 24, True),
        ("0-2 hrs", 2, True),
        ("2-6 hrs", 6, True),
        ("( 6 - 12 jam)", 12, True),
        ("(12 - 24 jam)", 24, True),
        ("( 2 - 6 jam)", 6, True),
        ("6 hrs", 6, False),
        ("9 hrs", 9, False),
        ("12 hours", 12, False),
        ("2 hrs", 2, False),
        ("> 24 hrs", 24, True),
        ("25 hrs", 25, False),
        ("NA", None, True),
        ("None", None, True),
        ("0", None, True),
        ("update to CIMB One", None, True),
        ("", None, True),
        (None, None, True),
    ],
)
def test_parse_hours(raw, hours, warns):
    result = calc.parse_hours(raw)
    assert result.value == hours
    assert bool(result.warning) is warns


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("LDB", "LDB"),
        ("LDB (Last Day Backup)", "LDB"),
        ("Last Day Backup (LDB)", "LDB"),
        ("LST (Last Successful Transaction)", "LST"),
        ("LSB (Last Successful Backup)", "LSB"),
        ("NA (Terminal)", "NA"),
        ("None", None),
        ("0", None),
        ("update to CIMB One", None),
    ],
)
def test_normalize_rpo(raw, code):
    assert calc.normalize_rpo(raw) == code


def test_mtd_hours():
    assert calc.mtd_hours("4 hours") == 4
    assert calc.mtd_hours("1 hour") == 1
    assert calc.mtd_hours("2 days") == 48
    assert calc.mtd_hours("1 week") == 168
    assert calc.mtd_hours("NA") is None
    assert calc.mtd_hours("SLA") is None
    assert calc.mtd_hours(None) is None


def test_every_expected_mtd_has_hours_and_a_category():
    for value in c.EXPECTED_MTD:
        assert calc.mtd_hours(value) is not None
        assert calc.category_for(value) in c.BF_CATEGORIES


def test_category_lookup_matches_the_bia_category_table():
    assert calc.category_for("1 hour") == "Business Critical"
    assert calc.category_for("4 hours") == "Business Critical"
    assert calc.category_for("6 hours") == "Important"
    assert calc.category_for("1 day") == "Important"
    assert calc.category_for("2 days") == "Others"
    assert calc.category_for("4 weeks") == "Others"
    assert calc.category_for("5 hours") is None
    assert calc.category_for(None) is None


def test_expected_mtd_must_not_exceed_suggested():
    assert calc.mtd_within_suggested("1 day", "4 hours") is False
    assert calc.mtd_within_suggested("4 hours", "1 day") is True
    assert calc.mtd_within_suggested("1 day", "1 day") is True
    assert calc.mtd_within_suggested(None, "1 day") is None


def test_daat_is_mtd_minus_rto_minus_backlog():
    result = calc.daat("12 hours", "4 hrs", 2)
    assert result.hours == 6
    assert result.warnings == []


def test_daat_shows_a_negative_result_with_a_warning():
    result = calc.daat("4 hours", "6 hrs", 1)
    assert result.hours == -3
    assert any("negative" in w for w in result.warnings)


def test_daat_with_an_rto_range_uses_the_upper_bound_and_says_so():
    result = calc.daat("1 day", "6-12 hrs", 2)
    assert result.hours == 24 - 12 - 2
    assert any("range" in w for w in result.warnings)


def test_daat_with_an_unreadable_rto_is_empty_with_a_warning():
    result = calc.daat("1 day", "update to CIMB One", 2)
    assert result.hours is None
    assert result.warnings


def test_daat_without_an_expected_mtd_is_empty():
    assert calc.daat(None, "4 hrs", 1).hours is None
    assert calc.daat("NA", "4 hrs", 1).hours is None


def test_daat_with_an_empty_backlog_counts_zero_and_says_so():
    result = calc.daat("12 hours", "4 hrs", None)
    assert result.hours == 8
    assert any("backlog" in w.lower() for w in result.warnings)


def test_rto_reaching_the_mtd_needs_a_justification():
    assert calc.rto_reaches_mtd("4 hours", "4 hrs") is True
    assert calc.rto_reaches_mtd("4 hours", "6 hrs") is True
    assert calc.rto_reaches_mtd("4 hours", "2 hrs") is False
    assert calc.rto_reaches_mtd("4 hours", "NA") is None


def test_workaround_gap_is_mandatory_only_when_all_three_hold():
    full = c.FULL_DEPENDENCY
    assert calc.workaround_gap_required("4 hours", "6 hrs", "No", full) is True
    assert calc.workaround_gap_required("4 hours", "6 hrs", "Yes", full) is False
    assert calc.workaround_gap_required("4 hours", "2 hrs", "No", full) is False
    assert calc.workaround_gap_required("4 hours", "6 hrs", "No", "Partial Dependency") is False
    # RTO equal to the MTD is not "RTO > MTD".
    assert calc.workaround_gap_required("4 hours", "4 hrs", "No", full) is False


def test_dependency_reasons():
    assert calc.dependency_needs_justification("100%", "4 hours", "70%", "4 hours") == [
        "Planned capacity is less than the business function's."
    ]
    assert calc.dependency_needs_justification("100%", "4 hours", "100%", "1 day") == [
        "MTD is longer than the business function's."
    ]
    assert len(calc.dependency_needs_justification("100%", "4 hours", "50%", "1 day")) == 2
    assert calc.dependency_needs_justification("70%", "4 hours", "70%", "4 hours") == []
    # NA and SLA can't be compared.
    assert calc.dependency_needs_justification("70%", "4 hours", "NA", "SLA") == []


def test_total_staff_adds_the_five_grades():
    counts = {
        "staff_senior": 1,
        "staff_middle": 2,
        "staff_manager": 3,
        "staff_non_staff": 10,
        "staff_others": None,
    }
    assert calc.total_staff(counts) == 16
    assert calc.total_staff({}) == 0


def test_loss_totals_are_the_column_sums():
    rows = [[1, 2, None, 4, 5, 6, 7, 8], [10, None, 30, 40, 50, 60, 70, 80]]
    assert calc.loss_totals(rows) == [11, 2, 30, 44, 55, 66, 77, 88]
    assert calc.loss_totals([]) == [0] * 8


def test_loss_alert_is_above_four_billion():
    assert calc.loss_alert(4_000_000_001) is True
    assert calc.loss_alert(4_000_000_000) is False
    assert calc.loss_alert(None) is False


def test_constants_have_the_workbook_shapes():
    assert len(c.PERIODS) == 8
    assert len(c.SUGGESTED_MTD) == 8
    assert len(c.EXPECTED_MTD) == 15
    assert len(c.PERCENTAGES) == 11
    assert len(c.FREQUENCIES) == 17
    assert c.MAX_FUNCTIONS == 30
