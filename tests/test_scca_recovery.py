from app.services.scca.recovery import (
    interdependency_gaps,
    parse_hour_range,
    recovery_gap_messages,
    standard_gap_messages,
)


def test_parse_hour_range():
    assert parse_hour_range("(0 - 2 jam)") == (0.0, 2.0)
    assert parse_hour_range("( 2 - 6 jam)") == (2.0, 6.0)
    assert parse_hour_range("( > 24 jam)") == (24.0, float("inf"))


def test_standard_gaps_skip_other():
    assert (
        standard_gap_messages(
            "Other",
            {"rto": "1", "availability_sla": "90"},
            {"mtd": "1"},
            {"rto": "( > 24 jam)", "mtd": "( > 48 jam)", "uptime": "Not applicable"},
        )
        == []
    )


def test_standard_gaps_critical_rto_and_uptime():
    standard = {"rto": "(0 - 2 jam)", "mtd": "(0 - 4 jam)", "uptime": "99.5%"}
    gaps = standard_gap_messages(
        "Critical",
        {"rto": "6", "availability_sla": "90"},
        {"mtd": "12"},
        standard,
    )
    assert any("RTO" in message for message in gaps)
    assert any("MTD" in message for message in gaps)
    assert any("availability" in message for message in gaps)

    ok = standard_gap_messages(
        "Critical",
        {"rto": "2", "availability_sla": "99.5"},
        {"mtd": "4"},
        standard,
    )
    assert ok == []


def test_recovery_gaps_match_frontend():
    it = {"rto": "2", "availability_sla": "99", "rpo": "LDB", "dr_capacity": "50"}
    business = {
        "rto": "1",
        "mtd": "4",
        "availability_sla": "99.5",
        "rpo": "LST",
        "dr_capacity": "100",
    }
    regulatory = {"rto": "1", "mtd": "2", "rpo": "LST"}
    gaps = recovery_gap_messages(it, business, regulatory)
    assert "IT committed RTO is longer than the business RTO." in gaps
    assert "IT committed availability is below the business SLA." in gaps
    assert "IT committed RPO is weaker than the business RPO." in gaps
    assert "IT committed DR capacity is below the business requirement." in gaps
    assert "Business MTD is longer than the regulatory MTD." in gaps
    aligned = {
        "rto": "2",
        "mtd": "4",
        "availability_sla": "99.5",
        "rpo": "LST",
        "dr_capacity": "100",
    }
    assert recovery_gap_messages(aligned, aligned, {"rto": "NA", "mtd": "NA", "rpo": "NA"}) == []


def test_interdependency_gaps_match_frontend():
    row = {
        "system_name": "Core Banking",
        "criticality_category": "Critical",
        "rto": "12",
        "rpo": "LST",
        "dr_capacity": "100",
        "dependency": "Full",
        "workaround": "",
    }
    assert "RTO 12 h is longer than the committed RTO of 6 h." in interdependency_gaps(
        row, "6"
    )
