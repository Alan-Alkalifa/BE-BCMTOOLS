"""RA Monitoring's numbers agree on every tab (BCM's review, Dec 2026: "jumlah monitoring, gak
sesuai sama jumlah monitoring tab renewal"). For the same filters and scope, the Overview's
Final and In renewal cards, the Renewals tab's cards, its list and its Excel export come from
one place, and each other Overview card is the number of rows the list it opens shows."""

import io
from datetime import date, timedelta

import openpyxl
import pytest

from app.extensions import db
from app.models import RaAssessment, User
from app.services.ra import demo, monitoring
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_playbook, seed_ra_formula
from tests.ra.test_ra_api import create_location, final_ra
from tests.ra.test_ra_branch import create_branch

MONITORING = "/api/ra/monitoring"
TODAY = date(2026, 12, 16)
WINDOWS = ("overdue", "due_30", "due_31_60", "due_61_90")


@pytest.fixture
def ra(signed_in, monkeypatch):
    seed_ra_formula()
    seed_ra_formula("branch")
    seed_playbook()
    # Today in WIB, fixed: the windows are counted from it.
    monkeypatch.setattr(monitoring, "local_today", lambda *args: TODAY)
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def as_demo_user(client, key: str):
    user = db.session.scalar(db.select(User).where(User.email == demo.email(key)))
    assert user is not None
    sign_in(client, {"email": user.email, "name": user.display_name},
            roles=tuple(role.code for role in user.roles))  # fmt: skip
    return client


def renewal_list(client, **query) -> list[str]:
    """Every row of the Renewals list (all pages), by building code."""
    data = client.get(f"{MONITORING}/renewals", query_string={**query, "per_page": 100}).json
    return [row["location"]["code"] for row in data["items"]]


def exported(client, view: str, **query) -> list[str]:
    """The building codes of an Excel export's table."""
    response = client.get(f"{MONITORING}/{view}.xlsx", query_string=query)
    assert response.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    header = next(
        index
        for index, row in enumerate(sheet.iter_rows(values_only=True))
        if row and any(cell == "Building ID" for cell in row)
    )
    rows = list(sheet.iter_rows(values_only=True))
    column = next(i for i, cell in enumerate(rows[header]) if cell == "Building ID")
    return [row[column] for row in rows[header + 1 :] if row[column]]


def assert_agree(client, **query) -> dict:
    """Overview = Renewals cards = Renewals list per window = export, for these filters."""
    cards = client.get(f"{MONITORING}/overview", query_string=query).json["cards"]
    renewals = client.get(f"{MONITORING}/renewals", query_string=query).json
    for window in WINDOWS:
        assert cards[window] == renewals["counts"][window], window
        assert len(renewal_list(client, **query, bucket=window)) == cards[window], window
    everything = renewal_list(client, **query)
    assert len(everything) == sum(cards[window] for window in WINDOWS)
    assert sorted(exported(client, "renewals", **query)) == sorted(everything)
    # The Final card is the List tab's Final rows.
    final = client.get(
        f"{MONITORING}/register", query_string={**query, "state": "approved", "per_page": 100}
    ).json
    assert cards["assessed"] == final["total"]
    return cards


# --- the case BCM found ----------------------------------------------------------------------


def test_the_overview_counts_the_renewals_the_renewals_tab_lists(ra, monkeypatch):
    """A directorate head (not BCM) whose access scope opens their directorate's buildings for
    an Annual review saw 0 on the Overview's In renewal cards while the Renewals tab listed two
    head offices with a final RA: the Overview counted only the RAs they take part in."""
    monkeypatch.setattr(demo, "local_today", lambda *args: TODAY)
    demo.seed(ALAN["email"], "Demo-Check-2026-x")
    as_demo_user(ra, "d2_ot")
    query = {"state": "approved"}
    cards = assert_agree(ra, **query)
    assert sorted(renewal_list(ra, **query)) == ["HO-0001", "HO-0003"]
    assert cards["assessed"] == 2
    assert cards["overdue"] == 1
    assert cards["due_30"] + cards["due_31_60"] + cards["due_61_90"] == 1


# --- the windows' edges -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "window"),
    [
        (-1, "overdue"),
        (0, "due_30"),
        (30, "due_30"),
        (31, "due_31_60"),
        (60, "due_31_60"),
        (61, "due_61_90"),
        (90, "due_61_90"),
        (91, None),
    ],
)
def test_each_window_has_the_same_edges_on_both_tabs(ra, days, window):
    building = create_location(ra, name="Griya")
    final_ra(ra, building["id"], due=(TODAY + timedelta(days=days)).isoformat())
    cards = assert_agree(ra)
    expected = {key: int(key == window) for key in WINDOWS}
    assert {key: cards[key] for key in WINDOWS} == expected
    assert cards["assessed"] == 1


def test_a_building_with_two_final_ras_counts_once_for_its_latest(ra):
    building = create_location(ra, name="Griya")
    final_ra(ra, building["id"], period_year=2023, due=(TODAY - timedelta(days=400)).isoformat())
    final_ra(ra, building["id"], period_year=2024, due=(TODAY + timedelta(days=10)).isoformat())
    cards = assert_agree(ra)
    assert (cards["assessed"], cards["overdue"], cards["due_30"]) == (1, 0, 1)


# --- every filter, both tabs ----------------------------------------------------------------


@pytest.fixture
def portfolio(ra):
    """Four head offices in two directorates with final RAs in each window, and one without."""
    made = {}
    for name, days, directorate in (
        ("Griya", -5, "OPS"),
        ("Graha", 12, "OPS"),
        ("Menara", 45, "TECH"),
        ("Wisma", 80, "TECH"),
    ):
        building = create_location(ra, name=name, directorate=directorate)
        final_ra(ra, building["id"], due=(TODAY + timedelta(days=days)).isoformat())
        made[name] = building
    create_location(ra, name="Sentraya")
    return made


@pytest.mark.parametrize(
    "query",
    [
        {},
        {"state": "approved"},
        {"state": "none"},
        {"q": "Gr"},
        {"directorate": "TECH"},
        {"level": "none"},
        {"reason": "new_building"},
        {"reason": "annual_review"},
        {"from": "2024-01-01", "to": "2024-12-31"},
        {"from": "2026-01-01"},
    ],
)
def test_every_filter_gives_the_same_numbers_on_both_tabs(ra, portfolio, query):
    assert_agree(ra, **query)


def test_the_overview_and_renewals_tab_have_one_scope(ra, portfolio):
    """Someone outside BCM sees the same buildings on every tab: Alan made the RAs (all four),
    Rina takes part in none and no access scope opens them to her."""
    sign_in(ra, ALAN, roles=("ra_hq_user",))
    assert assert_agree(ra)["assessed"] == 4
    sign_in(ra, RINA, roles=("ra_hq_user",))
    assert assert_agree(ra)["assessed"] == 0


def test_the_status_cards_are_the_rows_of_the_list_they_open(ra, portfolio):
    """Each Draft, In approval and Final card equals the List tab with its status, and the
    Approval tab lists the RAs of the In approval card."""
    cards = ra.get(f"{MONITORING}/overview").json["cards"]
    for card, state in (
        ("waiting_submission", "waiting_submission"),
        ("need_revision", "need_revision"),
        ("in_revision", "in_revision"),
        ("in_signoff", "in_signoff"),
        ("escalated", "escalated"),
        ("assessed", "approved"),
    ):
        listed = ra.get(f"{MONITORING}/register", query_string={"state": state}).json
        assert cards[card] == listed["total"], card
    approval = ra.get(f"{MONITORING}/bottlenecks").json
    assert approval["total"] == cards["in_signoff"]


# --- RA Branch ----------------------------------------------------------------------------------


def test_ra_branch_counts_agree_too(ra):
    branch = create_branch(ra)
    final_ra(ra, branch["id"], due=(TODAY + timedelta(days=40)).isoformat())
    cards = assert_agree(ra, kind="branch")
    assert (cards["assessed"], cards["due_31_60"]) == (1, 1)
    # Its head office numbers stay apart.
    assert ra.get(f"{MONITORING}/overview").json["cards"]["assessed"] == 0


def test_an_assessment_approved_in_the_past_counts_once_in_the_period(ra):
    """The final RA's assessment date decides the period, on both tabs."""
    building = create_location(ra, name="Griya")
    final_ra(ra, building["id"], period_year=2024, due=(TODAY + timedelta(days=5)).isoformat())
    assert assert_agree(ra, **{"from": "2024-01-01", "to": "2024-12-31"})["due_30"] == 1
    assert assert_agree(ra, **{"from": "2025-01-01"})["due_30"] == 0
    assert db.session.scalar(db.select(db.func.count()).select_from(RaAssessment)) == 1
