"""RA Monitoring (overview, renewals, register, bottlenecks) and the Approval lists."""

from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import RaAssessment
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location
from tests.ra.test_ra_signoff import (
    BUDI,
    DEWI,
    act,
    as_user,
    assign,
    complete_assessment,
    ho_signers,
)

MONITORING = "/api/ra/monitoring"
APPROVALS = "/api/ra/approvals"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def approve_all(client, assessment):
    for person in (ALAN, RINA, BUDI, DEWI):
        assert act(as_user(client, person), assessment, "approve").status_code == 200
    as_user(client, ALAN)


def set_due(assessment_id: int, due: date) -> None:
    db.session.get(RaAssessment, assessment_id).due_date = due
    db.session.commit()


@pytest.fixture
def portfolio(ra):
    """Griya: approved (due in 20 days) with a draft renewal; Graha: in sign-off at its first
    step; Menara: a draft only; Sentraya: nothing yet."""
    griya = create_location(ra, name="Griya")
    approved = complete_assessment(ra, location_id=griya["id"])
    assign(ra, approved, ho_signers())
    act(ra, approved, "submit")
    approve_all(ra, approved)
    set_due(approved["id"], date.today() + timedelta(days=20))
    renewal = create(ra, location_id=griya["id"], period_year=2026, assessment_date="2026-03-01")

    graha = create_location(ra, name="Graha")
    pending = complete_assessment(ra, location_id=graha["id"])
    assign(ra, pending, ho_signers())
    act(ra, pending, "submit")

    menara = create_location(ra, name="Menara")
    draft = create(ra, location_id=menara["id"])
    create_location(ra, name="Sentraya")
    return {"approved": approved, "renewal": renewal, "pending": pending, "draft": draft}


def test_overview(ra, portfolio):
    data = ra.get(f"{MONITORING}/overview").json
    assert data["cards"] == {
        "locations": 4,
        "assessed": 1,
        "not_assessed": 3,
        "drafts": 2,
        "in_signoff": 1,
        "overdue_renewals": 0,
        "due_in_90_days": 1,
        "high_residual": data["cards"]["high_residual"],
    }
    assert sum(row["locations"] for row in data["by_level"]) == 1
    assert len(data["approved_per_month"]) == 12
    assert data["approved_per_month"][-1]["assessments"] == 1
    # Branches are their own module.
    assert ra.get(f"{MONITORING}/overview?kind=branch").json["cards"]["locations"] == 0


def test_renewals(ra, portfolio):
    data = ra.get(f"{MONITORING}/renewals").json
    assert data["counts"] == {"overdue": 0, "due_30": 1, "due_90": 0}
    row = data["items"][0]
    assert row["location"]["name"] == "Griya"
    assert row["approved"]["id"] == portfolio["approved"]["id"]
    assert row["open"]["id"] == portfolio["renewal"]["id"]
    assert (row["bucket"], row["days_left"]) == ("due_30", 20)

    set_due(portfolio["approved"]["id"], date.today() - timedelta(days=3))
    overdue = ra.get(f"{MONITORING}/renewals").json
    assert overdue["counts"]["overdue"] == 1
    assert ra.get(f"{MONITORING}/overview").json["cards"]["overdue_renewals"] == 1


def test_register_and_filters(ra, portfolio):
    rows = ra.get(f"{MONITORING}/register").json
    assert rows["total"] == 4
    assert [row["location"]["name"] for row in rows["items"]] == [
        "Graha",
        "Griya",
        "Menara",
        "Sentraya",
    ]
    states = {
        "approved": ["Griya"],
        "draft": ["Griya", "Menara"],
        "in_signoff": ["Graha"],
        "none": ["Graha", "Menara", "Sentraya"],
    }
    for state, names in states.items():
        found = ra.get(f"{MONITORING}/register?state={state}").json["items"]
        assert [row["location"]["name"] for row in found] == names, state
    assert ra.get(f"{MONITORING}/register?q=gri").json["total"] == 1
    paged = ra.get(f"{MONITORING}/register?per_page=3&page=2").json
    assert (paged["total"], paged["pages"], len(paged["items"])) == (4, 2, 1)


def test_bottlenecks_inbox_upcoming_and_board(ra, portfolio):
    rows = ra.get(f"{MONITORING}/bottlenecks").json["items"]
    assert [row["id"] for row in rows] == [portfolio["pending"]["id"]]
    assert rows[0]["step"] == "prepared_by"
    assert rows[0]["signer"]["name"] == ALAN["name"]
    assert rows[0]["working_days_waiting"] >= 0

    # Alan signs the first step; Rina the next one.
    assert [row["id"] for row in ra.get(f"{APPROVALS}/inbox").json["items"]] == [
        portfolio["pending"]["id"]
    ]
    rina = as_user(ra, RINA)
    assert rina.get(f"{APPROVALS}/inbox").json["total"] == 0
    assert [row["id"] for row in rina.get(f"{APPROVALS}/upcoming").json["items"]] == [
        portfolio["pending"]["id"]
    ]
    # The board is for ra.manage.
    assert rina.get(f"{APPROVALS}/board").status_code == 403
    sign_in(ra, RINA, roles=("bcm_admin",))
    board = ra.get(f"{APPROVALS}/board?step=prepared_by").json
    assert board["total"] == 1
    assert ra.get(f"{APPROVALS}/board?step=reviewed_by").json["total"] == 0


def test_history(ra, portfolio):
    history = ra.get(f"{APPROVALS}/history").json["items"]
    # Alan submitted both and approved the first step of the approved one.
    actions = [(row["action"], row["assessment"]["id"]) for row in history]
    assert ("approved", portfolio["approved"]["id"]) in actions
    assert ("submitted", portfolio["pending"]["id"]) in actions
    only = ra.get(f"{APPROVALS}/history?action=approved").json["items"]
    assert {row["action"] for row in only} == {"approved"}


def test_manage_lists_drafts_and_mine(ra, portfolio):
    drafts = ra.get(f"{ASSESSMENTS}?status=draft").json
    assert drafts["total"] == 2
    rina = as_user(ra, RINA)
    assert rina.get(f"{ASSESSMENTS}?status=draft&mine=1").json["total"] == 0
    assert rina.get(f"{ASSESSMENTS}?status=draft").json["total"] == 2


@pytest.mark.parametrize(
    "path",
    [
        f"{MONITORING}/overview",
        f"{MONITORING}/renewals",
        f"{MONITORING}/register",
        f"{MONITORING}/bottlenecks",
        f"{MONITORING}/regions",
        f"{APPROVALS}/inbox",
        f"{APPROVALS}/upcoming",
        f"{APPROVALS}/history",
        f"{APPROVALS}/board",
    ],
)
def test_requires_sign_in(client, path):
    assert client.get(path).status_code == 401
