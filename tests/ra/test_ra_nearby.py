"""Nearby emergency places: the Geoapify Places API and its Overpass fallback, how an answer
becomes a contact, the 7 day cache, the daily limit, errors, the settings in Sites configuration
and the reference kept with a contact. Both services are faked: nothing reaches the internet.
The Geoapify answer is a trimmed real one (tests/data/geoapify_places_jakarta.json)."""

import http.client
import io
import json
import logging
import threading
import time
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.config import load_config
from app.extensions import db
from app.models import AuditEvent, RaNearbyCache, RaNearbyUsage
from app.services.ra import geoapify, nearby, overpass
from app.services.ra.places import without_name
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 12, 1, 3, 0)
TODAY = date(2026, 12, 1)
# The building's pin (Overpass tests) and the position the saved Geoapify answer is around.
LAT, LNG = -6.244700, 106.801400
JAKARTA = {"lat": -6.2088, "lng": 106.8456}
URL = "/api/ra/nearby-emergency"
SETTINGS = "/api/admin/ra-config/nearby-emergency"
AGENT = "BCM Tools (CIMB Niaga) bcm@example.co.id"
KEY = "test-geoapify-key-0000"
UNREACHABLE = "Nearby places can't be looked up right now."
REAL = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "geoapify_places_jakarta.json").read_text(
        encoding="utf-8"
    )
)


def node(osm_id: int, amenity: str, north: float, **tags) -> dict:
    """An Overpass node `north` degrees north of the pin (0.01 degree is about 1.1 km)."""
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


def failure(code: int) -> urllib.error.HTTPError:
    # The address of a real one holds the key.
    return urllib.error.HTTPError(
        f"https://api.geoapify.com/v2/places?apiKey={KEY}", code, "No", hdrs=None, fp=None
    )


@pytest.fixture
def services(monkeypatch, app):
    """Both providers faked. `geoapify` and `overpass` are the requests each got; `fail` (an
    error to raise) and `elements` / `features` change what they answer."""
    app.config["OVERPASS_USER_AGENT"] = AGENT
    state: dict = {
        "geoapify": [],
        "overpass": [],
        "fail": {},
        "elements": ELEMENTS,
        "features": REAL["features"],
        # Failures for single Geoapify categories.
        "fail_category": {},
    }

    def fake_geoapify(request, timeout):
        assert 0 < timeout <= 15
        state["geoapify"].append(request)
        category = parse_qs(urlsplit(request.full_url).query)["categories"][0]
        error = state["fail_category"].get(category) or state["fail"].get("geoapify")
        if isinstance(error, bytes):
            return Answer(error)
        if error:
            raise error
        features = [
            item for item in state["features"] if category in item["properties"]["categories"]
        ]
        return Answer(json.dumps({"type": "FeatureCollection", "features": features}).encode())

    def fake_overpass(request, timeout):
        assert 0 < timeout <= 30
        state["overpass"].append(request)
        error = state["fail"].get("overpass")
        if isinstance(error, dict):
            return Answer(json.dumps(error).encode())
        if error:
            raise error
        return Answer(json.dumps({"elements": state["elements"]}).encode())

    monkeypatch.setattr(geoapify, "urlopen", fake_geoapify)
    monkeypatch.setattr(overpass, "urlopen", fake_overpass)
    monkeypatch.setattr(nearby, "now", lambda: AT)
    monkeypatch.setattr(nearby, "local_today", lambda: TODAY)
    monkeypatch.setitem(nearby._refused, "logged", False)
    return state


@pytest.fixture
def keyed(app, services):
    app.config["GEOAPIFY_API_KEY"] = KEY
    return services


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def at(client, lat=LAT, lng=LNG):
    return client.get(URL, query_string={"lat": lat, "lng": lng})


def jakarta(client):
    return client.get(URL, query_string=JAKARTA)


def used() -> int:
    row = db.session.get(RaNearbyUsage, TODAY)
    db.session.expire_all()
    return row.calls if row else 0


# --- Geoapify ----------------------------------------------------------------------------------


def test_geoapify_is_asked_once_per_kind_with_the_longitude_first(ra, keyed):
    assert jakarta(ra).status_code == 200
    asked = [urlsplit(request.full_url) for request in keyed["geoapify"]]
    assert {f"{url.scheme}://{url.netloc}{url.path}" for url in asked} == {
        "https://api.geoapify.com/v2/places"
    }
    queries = [{key: value[0] for key, value in parse_qs(url.query).items()} for url in asked]
    assert [query.pop("categories") for query in queries] == [
        "healthcare.hospital", "service.police", "service.fire_station",
    ]  # fmt: skip
    # Three times the places per kind (some have no name), longitude before latitude.
    assert (
        queries
        == [
            {
                "filter": "circle:106.8456,-6.2088,5000",
                "bias": "proximity:106.8456,-6.2088",
                "limit": "9",
                "lang": "id",
                "apiKey": KEY,
            }
        ]
        * 3
    )
    assert keyed["overpass"] == []


def test_a_request_never_asks_for_more_than_one_credit_of_places(ra, keyed):
    ra.put(SETTINGS, json={"per_kind": 10})
    jakarta(ra)
    assert {parse_qs(urlsplit(r.full_url).query)["limit"][0] for r in keyed["geoapify"]} == {"20"}


def test_a_real_answer_becomes_contacts_nearest_first(ra, keyed):
    body = jakarta(ra).json
    assert (body["source"], body["cached"]) == ("geoapify", False)
    assert body["attribution"] == {
        "text": "Places from OpenStreetMap, via Geoapify",
        "licence": "© OpenStreetMap contributors",
        "url": "https://www.openstreetmap.org/copyright",
        "provider": "Powered by Geoapify",
        "provider_url": "https://www.geoapify.com/",
    }
    kinds = body["kinds"]
    # Three per kind, the places with a name, phone and address first, each group nearest first:
    # "RS AGUNG" and "RS K" have no phone, so they come after (and past the three). The nearest
    # fire station has no name and is left out.
    assert [(place["name"], place["distance_km"]) for place in kinds["hospital"]] == [
        ("RSIA Tambak", 0.4), ("RSIA Brawijaya Saharjo", 1.8), ("Rumah Sakit MMC", 1.9),
    ]  # fmt: skip
    assert all(place["complete"] for place in kinds["hospital"])
    assert [place["name"] for place in kinds["police"]] == [
        "SubSektor Manggarai", "Polsek Senen", "Polsek Matraman",
    ]  # fmt: skip
    assert not any(place["complete"] for place in kinds["police"])
    assert [place["name"] for place in kinds["fire_brigade"]] == [
        "Pos Pemadam Casablanca", "Suku Dinas Kebakaran Matraman Jakarta Timur",
    ]  # fmt: skip
    tambak = kinds["hospital"][0]
    assert tambak == {
        "id": tambak["id"],
        "name": "RSIA Tambak",
        "phone": "+62212303444",
        "address": "Jalan Tambak, Menteng, Jakarta Pusat 10320, Indonesia",
        "also_refs": [],
        "latitude": -6.206253,
        "longitude": 106.848603,
        "osm_type": "node",
        "osm_id": 6249775451,
        "distance_km": 0.4,
        "osm_ref": "osm:node/6249775451",
        "url": "https://www.openstreetmap.org/node/6249775451",
        "complete": True,
    }
    # What Geoapify doesn't give stays empty.
    assert kinds["police"][0]["phone"] == ""
    casablanca = kinds["fire_brigade"][0]
    assert casablanca["osm_ref"].startswith("osm:way/") and "/way/" in casablanca["url"]


def feature(name: str, **properties) -> dict:
    return {
        "type": "Feature",
        "properties": {
            "name": name, "lat": -6.209, "lon": 106.846, "distance": 50,
            "categories": ["healthcare", "healthcare.hospital"], "place_id": "51abc",
            "datasource": {"raw": {}}, **properties,
        },
    }  # fmt: skip


def test_the_phone_name_and_address_come_from_whichever_field_holds_them(app):
    raw = {"osm_type": "r", "osm_id": 9}
    items = geoapify.parse(
        [
            feature("A", contact={"phone": "1"}, datasource={"raw": {**raw, "phone": "2"}}),
            feature("B", datasource={"raw": {**raw, "contact:phone": "3"}}),
            feature("C", datasource={"raw": {**raw, "emergency:phone": "4"}}),
            feature("", datasource={"raw": {**raw, "name:id": "Dari tag"}}),
            feature("", datasource={"raw": {**raw, "official_name": "Resmi"}}),
            feature("D", address_line1="Jl. Satu", address_line2="Jakarta"),
            feature("E", formatted="E, Jl. Dua", address_line1="ignored"),
            # Left out: no name anywhere, another category, nothing to know it by.
            feature(""),
            feature("Apotek", categories=["healthcare", "healthcare.pharmacy"]),
            feature("Anon", place_id=None),
        ]
    )
    assert [(item["name"], item["phone"], item["address"]) for item in items] == [
        ("A", "1", ""), ("B", "3", ""), ("C", "4", ""), ("Dari tag", "", ""),
        ("Resmi", "", ""), ("D", "", "Jl. Satu, Jakarta"), ("E", "", "E, Jl. Dua"),
    ]  # fmt: skip
    assert items[0]["osm_type"] == "relation" and items[0]["kind"] == "hospital"


def test_a_place_without_an_osm_element_is_known_by_geoapifys_id(ra, keyed):
    keyed["features"] = [feature("RS Tanpa OSM", distance=None, lat=-6.2178, lon=106.8456)]
    (hospital,) = jakarta(ra).json["kinds"]["hospital"]
    assert (hospital["osm_ref"], hospital["url"], hospital["osm_type"]) == (
        "geoapify:51abc", None, None,
    )  # fmt: skip
    # Without Geoapify's distance, the straight line from the pin.
    assert hospital["distance_km"] == 1.0


# --- one entry per place -----------------------------------------------------------------------


def located(name: str, osm_id: int, metres: int, category="healthcare.hospital", **properties):
    """A Geoapify feature `metres` north of the Jakarta position."""
    return feature(
        name,
        categories=[category],
        distance=metres,
        lat=JAKARTA["lat"] + metres / 111_195,
        lon=JAKARTA["lng"],
        place_id=f"51{osm_id}",
        datasource={"raw": {"osm_type": "n", "osm_id": osm_id}},
        **properties,
    )


def test_same_named_records_close_together_are_one_place(ra, keyed):
    keyed["features"] = [
        located("RS Mayapada", 1, 100),
        located("Rumah Sakit Mayapada", 2, 150, contact={"phone": "150"},
                formatted="Rumah Sakit Mayapada, Jl. Satu, Jakarta"),
        located("RS. MAYAPADA", 3, 200, contact={"phone": "999"}),
        # A different hospital with a similar name, and the same name far away.
        located("RSIA Mayapada", 4, 210),
        located("RS Mayapada", 5, 600),
        # The same name of another kind stays.
        located("RS Mayapada", 6, 110, category="service.police"),
    ]  # fmt: skip
    ra.put(SETTINGS, json={"per_kind": 10})
    kinds = jakarta(ra).json["kinds"]
    assert [(place["name"], place["osm_ref"]) for place in kinds["hospital"]] == [
        ("RS Mayapada", "osm:node/1"),
        ("RSIA Mayapada", "osm:node/4"),
        ("RS Mayapada", "osm:node/5"),
    ]
    first = kinds["hospital"][0]
    # The nearest stays, takes what it lacked and remembers the others' references.
    assert (first["phone"], first["address"], first["also_refs"]) == (
        "150", "Jl. Satu, Jakarta", ["osm:node/2", "osm:node/3"],
    )  # fmt: skip
    assert [place["osm_ref"] for place in kinds["police"]] == ["osm:node/6"]


def test_merging_happens_before_the_places_are_counted(ra, keyed):
    keyed["features"] = [
        located("RS Satu", 1, 100), located("RS SATU", 2, 110), located("RS Dua", 3, 300),
        located("RS Tiga", 4, 400), located("RS Empat", 5, 500),
    ]  # fmt: skip
    names = [place["name"] for place in jakarta(ra).json["kinds"]["hospital"]]
    assert names == ["RS Satu", "RS Dua", "RS Tiga"]


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("RS Agung, Jalan Padang, Jakarta", "Jalan Padang, Jakarta"),
        ("rs agung,Jalan Padang", "Jalan Padang"),
        ("RS Agung", ""),
        ("Jalan Padang, Jakarta", "Jalan Padang, Jakarta"),
        # Another name that only starts the same way.
        ("RS Agung Raya, Jalan Padang", "RS Agung Raya, Jalan Padang"),
    ],
)
def test_the_places_name_is_dropped_from_the_front_of_its_address(address, expected):
    assert without_name(address, "RS Agung") == expected


# --- the fallback to Overpass ------------------------------------------------------------------


def test_without_a_key_overpass_answers(ra, services):
    body = at(ra).json
    assert body["source"] == "overpass" and services["geoapify"] == []
    assert body["attribution"] == {
        "text": "Places from OpenStreetMap",
        "licence": "© OpenStreetMap contributors",
        "url": "https://www.openstreetmap.org/copyright",
    }
    assert len(services["overpass"]) == 1


@pytest.mark.parametrize(
    "error",
    [
        failure(429),
        failure(500),
        failure(503),
        TimeoutError(),
        urllib.error.URLError(OSError(101, "Network is unreachable")),
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        b"<html>Bad gateway</html>",
    ],
)
def test_overpass_answers_when_geoapify_cannot(ra, keyed, caplog, error):
    keyed["fail"]["geoapify"] = error
    with caplog.at_level(logging.WARNING):
        body = at(ra).json
    assert body["source"] == "overpass"
    assert [place["name"] for place in body["kinds"]["police"]] == ["Polsek Kebayoran"]
    # One try at Geoapify, then Overpass; the log names the provider and why, never the key.
    assert len(keyed["geoapify"]) == 1 and len(keyed["overpass"]) == 1
    assert "Geoapify not read: " in caplog.text and KEY not in caplog.text
    assert used() == 1


def test_the_log_says_why_geoapify_was_not_read(ra, keyed, caplog):
    keyed["fail"]["geoapify"] = failure(429)
    with caplog.at_level(logging.WARNING):
        at(ra)
    assert "Geoapify not read: HTTP 429" in caplog.messages


@pytest.mark.parametrize("code", [401, 403])
def test_a_refused_key_is_not_hidden_by_overpass_and_is_logged_once(ra, keyed, caplog, code):
    keyed["fail"]["geoapify"] = failure(code)
    with caplog.at_level(logging.WARNING):
        first = at(ra)
        second = at(ra, LAT + 0.01, LNG)
    assert (first.status_code, second.status_code) == (503, 503)
    assert first.json == {"error": "service_unavailable", "message": UNREACHABLE}
    assert keyed["overpass"] == [] and used() == 0
    refused = [line for line in caplog.messages if "Geoapify refused the API key" in line]
    assert refused == [f"Geoapify refused the API key (HTTP {code})"]
    assert KEY not in caplog.text and KEY not in first.get_data(as_text=True)


def test_another_client_error_is_not_retried(ra, keyed, caplog):
    keyed["fail"]["geoapify"] = failure(400)
    with caplog.at_level(logging.WARNING):
        assert at(ra).status_code == 503
    assert keyed["overpass"] == [] and "Geoapify not read: HTTP 400" in caplog.messages


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError(f"bad address https://api.geoapify.com/?apiKey={KEY}"),
        http.client.InvalidURL(f"URL can't contain control characters. apiKey={KEY}"),
    ],
)
def test_the_key_reaches_no_log_even_when_an_error_names_the_address(ra, keyed, caplog, error):
    keyed["fail"] = {"geoapify": error, "overpass": TimeoutError()}
    with caplog.at_level(logging.DEBUG):
        response = at(ra)
    assert response.status_code == 503
    assert KEY not in caplog.text and KEY not in response.get_data(as_text=True)


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("timed out"),
        TimeoutError(),
        failure(429),
        failure(504),
        {"elements": [], "remark": "runtime error: Query timed out"},
    ],
)
def test_no_provider_is_a_503_that_never_blocks_saving(ra, keyed, error):
    keyed["fail"] = {"geoapify": failure(502), "overpass": error}
    response = at(ra)
    assert response.status_code == 503
    assert response.json["message"] == UNREACHABLE
    assert db.session.query(RaNearbyCache).count() == 0
    location = create_location(ra, latitude=LAT, longitude=LNG)
    saved = ra.put(
        f"/api/ra/locations/{location['id']}/contacts",
        json={"contacts": [{"kind": "police", "name": "Polsek", "phone": "110",
                            "address": "Jl. A"}]},
    )  # fmt: skip
    assert saved.status_code == 200


def test_a_call_that_hangs_is_given_up_after_the_timeout_in_all(app, ra, keyed, monkeypatch):
    """urllib's timeout applies to each address of a host in turn, longer than gunicorn lets a
    request run: each call has one limit."""
    app.config["GEOAPIFY_TIMEOUT_SECONDS"] = app.config["OVERPASS_TIMEOUT_SECONDS"] = 0.05
    released = threading.Event()

    def hanging(request, timeout):
        released.wait(5)
        raise TimeoutError

    monkeypatch.setattr(geoapify, "urlopen", hanging)
    monkeypatch.setattr(overpass, "urlopen", hanging)
    started = time.monotonic()
    response = at(ra)
    released.set()
    assert response.status_code == 503 and time.monotonic() - started < 3


# --- the daily limit ---------------------------------------------------------------------------


def test_only_answered_calls_count_against_the_day(ra, keyed):
    keyed["fail"] = {"geoapify": TimeoutError(), "overpass": TimeoutError()}
    for step in range(3):
        assert at(ra, LAT + step * 0.01, LNG).status_code == 503
    assert used() == 0
    # Overpass answering counts one; Geoapify counts each kind's request.
    keyed["fail"] = {"geoapify": failure(500)}
    at(ra)
    assert used() == 1
    keyed["fail"] = {}
    jakarta(ra)
    assert used() == 4


def test_a_lookup_that_fails_partway_counts_what_was_answered(ra, keyed):
    keyed["fail_category"] = {"service.fire_station": failure(429)}
    body = jakarta(ra).json
    # Two Geoapify requests answered, then the whole lookup goes to Overpass.
    assert body["source"] == "overpass" and used() == 3


def test_after_the_daily_limit_only_the_cache_answers(app, ra, services, monkeypatch):
    app.config["NEARBY_DAILY_LIMIT"] = 2

    def far(step: int) -> float:
        # 33 km apart: nothing the table holds is within 5 km, so each lookup goes live.
        return LAT + 0.3 * step

    at(ra, far(1))
    at(ra, far(2))
    refused = at(ra, far(3))
    assert refused.status_code == 429
    assert refused.json["message"] == "Nearby places can't be looked up again today."
    # A cached position still answers, an old copy too.
    assert at(ra, far(1)).status_code == 200
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=8))
    stale = at(ra, far(1))
    assert stale.status_code == 200 and stale.json["cached"] is True
    assert len(services["overpass"]) == 2 and used() == 2
    # The next day it asks again.
    monkeypatch.setattr(nearby, "local_today", lambda: TODAY + timedelta(days=1))
    assert at(ra, far(3)).status_code == 200


def test_the_table_answers_without_a_lookup_once_it_holds_each_kind(ra, services):
    assert at(ra).status_code == 200
    assert len(services["overpass"]) == 1
    # A pin 110 m away finds the three kinds in the table: no second call.
    nearer = at(ra, LAT + 0.001, LNG).json
    assert len(services["overpass"]) == 1 and used() == 1
    assert nearer["cached"] is False and nearer["kinds"]["hospital"]


@pytest.mark.parametrize(
    ("environment", "limit"),
    [
        ({}, 1000),
        ({"OVERPASS_DAILY_LIMIT": "100"}, 100),
        ({"NEARBY_DAILY_LIMIT": "500", "OVERPASS_DAILY_LIMIT": "100"}, 500),
    ],
)
def test_the_daily_limit_setting_and_its_older_name(monkeypatch, environment, limit):
    for name in ("NEARBY_DAILY_LIMIT", "OVERPASS_DAILY_LIMIT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    assert load_config()["NEARBY_DAILY_LIMIT"] == limit


# --- the cache ---------------------------------------------------------------------------------


def test_an_answer_is_kept_7_days_per_position_with_its_source(ra, keyed, monkeypatch):
    # No fire station in the answer: that kind is always empty in the table, so each lookup
    # goes to the cache (or, when it is old, to Geoapify).
    keyed["features"] = [
        item
        for item in REAL["features"]
        if "service.fire_station" not in item["properties"]["categories"]
    ]
    jakarta(ra)
    # The same position to 4 decimals (about 11 m).
    again = ra.get(URL, query_string={"lat": -6.208801, "lng": 106.845601}).json
    assert len(keyed["geoapify"]) == 3
    assert (again["cached"], again["source"]) == (True, "geoapify")
    assert db.session.query(RaNearbyCache).one().source == "geoapify"
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=6))
    jakarta(ra)
    assert len(keyed["geoapify"]) == 3
    monkeypatch.setattr(nearby, "now", lambda: AT + timedelta(days=8))
    assert jakarta(ra).json["cached"] is False
    assert len(keyed["geoapify"]) == 6
    # More places per kind need a new answer.
    ra.put(SETTINGS, json={"per_kind": 5})
    jakarta(ra)
    assert len(keyed["geoapify"]) == 9


def test_an_answer_kept_from_overpass_still_says_so(app, ra, services):
    # No fire station, so the table never has all three kinds and the cache answers.
    services["elements"] = [
        element for element in ELEMENTS if element.get("tags", {}).get("amenity") != "fire_station"
    ]
    at(ra)
    app.config["GEOAPIFY_API_KEY"] = KEY
    body = at(ra).json
    assert (body["source"], body["cached"]) == ("overpass", True)
    assert services["geoapify"] == []


# --- Overpass --------------------------------------------------------------------------------


def test_one_overpass_query_asks_for_the_three_kinds_and_says_who_asks(ra, services):
    assert at(ra).status_code == 200
    (request,) = services["overpass"]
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


def test_overpass_places_read_from_the_tags_nearest_first(ra, services):
    body = at(ra).json
    assert (body["enabled"], body["radius_km"], body["per_kind"]) == (True, 5.0, 3)
    kinds = body["kinds"]
    # Nearest first, three per kind; the one without a name is left out.
    assert [place["name"] for place in kinds["hospital"]] == [
        "RS Satu", "RS Dua", "RS Tiga Resmi",
    ]  # fmt: skip
    assert kinds["hospital"][0] == {
        "id": kinds["hospital"][0]["id"],
        "complete": True,
        "name": "RS Satu",
        "phone": "(021) 111 2222",
        "address": "Jl. Sehat 1, Gunung, Jakarta Selatan 12120",
        "latitude": LAT + 0.01,
        "longitude": LNG,
        "osm_type": "node",
        "osm_id": 1,
        "distance_km": 1.1,
        "osm_ref": "osm:node/1",
        "also_refs": [],
        "url": "https://www.openstreetmap.org/node/1",
    }
    # A phone or address OpenStreetMap doesn't have stays empty.
    assert (kinds["hospital"][1]["phone"], kinds["hospital"][1]["address"]) == ("", "")
    assert kinds["hospital"][2]["phone"] == "+62 21 333"
    (police,) = kinds["police"]
    assert (police["name"], police["phone"], police["address"], police["osm_ref"]) == (
        "Polsek Kebayoran", "110", "Kebayoran Baru", "osm:way/6",
    )  # fmt: skip
    # Outside the radius isn't listed.
    assert [place["osm_ref"] for place in kinds["fire_brigade"]] == ["osm:relation/7"]


# --- the building, permissions and settings ----------------------------------------------------


def test_a_saved_building_is_looked_up_at_its_pin(ra, services):
    location = create_location(ra, latitude=LAT, longitude=LNG)
    url = f"/api/ra/locations/{location['id']}/nearby-emergency"
    assert ra.get(url).json["kinds"]["hospital"][0]["name"] == "RS Satu"
    unpinned = create_location(ra, name="No pin")
    response = ra.get(f"/api/ra/locations/{unpinned['id']}/nearby-emergency")
    assert response.status_code == 422 and "latitude" in response.json["details"]
    assert ra.get("/api/ra/locations/999/nearby-emergency").status_code == 404


@pytest.mark.parametrize("query", [{}, {"lat": "x", "lng": 1}, {"lat": 91, "lng": 1},
                                   {"lat": "nan", "lng": 1}, {"lat": 1}])  # fmt: skip
def test_a_position_must_be_two_real_coordinates(ra, services, query):
    assert ra.get(URL, query_string=query).status_code == 422
    assert services["overpass"] == []


def test_the_lookup_needs_the_location_read_permission(ra, keyed):
    sign_in(ra, RINA, roles=("scca_user",))
    assert at(ra).status_code == 403
    assert keyed["geoapify"] == keyed["overpass"] == []


def test_the_settings_show_the_source_and_todays_calls_but_never_the_key(app, ra, services):
    settings = ra.get(SETTINGS).json
    assert settings == {
        "enabled": True,
        "radius_km": 5.0,
        "per_kind": 3,
        "daily_limit": 1000,
        "calls_today": 0,
        "source": "OpenStreetMap Overpass (no Geoapify key)",
        "key_set": False,
        "source_url": "https://www.openstreetmap.org/copyright",
    } | {"emergency": settings["emergency"], "sites_places": settings["sites_places"]}
    assert settings["emergency"]["night_credits"] == 1000
    app.config["GEOAPIFY_API_KEY"] = KEY
    jakarta(ra)
    response = ra.get(SETTINGS)
    assert (response.json["source"], response.json["key_set"], response.json["calls_today"]) == (
        "Geoapify", True, 3,
    )  # fmt: skip
    assert KEY not in response.get_data(as_text=True)


def test_the_settings_change_the_radius_and_count_and_are_audited(ra, services):
    saved = ra.put(SETTINGS, json={"enabled": True, "radius_km": 10, "per_kind": 1})
    assert saved.status_code == 200 and saved.json["radius_km"] == 10.0
    body = at(ra).json
    assert "around:10000," in parse_qs(services["overpass"][0].data.decode())["data"][0]
    assert [len(body["kinds"][kind]) for kind in ("hospital", "police", "fire_brigade")] == [
        1, 1, 1,
    ]  # fmt: skip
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


def test_switched_off_nothing_is_asked(ra, keyed):
    ra.put(SETTINGS, json={"enabled": False})
    body = at(ra).json
    assert body["enabled"] is False and body["kinds"]["hospital"] == []
    assert keyed["geoapify"] == keyed["overpass"] == []


def test_the_settings_need_the_ra_configuration_permissions(ra):
    sign_in(ra, RINA, roles=("viewer",))
    assert ra.get(SETTINGS).status_code == 403
    assert ra.put(SETTINGS, json={"enabled": False}).status_code == 403


# --- the reference kept with a contact ---------------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    ["node/1", "osm:node/6249775451", "osm:relation/7", "geoapify:" + "5f" * 90],
)
def test_a_contact_keeps_the_place_it_came_from(ra, reference):
    location = create_location(ra)
    url = f"/api/ra/locations/{location['id']}"
    contact = {"kind": "hospital", "name": "RS Satu", "phone": "111", "address": "Jl. Sehat"}
    saved = ra.put(f"{url}/contacts", json={"contacts": [{**contact, "osm_ref": reference}]})
    assert saved.status_code == 200, saved.json
    assert ra.get(url).json["contacts"][0]["osm_ref"] == reference
    typed = ra.put(f"{url}/contacts", json={"contacts": [contact]})
    assert typed.json["contacts"][0]["osm_ref"] is None


@pytest.mark.parametrize(
    "reference", ["node/x", "osm:area/1", "geoapify:", "geoapify:a b", "geoapify:" + "a" * 250]
)
def test_a_reference_in_another_shape_is_refused(ra, reference):
    location = create_location(ra)
    response = ra.put(
        f"/api/ra/locations/{location['id']}/contacts",
        json={"contacts": [{"kind": "police", "name": "P", "phone": "110", "address": "A",
                            "osm_ref": reference}]},
    )  # fmt: skip
    assert response.status_code == 422
