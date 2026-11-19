"""WAQI (World Air Quality Index project): its stations over the buildings with the ones affected,
one station's details, and its settings in Sites configuration. Read live and never stored."""

import io
import json
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.models import AuditEvent, RaAirQuality
from app.services.ra import waqi
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

# Griya (-6.271633, 106.719358) and Graha (-6.226012, 106.808215).
BOUNDS = {
    "status": "ok",
    "data": [
        # 2.0 km from Griya: unhealthy.
        {"lat": -6.2536, "lon": 106.7194, "uid": 101, "aqi": "157",
         "station": {"name": "Bintaro, South Tangerang", "time": "2026-11-19T10:00:00+07:00"}},
        # 3.5 km from Griya: nearer stations win.
        {"lat": -6.2401, "lon": 106.7194, "uid": 102, "aqi": "60",
         "station": {"name": "Pondok Aren", "time": "2026-11-19T10:00:00+07:00"}},
        # 1.1 km from Graha: moderate, under the limit.
        {"lat": -6.2260, "lon": 106.7982, "uid": 103, "aqi": "88",
         "station": {"name": "Gelora Bung Karno", "time": "2026-11-19T09:00:00+07:00"}},
        # Next to Graha but no reading: drawn, never counts.
        {"lat": -6.2262, "lon": 106.8084, "uid": 104, "aqi": "-",
         "station": {"name": "Pakubuwono", "time": None}},
        # Far from both.
        {"lat": -6.9, "lon": 107.6, "uid": 105, "aqi": "201", "station": {"name": "Bandung"}},
    ],
}  # fmt: skip
FEED = {
    "status": "ok",
    "data": {
        "aqi": 157,
        "idx": 101,
        "dominentpol": "pm25",
        "city": {
            "name": "Bintaro, South Tangerang",
            "url": "https://aqicn.org/city/indonesia/south-tangerang/bintaro",
            "geo": [-6.2536, 106.7194],
        },
        "iaqi": {"pm25": {"v": 157}, "pm10": {"v": 61}, "t": {"v": 31}, "no2": {"v": "x"}},
        "time": {"iso": "2026-11-19T10:00:00+07:00"},
        "attributions": [
            {"name": "Nafas Indonesia", "url": "https://nafas.co.id/"},
            {"name": "World Air Quality Index Project", "url": "https://waqi.info/"},
        ],
    },
}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def api(monkeypatch, app):
    app.config["WAQI_TOKEN"] = "secret"
    calls = []
    state = {"bounds": BOUNDS, "feed": FEED, "error": None}

    def fake(request, timeout):
        calls.append(request.full_url)
        if state["error"]:
            raise state["error"]
        body = state["bounds"] if "/map/bounds" in request.full_url else state["feed"]
        return Answer(json.dumps(body).encode())

    monkeypatch.setattr(waqi.urllib.request, "urlopen", fake)
    return calls, state


def two_buildings(ra):
    griya = create_location(ra, latitude=-6.271633, longitude=106.719358)
    graha = create_location(ra, name="Graha CIMB Niaga", latitude=-6.226012, longitude=106.808215)
    return griya, graha


def test_off_without_a_token(ra, app, api):
    app.config["WAQI_TOKEN"] = ""
    calls, _ = api
    assert ra.get("/api/ra/map-settings").json["waqi_enabled"] is False
    body = ra.get("/api/ra/waqi").json
    assert (body["enabled"], body["stations"], body["message"]) == (False, [], "WAQI isn't set up.")
    assert ra.get("/api/ra/waqi/stations/101").json["enabled"] is False
    assert calls == []


def test_stations_and_the_buildings_they_affect(ra, api):
    calls, _ = api
    griya, graha = two_buildings(ra)
    assert ra.get("/api/ra/map-settings").json["waqi_enabled"] is True

    # Jakarta by default: one box.
    body = ra.get("/api/ra/waqi").json
    assert body["area"] == {
        "code": "jakarta",
        "label": "Jakarta",
        "bounds": [-6.45, 106.55, -6.05, 107.1],
    }
    assert [item["code"] for item in body["areas"]] == [
        "jakarta", "jabodetabek", "java", "sumatra", "kalimantan", "sulawesi",
        "bali_nusa_tenggara", "maluku_papua", "indonesia",
    ]  # fmt: skip
    assert len(calls) == 1
    query = parse_qs(urlsplit(calls[0]).query)
    assert query["latlng"] == ["-6.4500,106.5500,-6.0500,107.1000"]
    assert query["networks"] == ["all"] and query["token"] == ["secret"]

    # All of Indonesia, read as 3 by 6 boxes that together cover it.
    calls.clear()
    body = ra.get("/api/ra/waqi?area=indonesia").json
    assert body["area"]["label"] == "All of Indonesia"
    assert len(calls) == 18
    boxes = []
    for call in calls:
        url = urlsplit(call)
        assert url.path == "/v2/map/bounds"
        query = parse_qs(url.query)
        assert query["networks"] == ["all"] and query["token"] == ["secret"]
        boxes.append([float(value) for value in query["latlng"][0].split(",")])
    assert min(box[0] for box in boxes) == -11.2 and max(box[2] for box in boxes) == 6.3
    assert min(box[1] for box in boxes) == 94.7 and max(box[3] for box in boxes) == 141.1
    # Each box answered the same stations here: each station is listed once.

    assert (body["radius_km"], body["threshold"]) == (5.0, 101)
    # The worst first; the one without a reading last.
    assert [row["id"] for row in body["stations"]] == [105, 101, 103, 102, 104]
    by_id = {row["id"]: row for row in body["stations"]}
    assert by_id[101]["band"] == {"code": "unhealthy", "label": "Unhealthy"}
    assert by_id[101]["places"] == [{"id": griya["id"], "distance_km": 2.0}]
    assert by_id[101]["affected"] is True
    assert by_id[102]["places"] == []
    assert by_id[103]["places"] == [{"id": graha["id"], "distance_km": 1.1}]
    assert by_id[103]["affected"] is False
    assert (by_id[104]["aqi"], by_id[104]["band"], by_id[104]["places"]) == (None, None, [])
    assert by_id[103]["measured_at"] == "2026-11-19T09:00:00+07:00"
    assert body["places"] == [
        {"location_id": griya["id"], "station_id": 101, "distance_km": 2.0, "aqi": 157,
         "affected": True},
        {"location_id": graha["id"], "station_id": 103, "distance_km": 1.1, "aqi": 88,
         "affected": False},
    ]  # fmt: skip

    # Asked again, read again: nothing is kept.
    ra.get("/api/ra/waqi?area=indonesia")
    assert len(calls) == 36
    assert db.session.query(RaAirQuality).count() == 0


def test_the_area_and_limit_come_from_sites_configuration(ra, api):
    griya, graha = two_buildings(ra)
    url = "/api/admin/sites-config/waqi"
    assert ra.get(url).json == {
        "configured": True,
        "radius_km": 5.0,
        "threshold": 101,
        "source": "World Air Quality Index Project",
        "source_url": "https://waqi.info",
    }
    saved = ra.put(url, json={"radius_km": 1.5, "threshold": 80}).json
    assert (saved["radius_km"], saved["threshold"]) == (1.5, 80)
    event = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "ra.waqi_settings_updated")
    ).one()
    assert event.detail["changed"] == {
        "radius_km": {"from": 5.0, "to": 1.5},
        "threshold": {"from": 101, "to": 80},
    }
    body = ra.get("/api/ra/waqi").json
    # Griya's stations are 2 km and more away: outside 1.5 km. Graha's is now over the limit.
    assert body["places"] == [
        {"location_id": graha["id"], "station_id": 103, "distance_km": 1.1, "aqi": 88,
         "affected": True},
    ]  # fmt: skip

    response = ra.put(url, json={"radius_km": 0, "threshold": 900})
    assert set(response.json["details"]) == {"radius_km", "threshold"}

    sign_in(ra, RINA, roles=("bcm_staff",))
    assert ra.put(url, json={"radius_km": 2, "threshold": 100}).status_code == 403


def test_one_station_and_failures(ra, api):
    calls, state = api
    body = ra.get("/api/ra/waqi/stations/101").json
    assert calls[-1].startswith("https://api.waqi.info/feed/@101/?token=secret")
    assert body["aqi"] == 157
    assert body["dominant"] == "PM2.5"
    assert body["pollutants"] == [
        {"code": "pm25", "label": "PM2.5", "value": 157.0},
        {"code": "pm10", "label": "PM10", "value": 61.0},
    ]
    assert body["station"]["widget_city"] == "indonesia/south-tangerang/bintaro"
    assert [item["name"] for item in body["attributions"]] == [
        "Nafas Indonesia",
        "World Air Quality Index Project",
    ]
    # A station without a city page goes to the widget by its id.
    state["feed"] = {
        "status": "ok",
        "data": {
            **FEED["data"],
            "city": {"name": "Somewhere", "url": "https://aqicn.org/station/@1"},
        },
    }
    assert ra.get("/api/ra/waqi/stations/101").json["station"]["widget_city"] == "@101"

    # A station from another network: a negative uid, and WAQI may have no feed for it.
    state["feed"] = {"status": "error", "data": "Unknown station"}
    body = ra.get("/api/ra/waqi/stations/-523021").json
    assert calls[-1].startswith("https://api.waqi.info/feed/@-523021/?token=")
    assert body == {
        "enabled": True,
        "station": None,
        "message": "WAQI shows this station on its map but gives no details for it.",
    }

    two_buildings(ra)
    state["bounds"] = {"status": "error", "data": "Invalid key"}
    response = ra.get("/api/ra/waqi")
    assert response.status_code == 502
    assert response.json["message"] == "WAQI refused the token. Check WAQI_TOKEN."
    state["error"] = urllib.error.URLError("down")
    response = ra.get("/api/ra/waqi/stations/101")
    assert response.status_code == 502
    assert response.json["message"] == "WAQI couldn't be reached."


def test_every_station_even_without_a_pinned_building(ra, api):
    create_location(ra)
    body = ra.get("/api/ra/waqi").json
    assert len(body["stations"]) == 5
    assert body["places"] == []
    assert not any(station["affected"] for station in body["stations"])


def test_areas(ra, app, api):
    calls, _ = api
    # Java: 3.1 by 9.6 degrees, so one row of two parts.
    ra.get("/api/ra/waqi?area=java")
    assert sorted(parse_qs(urlsplit(call).query)["latlng"][0] for call in calls) == [
        "-8.9000,105.1000,-5.8000,109.9000",
        "-8.9000,109.9000,-5.8000,114.7000",
    ]
    response = ra.get("/api/ra/waqi?area=mars")
    assert response.status_code == 422
    assert "jakarta" in response.json["details"]["area"]
    # All of Indonesia follows WAQI_BOUNDS.
    app.config["WAQI_BOUNDS"] = "-7,106,-6,107"
    calls.clear()
    ra.get("/api/ra/waqi?area=indonesia")
    assert parse_qs(urlsplit(calls[0]).query)["latlng"] == ["-7.0000,106.0000,-6.0000,107.0000"]
    app.config["WAQI_BOUNDS"] = "north,south"
    with pytest.raises(ValueError, match="WAQI_BOUNDS"):
        waqi.bounds()


@pytest.mark.parametrize(
    ("aqi", "code"),
    [(0, "good"), (50, "good"), (51, "moderate"), (150, "sensitive"), (301, "hazardous")],
)
def test_bands(aqi, code):
    assert waqi.band(aqi)["code"] == code
    assert waqi.band(None) is None
