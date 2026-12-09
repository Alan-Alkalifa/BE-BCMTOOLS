"""The emergency places table (services/ra/emergency_places.py): the night read of each city from
Geoapify, the credits it shares with the live lookup, a BCM Administrator's corrections, the export
the Sites app pulls and the Sites admin's corrections pulled back. Geoapify and the Sites app are
never called: fake `urlopen`s answer as they do."""

import io
import json
import logging
import urllib.error
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.models import (
    AuditEvent,
    Permission,
    RaEmergencyPlace,
    RaEmergencyPlaceArea,
    RaGeoapifyUsage,
    RaLocation,
    Role,
)
from app.services.ra import admin_config, emergency_places, geoapify, nearby, sites_places
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

KEY = "test-geoapify-key-0000"
SITES = "https://sites-api.example.co.id"
SHARED = "sample-shared-key-2026"
# 02:00 WIB on 9 Dec 2026 (inside the night window) and 13:00 WIB the same day.
NIGHT = datetime(2026, 12, 8, 19, 0)
NOON = datetime(2026, 12, 9, 6, 0)
BANDUNG = "32.73"
BOGOR = "32.71"
SURABAYA = "35.78"
PLACES_URL = "/api/ra/nearby-emergency"
CONFIG = "/api/admin/ra-config/nearby-emergency"
PIN = {"lat": -6.9175, "lng": 107.6191}


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def feature(name, osm_id, kind="hospital", phone="", address="", lat=-6.9175, lon=107.6191):
    category = {
        "hospital": "healthcare.hospital",
        "police": "service.police",
        "fire_brigade": "service.fire_station",
    }[kind]
    properties = {
        "name": name,
        "lat": lat,
        "lon": lon,
        "formatted": f"{name}, {address}" if address else name,
        "categories": [category.split(".")[0], category],
        "place_id": f"pid{osm_id}",
        "datasource": {"raw": {"osm_id": osm_id, "osm_type": "n"}},
    }
    if phone:
        properties["contact"] = {"phone": phone}
    return {"type": "Feature", "properties": properties}


def full(name, osm_id, **fields):
    """A place with a name, phone and address: a complete one."""
    return feature(name, osm_id, phone="022 111 2222", address="Jl. Asia Afrika 1", **fields)


def failure(code, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError(
        f"https://api.geoapify.com/v2/places?apiKey={KEY}", code, "No", hdrs=headers, fp=None
    )


@pytest.fixture
def geo(app, monkeypatch):
    """Geoapify, faked. `boundaries` maps a geocoding text to the boundary it gives, `features` a
    boundary's place id to its places; `calls` is every request as (path, query); `fail` is an
    error raised for the places requests."""
    app.config["GEOAPIFY_API_KEY"] = KEY
    monkeypatch.setattr(emergency_places, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(emergency_places, "now", lambda: NIGHT)
    monkeypatch.setattr(nearby, "now", lambda: NIGHT)
    state: dict = {
        "boundaries": {},
        "features": {},
        "calls": [],
        "fail": None,
        "pages": [],
        "live": [],
    }

    def fake(request, timeout):
        assert 0 < timeout <= 30
        url = urlsplit(request.full_url)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        state["calls"].append((url.path, query))
        if url.path.endswith("/geocode/search"):
            found = next(
                (
                    box
                    for text, box in state["boundaries"].items()
                    if query["text"].startswith(text)
                ),
                None,
            )
            results = [] if found is None else [found]
            return Answer(json.dumps({"results": results}).encode())
        if state["fail"]:
            raise state["fail"]
        where = query["filter"]
        if where.startswith("circle:"):
            # The live lookup of a pin: one request per kind.
            kind = query["categories"]
            live = [f for f in state["live"] if kind in f["properties"]["categories"]]
            return Answer(json.dumps({"features": live}).encode())
        assert where.startswith("place:"), where
        items = state["features"].get(where[6:], [])
        offset, limit = int(query["offset"]), int(query["limit"])
        page = items[offset : offset + limit]
        state["pages"].append(len(page))
        return Answer(json.dumps({"type": "FeatureCollection", "features": page}).encode())

    monkeypatch.setattr(geoapify, "urlopen", fake)
    return state


def boundary(place_id):
    return {
        "place_id": place_id,
        "result_type": "city",
        "bbox": {"lon1": 107.5, "lat1": -7.0, "lon2": 107.7, "lat2": -6.8},
    }


@pytest.fixture
def bandung(geo):
    """Kota Bandung and Kota Bogor have a boundary; Bandung has two hospitals and a station."""
    geo["boundaries"] = {
        "Kota Bandung": boundary("bandung"),
        "Kota Bogor": boundary("bogor"),
        "Kota Surabaya": boundary("surabaya"),
    }
    geo["features"] = {
        "bandung": [
            full("RS Hasan Sadikin", 1),
            full("RS Santo Borromeus", 2),
            full("Polsek Sumur Bandung", 3, kind="police"),
        ],
        "bogor": [full("RS Salak", 10, lat=-6.59, lon=106.8)],
        "surabaya": [full("RS Soetomo", 20, lat=-7.26, lon=112.75)],
    }
    return geo


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def area(key):
    emergency_places.ensure_areas()
    return db.session.scalar(db.select(RaEmergencyPlaceArea).filter_by(key=key))


def place(osm_ref):
    db.session.expire_all()
    return db.session.scalar(db.select(RaEmergencyPlace).filter_by(osm_ref=osm_ref))


def usage():
    db.session.expire_all()
    return db.session.get(RaGeoapifyUsage, emergency_places.local_today(NIGHT))


def read(key=BANDUNG, **fields):
    return emergency_places.run(NIGHT, key=key, **fields)


def building(client, city="Kota Bandung", province="Jawa Barat", **fields):
    name = f"Gedung {len(db.session.scalars(db.select(RaLocation.id)).all()) + 1}"
    return create_location(client, name, city=city, province=province, **fields)


# --- the cities --------------------------------------------------------------------------------


def test_every_regency_and_city_is_an_area_and_a_building_city_that_matches_none_gets_one(ra):
    assert emergency_places.ensure_areas() == 514
    bandung = area(BANDUNG)
    assert (bandung.city, bandung.province) == ("Kota Bandung", "Jawa Barat")
    building(ra, city="Kota Bogor", province="Jawa Barat", regency_code=BOGOR)
    # By code, "Kota Adm. Jakarta Selatan" or "KOTA BANDUNG" are the regency or city, not a new one.
    building(ra, city="KOTA ADM. JAKARTA SELATAN", province="DKI Jakarta")
    building(ra, city="Kota Baru Mandiri", province="Jawa Barat")
    assert emergency_places.ensure_areas() == 515
    custom = db.session.scalars(
        db.select(RaEmergencyPlaceArea).where(RaEmergencyPlaceArea.key.like("city:%"))
    ).all()
    assert [(item.city, item.province) for item in custom] == [("Kota Baru Mandiri", "Jawa Barat")]
    # Running it again changes nothing.
    assert emergency_places.ensure_areas() == 515


def test_a_city_is_found_by_its_code_or_by_its_name_as_it_is_written(ra):
    emergency_places.ensure_areas()
    for city, code, key in [
        ("anything", BOGOR, BOGOR),
        ("Kota Bogor", None, BOGOR),
        ("Kabupaten Bogor", None, "32.01"),
        ("KAB. BOGOR", None, "32.01"),
        ("Kota Adm. Jakarta Selatan", None, "31.74"),
        ("Bogor", None, BOGOR),
    ]:
        found = emergency_places.area_for("Jawa Barat", city, code)
        assert found is not None and found.key == key, (city, code)
    assert emergency_places.area_for("Jawa Barat", "   ") is None
    # A typed city that matches none makes no area unless it is a building's.
    assert emergency_places.area_for("X", "Kota Fiktif", create_custom=False) is None


# --- reading a city ----------------------------------------------------------------------------


def test_a_city_is_geocoded_once_and_its_places_are_read_in_pages(bandung, monkeypatch):
    monkeypatch.setattr(emergency_places, "PAGE_LIMIT", 2)
    result = read()
    assert (result.areas, result.places, result.credits) == (1, 3, 3)
    geocoding = [call for call in bandung["calls"] if call[0].endswith("/geocode/search")]
    assert [query["text"] for _, query in geocoding] == ["Kota Bandung, Jawa Barat, Indonesia"]
    query = geocoding[0][1]
    assert (query["type"], query["filter"], query["format"]) == ("city", "countrycode:id", "json")
    # Two places, then the last one: a page with fewer than the limit ends the read.
    assert bandung["pages"] == [2, 1]
    asked = [query for path, query in bandung["calls"] if not path.endswith("/geocode/search")]
    assert [(q["offset"], q["limit"]) for q in asked] == [("0", "2"), ("2", "2")]
    assert asked[0]["categories"] == "healthcare.hospital,service.police,service.fire_station"
    assert asked[0]["filter"] == "place:bandung"
    kept = area(BANDUNG)
    assert (kept.geoapify_place_id, kept.places, kept.error, kept.credits) == (
        "bandung",
        3,
        None,
        3,
    )
    assert kept.read_at == NIGHT and kept.bbox["lon1"] == 107.5
    assert usage().credits == 3 and usage().night == 3
    # Read again, the boundary is not asked again.
    bandung["calls"].clear()
    area(BANDUNG).due = True
    db.session.commit()
    read()
    assert not any(path.endswith("/geocode/search") for path, _ in bandung["calls"])


def test_a_page_costs_one_credit_for_every_20_places_returned(bandung):
    bandung["features"]["bandung"] = [full(f"RS {n}", 100 + n) for n in range(45)]
    result = read()
    # 1 for the geocoding, 3 for 45 places (20, 20 and 5).
    assert (result.places, result.credits, usage().credits) == (45, 4, 4)


def test_the_read_writes_geoapifys_columns_and_never_the_admins(bandung):
    read()
    row = place("osm:node/1")
    row.name, row.phone, row.notes, row.status = (
        "RSHS (corrected)",
        "022 999",
        "Ask for A&E",
        "hidden",
    )
    row.verified_by_name, row.admin_source = "Rina", "sites"
    row.admin_updated_at = row.verified_at = NIGHT - timedelta(days=1)
    row.src_phone = "old"
    db.session.commit()
    bandung["features"]["bandung"][0] = full("RS Hasan Sadikin Bandung", 1)
    area(BANDUNG).due = True
    db.session.commit()
    read()
    row = place("osm:node/1")
    assert row.src_name == "RS Hasan Sadikin Bandung" and row.src_phone == "022 111 2222"
    assert (row.name, row.phone, row.notes, row.status) == (
        "RSHS (corrected)", "022 999", "Ask for A&E", "hidden",
    )  # fmt: skip
    assert (row.verified_by_name, row.admin_source) == ("Rina", "sites")
    assert row.admin_updated_at == NIGHT - timedelta(days=1)
    assert (row.category, row.last_seen_at) == ("hospital", NIGHT)


def test_a_place_missing_from_a_full_read_is_marked_and_never_deleted(bandung):
    read()
    gone = bandung["features"]["bandung"].pop(1)
    area(BANDUNG).due = True
    db.session.commit()
    later = NIGHT + timedelta(days=30)
    emergency_places.run(later, key=BANDUNG)
    missing = place("osm:node/2")
    assert missing.missing_since == later and place("osm:node/1").missing_since is None
    assert db.session.query(RaEmergencyPlace).count() == 3
    # Seen again, it is no longer missing.
    bandung["features"]["bandung"].append(gone)
    area(BANDUNG).due = True
    db.session.commit()
    emergency_places.run(later + timedelta(days=30), key=BANDUNG)
    assert (
        place("osm:node/2").missing_since is None
        and db.session.query(RaEmergencyPlace).count() == 3
    )


def test_records_of_one_place_a_few_metres_apart_are_one(bandung):
    bandung["features"]["bandung"] = [
        feature("RS Mayapada", 1, lat=-6.9175, lon=107.6191),
        full("Rumah Sakit Mayapada", 2, lat=-6.91751, lon=107.61911),
        full("RS Mayapada", 3, lat=-6.95, lon=107.65),
    ]
    read()
    refs = {row.osm_ref: row for row in db.session.scalars(db.select(RaEmergencyPlace))}
    # "RS" is "Rumah Sakit": the first two are one hospital and take what the first lacked.
    assert sorted(refs) == ["osm:node/1", "osm:node/3"]
    assert refs["osm:node/1"].src_phone == "022 111 2222"


def test_a_city_geoapify_doesnt_know_is_recorded_and_not_asked_again_for_a_week(bandung):
    bandung["boundaries"].clear()
    result = read()
    assert result.areas == 0 and result.credits == 1
    kept = area(BANDUNG)
    assert (kept.error, kept.read_at, kept.tried_at) == (emergency_places.NO_BOUNDARY, None, NIGHT)
    assert emergency_places.queue(NIGHT + timedelta(days=6), key=BANDUNG) == []
    assert [
        item.key for item in emergency_places.queue(NIGHT + timedelta(days=8), key=BANDUNG)
    ] == [BANDUNG]


def test_a_place_without_an_openstreetmap_element_is_kept_by_geoapifys_own_id(bandung):
    item = full("Klinik Baru", 5)
    item["properties"]["datasource"] = {"raw": {}}
    bandung["features"]["bandung"] = [item]
    read()
    assert place("geoapify:pid5").src_name == "Klinik Baru"


# --- the order, the window and the credits -----------------------------------------------------


def test_cities_are_read_with_buildings_first_then_the_never_read_then_the_oldest(ra):
    emergency_places.ensure_areas()
    building(ra, city="Kota Surabaya", province="Jawa Timur", regency_code=SURABAYA)
    fresh, old, older = area(BANDUNG), area("32.72"), area("32.74")
    fresh.read_at = NIGHT - timedelta(days=2)
    old.read_at = NIGHT - timedelta(days=40)
    older.read_at = NIGHT - timedelta(days=90)
    area("32.75").read_at, area("32.75").due = NIGHT - timedelta(days=1), True
    db.session.commit()
    order = [item.key for item in emergency_places.queue(NIGHT)]
    assert order[0] == SURABAYA
    never = order[1 : order.index("32.74")]
    assert BANDUNG not in order and SURABAYA not in never
    # Then the stale ones, the oldest first, and the one marked due.
    assert order[-3:] == ["32.74", "32.72", "32.75"]
    assert all(area(key).read_at is None for key in order[:-3])
    assert emergency_places.queue(NIGHT, urgent_only=True)[0].key == SURABAYA
    assert [item.key for item in emergency_places.queue(NIGHT, urgent_only=True)] == [SURABAYA]


def test_the_night_read_runs_from_1_to_5_wib_and_spends_at_most_the_night_credits(bandung, ra):
    emergency_places.ensure_areas()
    for key in (BANDUNG, BOGOR, SURABAYA):
        area(key).read_at = None
    for item in db.session.scalars(db.select(RaEmergencyPlaceArea)):
        if item.key not in (BANDUNG, BOGOR, SURABAYA):
            item.read_at = NIGHT
    settings = admin_config.settings()
    settings.emergency_night_credits = 28
    db.session.commit()
    # Outside the window nothing is read (no building asks for an urgent read).
    assert emergency_places.run_if_due(NOON, scheduled=True) is None
    assert bandung["calls"] == []
    # At 05:00 WIB the window is over.
    assert emergency_places.run_if_due(datetime(2026, 12, 8, 22, 0), scheduled=True) is None
    result = emergency_places.run_if_due(NIGHT, scheduled=True)
    # Each city costs 2 credits; a page may cost 25, so the third city stops before its page.
    assert (result.mode, result.areas) == ("night", 2)
    assert "used up" in result.stopped
    assert usage().night == 5 and usage().credits == 5 and usage().urgent == 0
    assert area(SURABAYA).geoapify_place_id == "surabaya" and area(SURABAYA).read_at is None
    assert admin_config.settings().emergency_read_at == NIGHT


def test_a_never_read_city_with_a_building_is_read_at_any_hour_from_the_urgent_credits(bandung, ra):
    emergency_places.ensure_areas()
    db.session.execute(db.update(RaEmergencyPlaceArea).values(read_at=NIGHT))
    db.session.commit()
    assert emergency_places.run_if_due(NOON, scheduled=True) is None
    area(BANDUNG).read_at = None
    db.session.commit()
    # Without a building the city waits for the night.
    assert emergency_places.run_if_due(NOON, scheduled=True) is None
    building(ra, regency_code=BANDUNG)
    result = emergency_places.run_if_due(NOON, scheduled=True)
    assert (result.mode, result.areas, result.places) == ("urgent", 1, 3)
    assert usage().urgent == 2 and usage().night == 0
    # Silent once nothing is due.
    assert emergency_places.run_if_due(NOON, scheduled=True) is None
    # Urgent credits of 0 hold it back.
    area(BOGOR).read_at = None
    building(ra, city="Kota Bogor", regency_code=BOGOR)
    admin_config.settings().emergency_urgent_credits = 0
    db.session.commit()
    assert emergency_places.run_if_due(NOON, scheduled=True) is None


def test_the_scheduled_read_is_off_in_tests_and_with_the_night_read_switched_off(bandung, ra):
    assert emergency_places.run_if_due(NIGHT) is None
    admin_config.settings().emergency_night_enabled = False
    db.session.commit()
    assert emergency_places.run_if_due(NIGHT, scheduled=True) is None
    assert bandung["calls"] == []


def test_the_day_never_passes_the_daily_credits(app, bandung):
    app.config["GEOAPIFY_DAILY_CREDITS"] = 30
    emergency_places.spend(10)
    admin_config.settings().emergency_night_credits = 1000
    db.session.commit()
    assert emergency_places.remaining("night") == 20
    # A page may cost 25 credits and only 20 are left: nothing is asked.
    result = read()
    assert result.areas == 0 and "used up" in result.stopped
    assert usage().credits == 11 and bandung["pages"] == []
    app.config["GEOAPIFY_DAILY_CREDITS"] = 100
    assert read().areas == 1 and usage().credits <= 100


def test_live_lookups_share_the_counter_and_are_never_held_back_by_it(app, ra, geo):
    app.config["GEOAPIFY_DAILY_CREDITS"] = 2
    geo["features"] = {}
    # The live lookup's three requests each cost a credit, past the daily credits too.
    from tests.ra import test_ra_nearby as live

    answered = live.REAL["features"]

    def fake(request, timeout):
        category = parse_qs(urlsplit(request.full_url).query)["categories"][0]
        features = [item for item in answered if category in item["properties"]["categories"]]
        return Answer(json.dumps({"features": features}).encode())

    from unittest import mock

    with mock.patch.object(geoapify, "urlopen", fake):
        response = ra.get(PLACES_URL, query_string=live.JAKARTA)
    assert response.status_code == 200
    assert usage().credits == 3 and usage().night == 0
    # The night read then has nothing left of the day.
    assert emergency_places.remaining("night") == 0
    assert read().areas == 0


def test_a_429_stops_the_run_and_the_next_waits_as_long_as_it_asked(bandung):
    bandung["fail"] = failure(429, "120")
    result = emergency_places.run(NIGHT, key=BANDUNG)
    assert result.areas == 0 and "wait" in result.stopped
    assert admin_config.settings().emergency_wait_until == NIGHT + timedelta(seconds=120)
    calls = len(bandung["calls"])
    # Within the wait nothing is asked; after it the read goes on.
    assert emergency_places.run(NIGHT + timedelta(seconds=60), key=BANDUNG).stopped.startswith(
        "waiting"
    )
    assert len(bandung["calls"]) == calls
    bandung["fail"] = None
    assert emergency_places.run(NIGHT + timedelta(seconds=121), key=BANDUNG).areas == 1


def test_a_429_without_retry_after_waits_15_minutes(bandung):
    bandung["fail"] = failure(429)
    emergency_places.run(NIGHT, key=BANDUNG)
    assert admin_config.settings().emergency_wait_until == NIGHT + timedelta(minutes=15)


def test_a_refused_key_stops_the_run_and_is_kept_as_the_error(bandung):
    bandung["fail"] = failure(401)
    result = emergency_places.run(NIGHT, key=BANDUNG)
    assert result.areas == 0 and "refused the key" in result.stopped
    status = emergency_places.status_view()
    assert "refused the key" in status["error"] and KEY not in json.dumps(status)
    assert admin_config.settings().emergency_wait_until == NIGHT + timedelta(hours=1)


def test_another_failure_is_kept_on_the_city_and_the_run_goes_on(bandung):
    bandung["fail"] = failure(500)
    result = emergency_places.run(NIGHT, key=BANDUNG)
    assert result.areas == 0 and len(result.errors) == 1 and result.stopped is None
    assert "HTTP 500" in area(BANDUNG).error and KEY not in area(BANDUNG).error
    assert [item.key for item in emergency_places.queue(NIGHT + timedelta(hours=7)) if item.error][
        :1
    ]


def test_without_a_key_nothing_is_read(app, ra):
    assert emergency_places.run(NIGHT).errors == ["Set GEOAPIFY_API_KEY first."]


def test_the_cli_reads_now_or_when_due_and_says_nothing_when_nothing_is(app, bandung, ra):
    app.config["EMERGENCY_PLACES_SCHEDULED"] = True
    emergency_places.ensure_areas()
    db.session.execute(
        db.update(RaEmergencyPlaceArea)
        .where(RaEmergencyPlaceArea.key != BANDUNG)
        .values(read_at=NIGHT)
    )
    db.session.commit()
    from unittest import mock

    with mock.patch.object(emergency_places, "now", lambda: NOON):
        quiet = app.test_cli_runner().invoke(args=["ra", "sync-emergency-places", "--if-due"])
    assert quiet.exit_code == 0 and quiet.output.strip() == ""
    now = app.test_cli_runner().invoke(args=["ra", "sync-emergency-places", "--city", BANDUNG])
    assert now.exit_code == 0, now.output
    assert "1 cities read, 3 places" in now.output


# --- the live lookup keeps what it finds -------------------------------------------------------


def live_places(monkeypatch, features):
    def fake(request, timeout):
        category = parse_qs(urlsplit(request.full_url).query)["categories"][0]
        return Answer(
            json.dumps(
                {"features": [f for f in features if category in f["properties"]["categories"]]}
            ).encode()
        )

    monkeypatch.setattr(geoapify, "urlopen", fake)


def test_every_place_a_live_lookup_returns_is_kept_in_the_area_of_the_forms_city(
    ra, geo, monkeypatch
):
    live_places(monkeypatch, [full("RS Live", 7), feature("Polsek Live", 8, kind="police")])
    ra.get(PLACES_URL, query_string={**PIN, "province": "Jawa Barat", "city": "Kota Bandung"})
    first = place("osm:node/7")
    assert (first.src_name, first.src_phone, first.area.key) == ("RS Live", "022 111 2222", BANDUNG)
    assert place("osm:node/8").src_phone is None
    # A correction an administrator made stays when the place is returned again.
    first.name, first.admin_updated_at = "RS Live (corrected)", NIGHT
    db.session.commit()
    live_places(monkeypatch, [full("RS Live Renamed", 7)])
    ra.put(CONFIG, json={"per_kind": 4})
    ra.get(PLACES_URL, query_string={**PIN, "lat": -6.9176, "city": "Kota Bandung"})
    kept = place("osm:node/7")
    assert kept.name == "RS Live (corrected)" and kept.src_name == "RS Live Renamed"


def test_a_form_city_that_matches_no_area_makes_none(ra, geo, monkeypatch):
    live_places(monkeypatch, [full("RS Live", 7)])
    ra.get(PLACES_URL, query_string={**PIN, "province": "Jawa Barat", "city": "Kota Fiktif"})
    assert place("osm:node/7").area_id is None
    assert (
        db.session.query(RaEmergencyPlaceArea)
        .filter(RaEmergencyPlaceArea.key.like("city:%"))
        .count()
        == 0
    )


# --- the pickers -------------------------------------------------------------------------------


def fill(client, **fields):
    """The table after one night read of Bandung and a user at its pin."""
    from tests.ra import test_ra_nearby as live  # noqa: F401

    read()
    for name, values in fields.items():
        row = place(name)
        for column, value in values.items():
            setattr(row, column, value)
        db.session.commit()


def test_with_a_pin_the_places_of_the_table_answer_without_a_lookup(ra, bandung):
    read()
    bandung["calls"].clear()
    body = ra.get(PLACES_URL, query_string=PIN).json
    assert [item["name"] for item in body["kinds"]["hospital"]] == [
        "RS Hasan Sadikin", "RS Santo Borromeus",
    ]  # fmt: skip
    assert [item["name"] for item in body["kinds"]["police"]] == ["Polsek Sumur Bandung"]
    # No fire station within the radius: one live lookup, kept and answered from the table.
    assert body["kinds"]["fire_brigade"] == [] and body["area"] is None
    assert len(bandung["calls"]) == 3


def test_a_kind_the_table_lacks_triggers_one_live_lookup_that_fills_it(ra, bandung, monkeypatch):
    read()
    live_places(monkeypatch, [full("Damkar Bandung", 30, kind="fire_brigade", lat=-6.92)])
    body = ra.get(PLACES_URL, query_string=PIN).json
    assert [item["name"] for item in body["kinds"]["fire_brigade"]] == ["Damkar Bandung"]
    assert (body["source"], body["cached"]) == ("geoapify", False)
    assert place("osm:node/30").src_name == "Damkar Bandung"


def test_complete_places_come_first_and_hidden_or_closed_ones_are_left_out(ra, bandung):
    bandung["features"]["bandung"] = [
        feature("RS Terdekat", 1, lat=-6.9176),
        full("RS Lengkap", 2, lat=-6.93),
        full("RS Tutup", 3, lat=-6.9177),
        full("RS Sembunyi", 4, lat=-6.9178),
        full("Damkar", 5, kind="fire_brigade"),
        full("Polsek", 6, kind="police"),
    ]
    fill(ra, **{"osm:node/3": {"status": "closed"}, "osm:node/4": {"status": "hidden"}})
    names = [
        item["name"] for item in ra.get(PLACES_URL, query_string=PIN).json["kinds"]["hospital"]
    ]
    assert names == ["RS Lengkap", "RS Terdekat"]
    # What an administrator fills in completes a place.
    row = place("osm:node/1")
    row.phone, row.address = "022 555", "Jl. Baru 2"
    db.session.commit()
    names = [
        item["name"] for item in ra.get(PLACES_URL, query_string=PIN).json["kinds"]["hospital"]
    ]
    assert names == ["RS Terdekat", "RS Lengkap"]


def test_the_shown_values_are_the_admins_when_set_else_geoapifys(ra, bandung):
    fill(ra, **{"osm:node/1": {"name": "RSHS", "phone": "022 000"}})
    hospitals = ra.get(PLACES_URL, query_string=PIN).json["kinds"]["hospital"]
    first = next(item for item in hospitals if item["osm_ref"] == "osm:node/1")
    assert (first["name"], first["phone"], first["address"]) == (
        "RSHS",
        "022 000",
        "Jl. Asia Afrika 1",
    )
    row = place("osm:node/1")
    assert emergency_places.shown(row)["name"] == "RSHS" and emergency_places.is_complete(row)
    row.phone = None
    row.src_phone = None
    assert not emergency_places.is_complete(row)


def test_without_a_pin_the_places_of_the_city_are_listed_by_name_without_distances(ra, bandung):
    bandung["features"]["bandung"] = [
        full("RS Zebra", 1),
        feature("RS Alfa", 2),
        full("RS Mawar", 3),
        full("RS Tutup", 4),
    ]
    fill(ra, **{"osm:node/4": {"status": "closed"}})
    query = {"province": "Jawa Barat", "city": "Kota Bandung"}
    body = ra.get(PLACES_URL, query_string=query).json
    hospitals = body["kinds"]["hospital"]
    # The complete ones first, each group by name.
    assert [item["name"] for item in hospitals] == ["RS Mawar", "RS Zebra", "RS Alfa"]
    assert all(item["distance_km"] is None for item in hospitals)
    assert body["area"] == {"province": "Jawa Barat", "city": "Kota Bandung", "read": True}
    assert [item["complete"] for item in hospitals] == [True, True, False]


def test_a_city_not_read_yet_says_so_instead_of_asking(ra, geo):
    body = ra.get(PLACES_URL, query_string={"province": "Jawa Barat", "city": "Kota Bandung"}).json
    assert body["area"] == {"province": "Jawa Barat", "city": "Kota Bandung", "read": False}
    assert all(not found for found in body["kinds"].values()) and geo["calls"] == []
    # A typed city that is no regency or city has no area either.
    other = ra.get(PLACES_URL, query_string={"city": "Kota Fiktif"}).json
    assert other["area"] == {"province": None, "city": "Kota Fiktif", "read": False}
    assert ra.get(PLACES_URL).status_code == 422


def test_the_lookup_takes_the_cities_code_so_it_works_before_the_building_is_saved(ra, bandung):
    read()
    body = ra.get(
        PLACES_URL, query_string={"city": "whatever it says", "regency_code": BANDUNG}
    ).json
    assert [item["name"] for item in body["kinds"]["hospital"]] == [
        "RS Hasan Sadikin", "RS Santo Borromeus",
    ]  # fmt: skip


def test_a_saved_buildings_lookup_uses_its_pin_and_its_city(ra, bandung):
    read()
    saved = building(ra, latitude=PIN["lat"], longitude=PIN["lng"], regency_code=BANDUNG)
    body = ra.get(f"/api/ra/locations/{saved['id']}/nearby-emergency").json
    assert [item["name"] for item in body["kinds"]["police"]] == ["Polsek Sumur Bandung"]


# --- a BCM Administrator's correction ----------------------------------------------------------


def make_role(code, *permissions):
    held = list(db.session.scalars(db.select(Permission).where(Permission.code.in_(permissions))))
    assert len(held) == len(permissions)
    db.session.add(Role(code=code, name=code, description="x", permissions=held))
    db.session.commit()


def url(row):
    return f"/api/ra/emergency-places/{row.id}"


def test_a_bcm_administrator_corrects_a_place_and_it_is_audited(ra, bandung):
    read()
    row = place("osm:node/1")
    before = (row.src_name, row.src_phone)
    response = ra.patch(
        url(row),
        json={"name": "RS Hasan Sadikin (RSHS)", "phone": "022 2034953", "notes": "Main A&E"},
    )
    assert response.status_code == 200, response.json
    body = response.json
    assert (body["name"], body["phone"], body["notes"]) == (
        "RS Hasan Sadikin (RSHS)", "022 2034953", "Main A&E",
    )  # fmt: skip
    row = place("osm:node/1")
    assert (row.src_name, row.src_phone) == before
    assert (row.admin_source, row.verified_by_name) == ("bcmtools", "Alan Alkalifa")
    assert row.admin_updated_at == row.verified_at == row.updated_at and row.admin_updated_at
    event = db.session.query(AuditEvent).filter_by(event="ra.emergency_place_updated").one()
    assert event.detail["before"] == {"name": None, "phone": None, "notes": None}
    assert event.detail["after"] == {
        "name": "RS Hasan Sadikin (RSHS)", "phone": "022 2034953", "notes": "Main A&E",
    }  # fmt: skip
    assert ra.get(url(row)).json["source"]["name"] == "RS Hasan Sadikin"


def test_hiding_marking_closed_and_restoring_a_place(ra, bandung):
    read()
    row = place("osm:node/1")
    assert ra.patch(url(row), json={"status": "hidden"}).json["status"] == "hidden"
    assert ra.patch(url(row), json={"status": "closed"}).json["status"] == "closed"
    assert ra.patch(url(row), json={"status": None}).json["status"] is None
    assert db.session.query(AuditEvent).filter_by(event="ra.emergency_place_updated").count() == 3
    assert ra.patch(url(row), json={"status": "gone"}).status_code == 422


def test_saving_nothing_new_writes_nothing(ra, bandung):
    read()
    row = place("osm:node/1")
    assert ra.patch(url(row), json={"name": "RS X"}).status_code == 200
    stamp = place("osm:node/1").admin_updated_at
    assert ra.patch(url(row), json={"name": "RS X"}).status_code == 200
    assert place("osm:node/1").admin_updated_at == stamp
    assert db.session.query(AuditEvent).filter_by(event="ra.emergency_place_updated").count() == 1


def test_an_empty_text_goes_back_to_geoapifys_value_and_text_is_cleaned(ra, bandung):
    read()
    row = place("osm:node/1")
    ra.patch(url(row), json={"name": "RS\x00 Baru​  ", "phone": "022\n 111"})
    assert (place("osm:node/1").name, place("osm:node/1").phone) == ("RS Baru", "022 111")
    body = ra.patch(url(row), json={"name": "", "phone": ""}).json
    assert (body["name"], body["phone"]) == ("RS Hasan Sadikin", "022 111 2222")
    assert ra.patch(url(row), json={"phone": "call us"}).status_code == 422


@pytest.mark.parametrize("permission", ["ra.manage", "ra_branch.manage"])
def test_each_module_manager_corrects_a_place_and_other_roles_cannot(ra, bandung, permission):
    read()
    row = place("osm:node/1")
    make_role("only_one", permission, "ra.access")
    sign_in(ra, RINA, roles=("only_one",))
    assert ra.patch(url(row), json={"notes": "ok"}).status_code == 200
    assert ra.get(url(row)).status_code == 200
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.patch(url(row), json={"notes": "no"}).status_code == 403
    assert ra.get(url(row)).status_code == 403
    assert place("osm:node/1").notes == "ok"
    assert ra.patch("/api/ra/emergency-places/99999", json={}).status_code in (403, 404)


def test_a_correction_changes_the_place_only_not_the_ra_or_the_buildings_contacts(ra, bandung):
    read()
    saved = building(ra, regency_code=BANDUNG)
    contact = {
        "kind": "hospital", "name": "RS Hasan Sadikin", "phone": "022 111 2222",
        "address": "Jl. Asia Afrika 1", "osm_ref": "osm:node/1",
    }  # fmt: skip
    assert (
        ra.put(
            f"/api/ra/locations/{saved['id']}/contacts", json={"contacts": [contact]}
        ).status_code
        == 200
    )
    ra.patch(url(place("osm:node/1")), json={"name": "RSHS", "phone": "022 000 0000"})
    kept = ra.get(f"/api/ra/locations/{saved['id']}").json["contacts"][0]
    assert (kept["name"], kept["phone"], kept["osm_ref"]) == (
        "RS Hasan Sadikin", "022 111 2222", "osm:node/1",
    )  # fmt: skip
    # The form can see the place now shows other values, to offer "Update from place".
    shown = ra.get("/api/ra/emergency-places", query_string=[("osm_ref", "osm:node/1")]).json
    (found,) = shown["places"]
    assert (
        shown["source"] == "geoapify" and "Powered by Geoapify" in shown["attribution"]["provider"]
    )
    assert (found["name"], found["phone"], found["complete"]) == ("RSHS", "022 000 0000", True)


def test_places_are_read_by_reference_a_few_at_a_time(ra, bandung):
    read()
    refs = [("osm_ref", "osm:node/1"), ("osm_ref", "osm:node/3"), ("osm_ref", "osm:node/999")]
    found = ra.get("/api/ra/emergency-places", query_string=refs).json["places"]
    assert sorted(item["osm_ref"] for item in found) == ["osm:node/1", "osm:node/3"]
    assert ra.get("/api/ra/emergency-places").status_code == 422
    many = [("osm_ref", f"osm:node/{n}") for n in range(60)]
    assert ra.get("/api/ra/emergency-places", query_string=many).status_code == 422
    sign_in(ra, RINA, roles=("scca_user",))
    assert ra.get("/api/ra/emergency-places", query_string=refs).status_code == 403


# --- what the Sites app pulls ------------------------------------------------------------------

EXPORT = "/api/integrations/sites/emergency-places"
HEADER = {"X-Sites-Sync-Key": SHARED}


def test_the_export_needs_the_shared_key(app, ra, bandung):
    read()
    assert ra.get(EXPORT).status_code == 404
    app.config["SITES_SYNC_KEY"] = SHARED
    assert ra.get(EXPORT).status_code == 401
    assert ra.get(EXPORT, headers={"X-Sites-Sync-Key": "wrong"}).status_code == 401
    response = ra.get(EXPORT, headers=HEADER)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"


def test_the_export_carries_both_sets_of_columns_and_the_city(app, ra, bandung):
    app.config["SITES_SYNC_KEY"] = SHARED
    read()
    ra.patch(url(place("osm:node/1")), json={"name": "RSHS", "status": "closed"})
    body = ra.get(EXPORT, headers=HEADER).json
    assert body["format"] == 1 and body["next_cursor"] is None and body["generated_at"]
    first = next(item for item in body["places"] if item["osm_ref"] == "osm:node/1")
    assert set(first) == {
        "id", "osm_ref", "category", "province", "city", "src_name", "src_address", "src_phone",
        "src_website", "latitude", "longitude", "first_seen_at", "last_seen_at", "missing_since",
        "name", "address", "phone", "notes", "status", "verified_by_name", "verified_at",
        "admin_updated_at", "admin_source", "updated_at",
    }  # fmt: skip
    assert (first["province"], first["city"], first["category"]) == (
        "Jawa Barat", "Kota Bandung", "hospital",
    )  # fmt: skip
    assert (first["src_name"], first["name"], first["status"], first["admin_source"]) == (
        "RS Hasan Sadikin", "RSHS", "closed", "bcmtools",
    )  # fmt: skip
    assert first["admin_updated_at"].endswith("Z") and first["verified_by_name"] == "Alan Alkalifa"


def test_the_export_is_incremental_and_paged(app, ra, bandung):
    app.config["SITES_SYNC_KEY"] = SHARED
    read()
    everything = ra.get(EXPORT, headers=HEADER).json["places"]
    assert len(everything) == 3
    page = ra.get(EXPORT, headers=HEADER, query_string={"limit": 2}).json
    assert len(page["places"]) == 2 and page["next_cursor"] == page["places"][-1]["id"]
    rest = ra.get(
        EXPORT, headers=HEADER, query_string={"limit": 2, "cursor": page["next_cursor"]}
    ).json
    assert len(rest["places"]) == 1 and rest["next_cursor"] is None
    # Only the rows changed since.
    later = NIGHT + timedelta(hours=1)
    row = place("osm:node/2")
    row.updated_at = later
    db.session.commit()
    since = ra.get(
        EXPORT, headers=HEADER, query_string={"updated_since": "2026-12-08T19:30:00Z"}
    ).json["places"]
    assert [item["osm_ref"] for item in since] == ["osm:node/2"]
    assert ra.get(EXPORT, headers=HEADER, query_string={"updated_since": "soon"}).status_code == 422


# --- the Sites admin's values pulled back ------------------------------------------------------

AT = datetime(2026, 12, 9, 3, 0)


def edit(row, minutes, **fields):
    """What the Sites app sends for a place, edited `minutes` after AT."""
    moment = AT + timedelta(minutes=minutes)
    return {
        "id": row.id,
        "name": None,
        "address": None,
        "phone": None,
        "notes": None,
        "status": None,
        "verified_by_name": "Sari (Sites)",
        "verified_at": f"{moment.isoformat()}Z",
        "admin_updated_at": f"{moment.isoformat()}Z",
        "admin_source": "sites",
        **fields,
    }


@pytest.fixture
def sites(app, monkeypatch, ra, bandung):
    """The Sites app, faked: `pages` is the list of items per page; every request is kept."""
    app.config.update(SITES_URL=SITES, SITES_PULL_KEY=SHARED, SITES_EMERGENCY_PLACES_SCHEDULED=True)
    read()
    state: dict = {"pages": [[]], "requests": [], "fail": None}

    def fake(request, timeout):
        state["requests"].append(request)
        if state["fail"]:
            raise state["fail"]
        page = int(parse_qs(urlsplit(request.full_url).query)["page"][0])
        following = page + 1 if page < len(state["pages"]) else None
        return Answer(json.dumps({"items": state["pages"][page - 1], "next": following}).encode())

    monkeypatch.setattr(sites_places, "urlopen", fake)
    return state


def test_a_newer_sites_edit_is_applied_and_keeps_its_own_timestamp_and_author(sites):
    row = place("osm:node/1")
    sites["pages"] = [[edit(row, 5, name="RSHS Sites", phone="022 7777", notes="Via Sites")]]
    result = sites_places.sync(at=AT)
    assert (result.applied, result.ignored, result.errors) == (1, 0, [])
    first = sites["requests"][0]
    assert first.full_url.startswith(f"{SITES}/api/integrations/bcmtools/emergency-places?")
    assert first.get_header("X-sites-sync-key") == SHARED
    row = place("osm:node/1")
    assert (row.name, row.phone, row.notes) == ("RSHS Sites", "022 7777", "Via Sites")
    # Kept as sent: it is not taken for a new edit made here.
    assert row.admin_updated_at == AT + timedelta(minutes=5)
    assert (row.admin_source, row.verified_by_name) == ("sites", "Sari (Sites)")
    assert row.verified_at == AT + timedelta(minutes=5) and row.updated_at == AT
    assert row.src_name == "RS Hasan Sadikin"


def test_an_older_or_equal_sites_edit_is_ignored(sites):
    row = place("osm:node/1")
    ra_edit = AT + timedelta(minutes=30)
    row.name, row.admin_updated_at, row.admin_source = "Edited here", ra_edit, "bcmtools"
    db.session.commit()
    sites["pages"] = [
        [
            edit(row, 10, name="Older Sites"),
            edit(row, 30, name="Same time"),
            edit(row, 31, name="Newer"),
        ]
    ]
    result = sites_places.sync(at=AT)
    assert (result.applied, result.ignored) == (1, 2)
    assert place("osm:node/1").name == "Newer"
    sites["pages"] = [[edit(row, 20, name="Older again")]]
    sites_places.sync(full=True, at=AT)
    assert place("osm:node/1").name == "Newer"


def test_the_newer_edit_wins_in_both_directions(ra, sites, monkeypatch):
    monkeypatch.setattr(emergency_places, "now", lambda: AT + timedelta(minutes=10))
    row = place("osm:node/1")
    sites["pages"] = [[edit(row, -60, name="Sites first")]]
    sites_places.sync(at=AT)
    assert place("osm:node/1").name == "Sites first"
    # A BCM Administrator edits afterwards: the same Sites edit pulled again no longer wins.
    ra.patch(url(place("osm:node/1")), json={"name": "BCM later"})
    assert place("osm:node/1").admin_source == "bcmtools"
    sites_places.sync(full=True, at=AT)
    assert place("osm:node/1").name == "BCM later"
    # And a Sites edit made after that wins again.
    sites["pages"] = [[edit(row, 60 * 24 * 400, name="Sites last")]]
    sites_places.sync(full=True, at=AT)
    assert place("osm:node/1").name == "Sites last"


def test_a_sites_edit_can_hide_a_place_and_unknown_or_malformed_ones_are_skipped(sites):
    row = place("osm:node/1")
    sites["pages"] = [
        [
            edit(row, 5, status="hidden"),
            {**edit(row, 6), "id": 99999},
            {"id": row.id},
            "not an item",
            {**edit(row, 7, status="exploded", name="N" * 400), "id": place("osm:node/2").id},
        ]
    ]
    result = sites_places.sync(at=AT)
    assert (result.applied, result.skipped) == (2, 3)
    assert place("osm:node/1").status == "hidden"
    other = place("osm:node/2")
    assert other.status is None and len(other.name) == 255


def test_reading_is_incremental_with_a_full_read_once_a_day(sites):
    first = sites_places.sync_if_due(AT)
    assert first.full and "updated_since" not in sites["requests"][0].full_url
    # Within 30 minutes nothing is asked; then only what changed since the last good read.
    assert sites_places.sync_if_due(AT + timedelta(minutes=10)) is None
    second = sites_places.sync_if_due(AT + timedelta(minutes=31))
    assert not second.full
    since = parse_qs(urlsplit(sites["requests"][-1].full_url).query)["updated_since"][0]
    assert since == "2026-12-09T02:55:00Z"
    third = sites_places.sync_if_due(AT + timedelta(hours=25))
    assert third.full and "updated_since" not in sites["requests"][-1].full_url


def test_paging_follows_next_and_stops_at_the_last_page(sites):
    one, two = place("osm:node/1"), place("osm:node/2")
    sites["pages"] = [[edit(one, 5, name="One")], [edit(two, 6, name="Two")]]
    result = sites_places.sync(at=AT)
    assert (result.pages, result.applied) == (2, 2)


def test_until_the_sites_app_has_the_endpoint_the_error_is_kept_quietly(sites, caplog):
    sites["fail"] = urllib.error.HTTPError(f"{SITES}/x", 404, "Not found", hdrs=None, fp=None)
    with caplog.at_level(logging.WARNING):
        result = sites_places.sync(at=AT)
    assert result.errors == [sites_places.NOT_YET]
    assert admin_config.settings().sites_places_error == sites_places.NOT_YET
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert admin_config.settings().sites_places_read_at is None
    status = ra_status()
    assert status["sites_places"]["error"] == sites_places.NOT_YET
    # It is tried again at the next due time, and a good read clears the error.
    sites["fail"] = None
    assert sites_places.sync_if_due(AT + timedelta(minutes=31)).errors == []
    assert admin_config.settings().sites_places_error is None


def ra_status():
    from app.services.ra import nearby as module

    return module.settings_view()


def test_a_refused_key_or_an_unreadable_answer_is_kept_as_the_error(sites):
    sites["fail"] = urllib.error.HTTPError(f"{SITES}/x", 401, "No", hdrs=None, fp=None)
    assert "refused the key" in sites_places.sync(at=AT).errors[0]
    sites["fail"] = None
    sites["pages"] = [[]]
    assert sites_places.sync(at=AT).errors == []


def test_nothing_is_read_without_the_address_the_key_or_the_switch(app, sites):
    app.config["SITES_EMERGENCY_PLACES_SCHEDULED"] = False
    assert sites_places.sync_if_due(AT) is None
    app.config["SITES_EMERGENCY_PLACES_SCHEDULED"] = True
    app.config["SITES_URL"] = ""
    assert sites_places.sync_if_due(AT) is None
    assert sites_places.sync(at=AT).errors[0].startswith("Set SITES_URL")


def test_run_reminders_reads_the_sites_places_when_due(app, sites):
    row = place("osm:node/1")
    sites["pages"] = [[edit(row, 5, name="From reminders")]]
    ran = app.test_cli_runner().invoke(args=["ra", "run-reminders", "--ignore-window"])
    assert ran.exit_code == 0, ran.output
    assert "Full read: 1 places updated from Sites" in ran.output
    assert place("osm:node/1").name == "From reminders"


# --- RA configuration > Nearby emergency places ------------------------------------------------


def test_the_settings_show_the_night_reads_status_and_change_it_audited(ra, bandung):
    read()
    status = ra.get(CONFIG).json["emergency"]
    assert (status["areas"], status["areas_read"], status["places"]) == (514, 1, 3)
    assert (status["night_enabled"], status["night_credits"], status["urgent_credits"]) == (
        True, 1000, 300,
    )  # fmt: skip
    assert (status["refresh_days"], status["daily_credits"], status["credits_today"]) == (
        30,
        2700,
        2,
    )
    assert status["read_at"] == "2026-12-08T19:00:00Z" and status["error"] is None
    saved = ra.put(
        CONFIG,
        json={"enabled": True, "radius_km": 5, "per_kind": 3, "night_enabled": False,
              "night_credits": 500, "urgent_credits": 100, "refresh_days": 60},
    )  # fmt: skip
    assert saved.status_code == 200
    emergency = saved.json["emergency"]
    assert (emergency["night_enabled"], emergency["night_credits"], emergency["refresh_days"]) == (
        False, 500, 60,
    )  # fmt: skip
    event = (
        db.session.query(AuditEvent).filter_by(event="ra.nearby_emergency_settings_updated").one()
    )
    assert event.detail["changed"]["night_credits"] == {"from": 1000, "to": 500}
    # An older frontend sends none of them: they stay.
    ra.put(CONFIG, json={"enabled": True, "radius_km": 6, "per_kind": 3})
    assert ra.get(CONFIG).json["emergency"]["night_credits"] == 500
    assert ra.put(CONFIG, json={"night_credits": 99999}).status_code == 422
    assert ra.put(CONFIG, json={"refresh_days": 1}).status_code == 422


def test_read_now_marks_every_city_due_and_needs_the_manage_permission(ra, bandung):
    read()
    admin_config.settings().emergency_wait_until = NIGHT + timedelta(days=1)
    db.session.commit()
    response = ra.post(f"{CONFIG}/read-now")
    assert response.status_code == 200
    assert db.session.query(RaEmergencyPlaceArea).filter_by(due=True).count() == 514
    assert admin_config.settings().emergency_wait_until is None
    assert (
        db.session.query(AuditEvent).filter_by(event="ra.emergency_places_read_requested").count()
        == 1
    )
    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.get(CONFIG).status_code == 200
    assert ra.post(f"{CONFIG}/read-now").status_code == 403
    assert ra.get("/api/admin/sites-config/nearby-emergency").status_code == 200
