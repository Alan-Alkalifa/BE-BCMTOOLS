"""Nearby emergency places from OpenStreetMap: the query sent to Overpass, how its tags become a
contact, the 7 day cache, the daily limit, errors, the settings in Sites configuration and the
OpenStreetMap reference kept with a contact. Overpass is faked: nothing reaches the internet."""

import io
import json
import threading
import time
import urllib.error
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs

import pytest

from app.extensions import db
from app.models import AuditEvent, RaNearbyCache, RaNearbyUsage
from app.services.ra import nearby
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 12, 1, 3, 0)
TODAY = date(2026, 12, 1)
# The building's pin.
LAT, LNG = -6.244700, 106.801400
URL = "/api/ra/nearby-emergency"
SETTINGS = "/api/admin/sites-config/nearby-emergency"
AGENT = "BCM Tools (CIMB Niaga) bcm@example.co.id"


def node(osm_id: int, amenity: str, north: float, **tags) -> dict:
    """A node `north` degrees north of the pin (0.01 degree is about 1.1 km)."""
    return {
        "type": "node",
        "id": osm_id,
        "lat": LAT + north,
        "lon": LNG,
        "tags": {"amenity": amenity, **tags},
    }


ELEMENTS = [
    # Out of order on purpose: the answer is sorted by distance.
    node(2, "hospital", 0.02, name="RS Dua"),
    node(
        1, "hospital", 0.01, name="RS Satu", phone="(021) 111 2222",
        **{"addr:street": "Jl. Sehat", "addr:housenumber": "1", "addr:subdistrict": "Gunung",
           "addr:district": "Kebayoran Baru", "addr:city": "Jakarta Selatan",
           "addr:postcode": "12120"},
    ),
    node(3, "hospital", 0.03, official_name="RS Tiga Resmi",
         **{"contact:phone": "+62 21 333"}),
    node(4, "hospital", 0.035, name="RS Empat"),
    # No name: left out, however near.
    node(5, "hospital", 0.001, operator="Nobody"),
    {
        "type": "way", "id": 6, "center": {"lat": LAT - 0.012, "lon": LNG},
        "tags": {"amenity": "police", "name:id": "Polsek Kebayoran",
                 "emergency:phone": "110", "addr:district": "Kebayoran Baru"},
    },
    {
        "type": "relation", "id": 7, "center": {"lat": LAT + 0.015, "lon": LNG},
        "tags": {"amenity": "fire_station", "name": "Damkar Selatan"},
    },
    # Outside the 5 km radius (a large area that reaches into it).
    node(8, "fire_station", 0.06, name="Damkar Jauh"),
    # Another amenity, and a way without a centre.
    node(9, "pharmacy", 0.001, name="Apotek"),
    {"type": "way", "id": 10, "tags": {"amenity": "police", "name": "Tanpa posisi"}},
]  # fmt: skip


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def overpass(monkeypatch, app):
    """The faked Overpass: `requests` are what was sent; `error` or `answer` change it."""
    app.config["OVERPASS_USER_AGENT"] = AGENT
    state: dict = {"requests": [], "error": None, "answer": {"elements": ELEMENTS}}

    def fake(request, timeout):
        assert timeout == 30
        state["requests"].append(request)
        if state["error"]:
            raise state["error"]
        return Answer(json.dumps(state["answer"]).encode())

    monkeypatch.setattr(nearby, "urlopen", fake)
    monkeypatch.setattr(nearby, "now", lambda: AT)
    monkeypatch.setattr(nearby, "local_today", lambda: TODAY)
    return state


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def at(client, lat=LAT, lng=LNG):
    return client.get(URL, query_string={"lat": lat, "lng": lng})


def test_one_query_asks_for_the_three_kinds_and_says_who_asks(ra, overpass):
    assert at(ra).status_code == 200
    (request,) = overpass["requests"]
    assert request.full_url == "https://overpass-api.de/api/interpreter"
    assert request.get_method() == "POST"
    assert request.get_header("User-agent") == AGENT
    query = parse_qs(request.data.decode())["data"][0]
    around = "(around:5000,-6.2447,106.8014);"
    assert query == (
        "[out:json][timeout:25];("
        f'nwr["amenity"="hospital"]{around}'
        f'nwr["amenity"="police"]{around}'
        f'nwr["amenity"="fire_station"]{around}'
        ");out center tags;"
    )


def test_the_nearest_places_of_each_kind_read_from_the_tags(ra, overpass):
    body = at(ra).json
    assert (body["enabled"], body["radius_km"], body["per_kind"], body["cached"]) == (
        True, 5.0, 3, False,
    )  # fmt: skip
    assert body["attribution"]["url"] == "https://www.openstreetmap.org/copyright"
    kinds = body["kinds"]
    # Nearest first, three per kind; the one without a name is left out.
    assert [place["name"] for place in kinds["hospital"]] == [
        "RS Satu", "RS Dua", "RS Tiga Resmi",
    ]  # fmt: skip
    assert kinds["hospital"][0] == {
        "name": "RS Satu",
        "phone": "(021) 111 2222",
        "address": "Jl. Sehat 1, Gunung, Jakarta Selatan 12120",
        "latitude": LAT + 0.01,
        "longitude": LNG,
        "distance_km": 1.1,
        "osm_type": "node",
        "osm_id": 1,
        "osm_ref": "node/1",
        "url": "https://www.openstreetmap.org/node/1",
    }
    # A phone or address OpenStreetMap doesn't have stays empty.
    assert (kinds["hospital"][1]["phone"], kinds["hospital"][1]["address"]) == ("", "")
    assert kinds["hospital"][2]["phone"] == "+62 21 333"
    (police,) = kinds["police"]
    assert (police["name"], police["phone"], police["address"], police["osm_ref"]) == (
        "Polsek Kebayoran", "110", "Kebayoran Baru", "way/6",
    )  # fmt: skip
    # Outside the radius isn't listed.
    assert [place["osm_ref"] for place in kinds["fire_brigade"]] == ["relation/7"]


def test_an_answer_is_kept_7_days_per_position(ra, overpass, monkeypatch):
    at(ra)
    # The same position to 4 decimals (about 11 m).
    again = at(ra, LAT + 0.00001, LNG - 0.00001).json
    assert len(overpass["requests"]) == 1 and again["cached"] is True
    assert db.session.query(RaNearbyCache).count() == 1
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=6))
    at(ra)
    assert len(overpass["requests"]) == 1
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=8))
    assert at(ra).json["cached"] is False
    assert len(overpass["requests"]) == 2
    at(ra, LAT + 0.001, LNG)
    assert len(overpass["requests"]) == 3


def test_after_the_daily_limit_only_the_cache_answers(app, ra, overpass, monkeypatch):
    app.config["OVERPASS_DAILY_LIMIT"] = 2
    at(ra)
    at(ra, LAT + 0.001, LNG)
    refused = at(ra, LAT + 0.002, LNG)
    assert refused.status_code == 429
    assert refused.json["message"] == "Nearby places can't be looked up again today."
    # A cached position still answers, an old copy too.
    assert at(ra).status_code == 200
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=8))
    stale = at(ra)
    assert stale.status_code == 200 and stale.json["cached"] is True
    assert len(overpass["requests"]) == 2
    assert db.session.get(RaNearbyUsage, TODAY).calls == 2
    # The next day it asks again.
    monkeypatch.setattr(nearby, "local_today", lambda: TODAY + timedelta(days=1))
    assert at(ra, LAT + 0.002, LNG).status_code == 200


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError("timed out"),
        TimeoutError(),
        urllib.error.HTTPError("u", 429, "Too Many Requests", hdrs=None, fp=None),
        urllib.error.HTTPError("u", 504, "Gateway Timeout", hdrs=None, fp=None),
    ],
)
def test_a_failed_call_is_a_503_that_never_blocks_saving(ra, overpass, failure):
    overpass["error"] = failure
    response = at(ra)
    assert response.status_code == 503
    assert response.json["message"] == "OpenStreetMap can't be reached right now."
    assert db.session.query(RaNearbyCache).count() == 0
    location = create_location(ra, latitude=LAT, longitude=LNG)
    saved = ra.put(
        f"/api/ra/locations/{location['id']}/contacts",
        json={"contacts": [{"kind": "police", "name": "Polsek", "phone": "110",
                            "address": "Jl. A"}]},
    )  # fmt: skip
    assert saved.status_code == 200


def test_a_call_that_hangs_is_given_up_after_the_timeout_in_all(app, ra, overpass, monkeypatch):
    """urllib's timeout applies to each address of a host in turn, longer than gunicorn lets a
    request run: the whole call has one limit."""
    app.config["OVERPASS_TIMEOUT_SECONDS"] = 0.05
    released = threading.Event()

    def hanging(request, timeout):
        released.wait(5)
        raise TimeoutError

    monkeypatch.setattr(nearby, "urlopen", hanging)
    started = time.monotonic()
    response = at(ra)
    released.set()
    assert response.status_code == 503 and time.monotonic() - started < 2


def test_a_query_cut_short_is_not_kept(ra, overpass):
    overpass["answer"] = {"elements": [], "remark": "runtime error: Query timed out"}
    assert at(ra).status_code == 503
    assert db.session.query(RaNearbyCache).count() == 0


def test_a_saved_building_is_looked_up_at_its_pin(ra, overpass):
    location = create_location(ra, latitude=LAT, longitude=LNG)
    url = f"/api/ra/locations/{location['id']}/nearby-emergency"
    assert ra.get(url).json["kinds"]["hospital"][0]["name"] == "RS Satu"
    unpinned = create_location(ra, name="No pin")
    response = ra.get(f"/api/ra/locations/{unpinned['id']}/nearby-emergency")
    assert response.status_code == 422 and "latitude" in response.json["details"]
    assert ra.get("/api/ra/locations/999/nearby-emergency").status_code == 404


@pytest.mark.parametrize("query", [{}, {"lat": "x", "lng": 1}, {"lat": 91, "lng": 1},
                                   {"lat": "nan", "lng": 1}, {"lat": 1}])  # fmt: skip
def test_a_position_must_be_two_real_coordinates(ra, overpass, query):
    assert ra.get(URL, query_string=query).status_code == 422
    assert overpass["requests"] == []


def test_the_lookup_needs_the_location_read_permission(ra, overpass):
    sign_in(ra, RINA, roles=("scca_user",))
    assert at(ra).status_code == 403
    assert overpass["requests"] == []


def test_the_settings_change_the_radius_and_count_and_are_audited(ra, overpass):
    assert ra.get(SETTINGS).json == {
        "enabled": True,
        "radius_km": 5.0,
        "per_kind": 3,
        "daily_limit": 100,
        "calls_today": 0,
        "source": "Places from OpenStreetMap",
        "source_url": "https://www.openstreetmap.org/copyright",
    }
    saved = ra.put(SETTINGS, json={"enabled": True, "radius_km": 10, "per_kind": 1})
    assert saved.status_code == 200 and saved.json["radius_km"] == 10.0
    body = at(ra).json
    assert "around:10000," in parse_qs(overpass["requests"][0].data.decode())["data"][0]
    assert [len(body["kinds"][kind]) for kind in ("hospital", "police", "fire_brigade")] == [
        1, 1, 1,
    ]  # fmt: skip
    assert ra.get(SETTINGS).json["calls_today"] == 1
    event = db.session.query(AuditEvent).filter_by(
        event="ra.nearby_emergency_settings_updated"
    ).one()  # fmt: skip
    assert event.detail["changed"] == {
        "radius_km": {"from": 5.0, "to": 10.0},
        "per_kind": {"from": 3, "to": 1},
    }


@pytest.mark.parametrize(
    ("change", "field"),
    [({"radius_km": 0.5}, "radius_km"), ({"radius_km": 26}, "radius_km"),
     ({"per_kind": 0}, "per_kind"), ({"per_kind": 11}, "per_kind")],
)  # fmt: skip
def test_the_settings_stay_in_range(ra, change, field):
    response = ra.put(SETTINGS, json=change)
    assert response.status_code == 422 and field in response.json["details"]


def test_switched_off_nothing_is_asked(ra, overpass):
    ra.put(SETTINGS, json={"enabled": False})
    body = at(ra).json
    assert body["enabled"] is False and body["kinds"]["hospital"] == []
    assert overpass["requests"] == []


def test_the_settings_need_the_sites_configuration_permissions(ra):
    sign_in(ra, RINA, roles=("viewer",))
    assert ra.get(SETTINGS).status_code == 403
    assert ra.put(SETTINGS, json={"enabled": False}).status_code == 403


def test_a_contact_keeps_the_openstreetmap_place_it_came_from(ra):
    location = create_location(ra)
    url = f"/api/ra/locations/{location['id']}"
    contact = {"kind": "hospital", "name": "RS Satu", "phone": "111", "address": "Jl. Sehat"}
    saved = ra.put(f"{url}/contacts", json={"contacts": [{**contact, "osm_ref": "node/1"}]})
    assert saved.status_code == 200 and saved.json["contacts"][0]["osm_ref"] == "node/1"
    assert ra.get(url).json["contacts"][0]["osm_ref"] == "node/1"
    typed = ra.put(f"{url}/contacts", json={"contacts": [contact]})
    assert typed.json["contacts"][0]["osm_ref"] is None
    bad = ra.put(f"{url}/contacts", json={"contacts": [{**contact, "osm_ref": "node/x"}]})
    assert bad.status_code == 422
