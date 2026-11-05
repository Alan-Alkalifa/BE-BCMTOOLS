"""flask ra seed-buildings: five dummy head office buildings with every tab filled in."""

import pytest

from app.cli import ra_reset_buildings, ra_seed_buildings
from app.extensions import db
from app.models import RaDivision, RaLocation
from app.services.ra import demo, sample_buildings
from tests.conftest import ALAN, sign_in
from tests.ra.ra_seed import seed_ra_formula


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def test_every_tab_of_the_five_buildings_is_filled_in(ra, caplog):
    made = sample_buildings.seed()
    # No "waiting for approval" email: they are approved right away.
    assert "Email" not in caplog.text
    assert len(made) == 5
    for location in made:
        detail = ra.get(f"/api/ra/locations/{location.id}").json
        assert detail["name"].startswith("DUMMY ")
        assert detail["kind"] == "head_office" and detail["is_active"]
        assert detail["approval"]["status"] == "approved"
        # Details and organization, and the map pin.
        for field in (
            "address",
            "province",
            "city",
            "district",
            "zip_code",
            "directorate",
            "sub_directorate",
            "org_group",
            "org_level",
            "division",
            "department",
            "latitude",
            "longitude",
        ):
            assert detail[field] not in (None, ""), field
        # Every kind of emergency contact, with its address or floor.
        kinds = {contact["kind"] for contact in detail["contacts"]}
        assert kinds == {"floor_warden", "hospital", "police", "fire_brigade", "other"}
        # Occupants picked from the division list, taking its MTD.
        assert len(detail["occupants"]) >= 3
        assert all(unit["division_id"] and unit["mtd"] for unit in detail["occupants"])
        # Every recovery team and every call tree level.
        teams = {member["team"] for member in detail["recovery_team"]}
        assert teams == {
            "location_recovery_team",
            "damage_assessment_team",
            "emergency_response_team",
            "core_support_team",
        }
        assert {entry["level"] for entry in detail["call_tree"]} == {1, 2, 3}

    # Ready for a New building RA: on the map, with no RA yet.
    pins = {row["name"] for row in ra.get("/api/ra/map").json["places"]}
    assert {location.name for location in made} <= pins
    assert all(location.assessments == [] for location in made)


def test_seeding_twice_is_refused_and_reset_removes_only_the_dummies(ra, app):
    sample_buildings.seed()
    with pytest.raises(sample_buildings.SampleError):
        sample_buildings.seed()
    divisions = db.session.scalar(db.select(db.func.count()).select_from(RaDivision))

    runner = app.test_cli_runner()
    result = runner.invoke(ra_seed_buildings, ["--reset"])
    assert result.exit_code == 0, result.output
    assert "Removed 5 dummy buildings." in result.output
    assert result.output.count("DUMMY ") == 5
    # The divisions were reused, not added again.
    assert db.session.scalar(db.select(db.func.count()).select_from(RaDivision)) == divisions

    # The demo data stays apart: reset-demo keeps the dummies, reset-buildings keeps the demo.
    assert demo.reset()["locations"] == 0
    result = runner.invoke(ra_reset_buildings)
    assert "Removed 5 dummy buildings." in result.output
    assert db.session.scalar(db.select(db.func.count()).select_from(RaLocation)) == 0
