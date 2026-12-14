"""What SPAPM's Sites app pulls from BCM Tools: the key, the buildings with their details and
latest RA, deleted ones flagged, and the hazards of the active configurations."""

from app.extensions import db
from app.models import RaContact, RaLocation
from app.services.ra import sites_export
from tests.conftest import ALAN, sign_in
from tests.ra.ra_seed import sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location

URL = "/api/integrations/sites/buildings"
KEY = "s3cret-sites-sync-key-0123456789"


def test_the_sites_app_pulls_buildings_and_hazards_with_the_key(signed_in, app, monkeypatch):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    kept = create_location(
        signed_in,
        name="KC Bekasi",
        city="Kota Bekasi",
        latitude=-6.2349,
        longitude=106.9896,
        onsite_capacity=120,
        evacuee_allowance=30,
    )
    gone = create_location(signed_in, name="KC Lama", city="Kota Bogor")
    db.session.add(
        RaContact(location_id=kept["id"], kind="police", seq=1, name="Polsek", phone="110")
    )
    db.session.get(RaLocation, gone["id"]).deleted_at = db.func.now()
    db.session.commit()
    client = app.test_client()  # no session: the key is the only way in

    assert client.get(URL).status_code == 404  # no key set: the endpoint doesn't exist
    monkeypatch.setitem(app.config, "SITES_SYNC_KEY", KEY)
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers={"X-Sites-Sync-Key": "wrong"}).status_code == 401
    answer = client.get(URL, headers={"X-Sites-Sync-Key": KEY})
    assert answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store"
    data = answer.json
    assert data["format"] == sites_export.FORMAT
    buildings = {row["id"]: row for row in data["buildings"]}
    bekasi = buildings[kept["id"]]
    assert (bekasi["name"], bekasi["city"], bekasi["latitude"]) == (
        "KC Bekasi",
        "Kota Bekasi",
        -6.2349,
    )
    # The Sites app shows the evacuees it can receive; FORMAT stays 1 (additive).
    assert (bekasi["onsite_capacity"], bekasi["evacuee_allowance"]) == (120, 30)
    assert data["format"] == 1
    assert buildings[gone["id"]]["evacuee_allowance"] == 0  # never empty: 0 receives nobody
    assert bekasi["contacts"] == [
        {
            "seq": 1,
            "kind": "police",
            "name": "Polsek",
            "phone": "110",
            "group_name": None,
            "floor": None,
            "address": None,
        }
    ]
    assert (bekasi["latest_ra"], bekasi["current_ra"], bekasi["deleted_at"]) == (None, None, None)
    assert buildings[gone["id"]]["deleted_at"] is not None
    assert "requested_by_id" not in bekasi  # its own users
    head_office = data["hazards"]["head_office"]
    codes = [
        hazard["code"] for category in head_office["categories"] for hazard in category["hazards"]
    ]
    assert "H01" in codes and codes == sorted(codes, key=lambda code: int(code[1:]))


def test_each_building_carries_its_latest_and_current_ra(signed_in, app, monkeypatch):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    made = create(signed_in)
    signed_in.put(f"{ASSESSMENTS}/{made['id']}/ratings", json={"ratings": sample_ratings_body()})
    monkeypatch.setitem(app.config, "SITES_SYNC_KEY", KEY)
    data = app.test_client().get(URL, headers={"X-Sites-Sync-Key": KEY}).json
    building = next(row for row in data["buildings"] if row["id"] == made["location"]["id"])
    assert building["latest_ra"]["id"] == made["id"] and building["latest_ra"]["status"] == "draft"
    current = building["current_ra"]
    assert current["id"] == made["id"]  # no approved RA yet: the latest
    rated = {code: row for code, row in current["ratings"].items() if row["residual_level"]}
    assert rated and set(next(iter(rated.values()))) == set(sites_export.RATING_FIELDS)
