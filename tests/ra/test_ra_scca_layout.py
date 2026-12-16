"""Creating and working on an RA like an SCCA (Dec 2026), for RA and RA Branch: a signer's
designation and sub-directorate come from their profile when they are picked, as SCCA's; the
Details tab's side card "How RA works" is a text of Statements and notes; a new building's pin
can be found from its address."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.models import RaSignoff
from app.services.ra import emergency_places, geoapify, texts
from tests.conftest import ALAN, RINA, make_user
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, user_id
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft
from tests.ra.test_ra_emergency_places import NIGHT, Answer
from tests.ra.test_ra_signoff import as_user

SEARCH = "/api/ra/address-search"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


# --- the signer's designation and sub-directorate ----------------------------------------------


def test_a_signer_keeps_the_designation_and_sub_directorate_of_their_profile_when_picked(ra):
    make_user(RINA, job_title="Head of Retail Operations", sub_directorate="Retail Network")
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    picked = ra.put(
        url, json={"signoffs": [{"role": "acknowledged_by_unit", "signer_id": user_id(RINA)}]}
    )
    assert picked.status_code == 200, picked.json
    step = next(row for row in picked.json["signoffs"] if row["role"] == "acknowledged_by_unit")
    assert (step["designation"], step["sub_directorate"]) == (
        "Head of Retail Operations",
        "Retail Network",
    )
    # A later profile change doesn't change what the RA keeps (as SCCA's).
    make_user(RINA, job_title="Regional Head", sub_directorate="Elsewhere")
    again = ra.get(url).json
    step = next(row for row in again["signoffs"] if row["role"] == "acknowledged_by_unit")
    assert step["sub_directorate"] == "Retail Network"
    # No designation is typed: a sent one is not a field of the sign-off step.
    typed = ra.put(
        url,
        json={
            "signoffs": [
                {"role": "acknowledged_by_unit", "signer_id": user_id(RINA), "designation": "X"}
            ]
        },
    )
    assert typed.status_code == 422


def test_a_signer_without_a_sub_directorate_shows_their_department(ra):
    make_user(RINA, job_title="Analyst", sub_directorate=None, department="Credit Operations")
    assessment = create(ra)
    ra.put(
        f"{ASSESSMENTS}/{assessment['id']}",
        json={"signoffs": [{"role": "acknowledged_by_unit", "signer_id": user_id(RINA)}]},
    )
    row = db.session.scalar(
        db.select(RaSignoff).where(
            RaSignoff.assessment_id == assessment["id"], RaSignoff.role == "acknowledged_by_unit"
        )
    )
    assert row is not None
    assert row.sub_directorate == "Credit Operations"


# --- How RA works ------------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "place", "licom"), [("head_office", "head office", "LICOM"),
                                                     ("branch", "branch", "NRSOH")])  # fmt: skip
def test_how_ra_works_is_a_statement_of_each_version_one_step_per_line(ra, kind, place, licom):
    formula = ra.get("/api/ra/formula", query_string={"kind": kind}).json
    steps = formula["how_ra_works_en"].split("\n")
    assert steps[0] == (
        f"Details: pick the reason first, then the {place}, the assessment date and the {licom}."
    )
    assert steps[-1] == "The assessor reviews the RA every year."
    assert len(steps) == 7
    admin = as_user(ra, ALAN, BCM_ADMIN)
    version = draft(admin, kind)
    url = f"{VERSIONS}/{version['code']}/texts?kind={kind}"
    saved = admin.put(url, json={"how_ra_works_en": "Details: pick the reason.\nThen rate."})
    assert saved.status_code == 200, saved.json
    assert saved.json["how_ra_works_en"] == "Details: pick the reason.\nThen rate."
    assert "how_ra_works_en" in saved.json["stored_texts"]
    cleared = admin.put(url, json={"how_ra_works_en": ""})
    assert cleared.json["how_ra_works_en"] == texts.DEFAULTS[kind]["how_ra_works_en"]


# --- finding a new building's address on the map -----------------------------------------------


@pytest.fixture
def geocoder(app, monkeypatch):
    """Geoapify's geocoding, faked: `results` is what it answers, `calls` every query sent."""
    app.config["GEOAPIFY_API_KEY"] = "test-geoapify-key"
    monkeypatch.setattr(emergency_places, "now", lambda: NIGHT)
    state: dict = {"results": [], "calls": [], "fail": None}

    def fake(request, timeout):
        assert 0 < timeout <= 30
        url = urlsplit(request.full_url)
        assert url.path.endswith("/geocode/search")
        state["calls"].append({key: value[0] for key, value in parse_qs(url.query).items()})
        if state["fail"]:
            raise state["fail"]
        return Answer(json.dumps({"results": state["results"]}).encode())

    monkeypatch.setattr(geoapify, "urlopen", fake)
    return state


def test_an_address_is_found_in_indonesia_and_counts_one_credit(ra, geocoder):
    geocoder["results"] = [
        {"formatted": "Jl. Jend. Sudirman Kav. 25, Jakarta Selatan", "lat": -6.2, "lon": 106.8},
        {"formatted": "no coordinates"},
        {"formatted": "far off", "lat": 200, "lon": 0},
    ]
    found = ra.get(SEARCH, query_string={"q": "  Jl. Jend.   Sudirman Kav. 25 "})
    assert found.status_code == 200, found.json
    assert found.json["items"] == [
        {"label": "Jl. Jend. Sudirman Kav. 25, Jakarta Selatan", "lat": -6.2, "lng": 106.8}
    ]
    sent = geocoder["calls"][0]
    assert sent["text"] == "Jl. Jend. Sudirman Kav. 25, Indonesia"
    assert sent["filter"] == "countrycode:id"
    assert emergency_places.credits_today() == 1
    # Nothing typed: nothing asked.
    assert ra.get(SEARCH, query_string={"q": "  "}).json == {"items": []}
    assert len(geocoder["calls"]) == 1


def test_the_address_search_says_what_to_do_when_it_cannot_search(ra, geocoder, app):
    geocoder["fail"] = TimeoutError("timed out")
    down = ra.get(SEARCH, query_string={"q": "Sudirman"})
    assert down.status_code == 503
    assert "Place the pin on the map" in down.json["message"]
    app.config["GEOAPIFY_DAILY_CREDITS"] = emergency_places.credits_today()
    used_up = ra.get(SEARCH, query_string={"q": "Sudirman"})
    assert (used_up.status_code, used_up.json["message"]) == (
        503,
        "Address searches are used up for today. Place the pin on the map, or type its"
        " coordinates.",
    )
    app.config["GEOAPIFY_API_KEY"] = ""
    off = ra.get(SEARCH, query_string={"q": "Sudirman"})
    assert off.status_code == 503
    assert off.json["message"].startswith("Searching addresses isn't available.")
    # The key never shows in what the user sees.
    assert "test-geoapify-key" not in down.get_data(as_text=True)


def test_the_address_search_needs_the_location_read_permission(ra):
    reader = as_user(ra, RINA, ("scca_user",))
    assert reader.get(SEARCH, query_string={"q": "Sudirman"}).status_code == 403
