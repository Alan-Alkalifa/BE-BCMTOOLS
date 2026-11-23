"""BMKG's weather early warnings: reading the nowcast feed and its CAP alerts, the places inside
their polygons, the building map's report, the hazard page's history and RA configuration."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import AuditEvent, RaWeatherWarning
from app.services.ra import admin_config, weather
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

DATA = Path(__file__).parent / "data" / "weather"
AT = datetime(2026, 11, 18, 4, 0)  # 11:00 WIB, both warnings active
CONFIG = "/api/admin/sites-config/weather"
BANTUL = {"latitude": -7.93, "longitude": 110.29}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def counting_feeder():
    read = weather.folder_feeder(DATA)
    calls = []

    def feeder(url):
        calls.append(url.rsplit("/", 1)[-1])
        return read(url)

    feeder.calls = calls
    return feeder


def test_a_cap_alert_is_read_with_its_times_in_utc_and_its_polygons():
    content = (DATA / "CYG20261118001_alert.xml").read_bytes()
    link = "https://www.bmkg.go.id/alerts/nowcast/id/CYG20261118001_alert.xml"
    alert = weather.parse_cap(content, link)
    assert (alert["id"], alert["code"]) == ("2.49.0.1.360.0.2026.11.18.03.34.001", "CYG20261118001")
    assert (alert["event"], alert["province"], alert["severity"]) == (
        "Hujan Lebat dan Petir",
        "DI Yogyakarta",
        "Moderate",
    )
    # 10:45 to 13:00 WIB.
    assert (alert["effective_at"], alert["expires_at"]) == (
        datetime(2026, 11, 18, 3, 45),
        datetime(2026, 11, 18, 6, 0),
    )
    assert len(alert["polygons"]) == 2 and alert["polygons"][0][0] == [-7.92, 110.314]
    assert weather.covers(alert, -7.93, 110.29) and not weather.covers(alert, -7.8, 110.37)
    with pytest.raises(ValueError):
        weather.parse_cap((DATA / "CXX20261118009_alert.xml").read_bytes())


def test_the_poll_keeps_new_alerts_with_the_places_inside(ra):
    inside = create_location(ra, name="Bantul", **BANTUL)
    create_location(ra, name="Far away", latitude=-6.2, longitude=106.8)
    feeder = counting_feeder()
    result = weather.poll(feeder, at=AT)
    assert (result.listed, result.new) == (3, 2)
    assert result.errors[0].startswith("CXX20261118009_alert.xml:")
    yogya = db.session.get(RaWeatherWarning, "2.49.0.1.360.0.2026.11.18.03.34.001")
    assert (yogya.location_ids, yogya.affects_places) == ([inside["id"]], True)
    north = db.session.get(RaWeatherWarning, "2.49.0.1.360.0.2026.11.18.03.71.002")
    assert north.location_ids == []
    settings = admin_config.settings()
    assert settings.weather_polled_at == AT and "CXX20261118009" in settings.weather_poll_error

    # The next poll reads the feed and only the alert not kept yet.
    feeder.calls.clear()
    weather.poll(feeder, at=AT + timedelta(minutes=10))
    assert feeder.calls == ["rss.xml", "CXX20261118009_alert.xml"]

    # Two years on, a warning over no place is dropped, the one over a place kept.
    weather.poll(lambda url: b"<rss><channel/></rss>", at=AT + timedelta(days=731))
    assert [row.id for row in db.session.scalars(db.select(RaWeatherWarning))] == [yogya.id]


def test_a_feed_that_fails_is_reported(ra):
    def down(url):
        raise RuntimeError("HTTP 503 from BMKG.")

    result = weather.poll(down, at=AT)
    assert result.errors == ["The feed: HTTP 503 from BMKG."]
    assert admin_config.settings().weather_poll_error == "The feed: HTTP 503 from BMKG."


def test_the_scheduled_poll_runs_every_ten_minutes(ra):
    feeder = counting_feeder()
    assert weather.poll_if_due(feeder, at=AT).new == 2
    assert weather.poll_if_due(feeder, at=AT + timedelta(minutes=5)) is None
    assert weather.poll_if_due(feeder, at=AT + timedelta(minutes=10)) is not None
    admin_config.settings().weather_enabled = False
    assert weather.poll_if_due(feeder, at=AT + timedelta(hours=1)) is None


def test_the_building_map_shows_warnings_in_force_and_the_history(ra, monkeypatch):
    bantul = create_location(ra, name="Bantul", **BANTUL)
    weather.poll(weather.folder_feeder(DATA), at=AT)
    monkeypatch.setattr(weather, "now", lambda: AT)
    active = ra.get("/api/ra/weather-warnings").json
    assert active["status"] == "active" and active["matching"] == 2
    # The one over a place first, with the place.
    first = active["items"][0]
    assert (first["code"], first["places"][0]["id"], first["active"]) == (
        "CYG20261118001",
        bantul["id"],
        True,
    )
    assert first["effective_at"] == "2026-11-18T03:45:00Z" and len(first["polygons"]) == 2
    assert active["source"].startswith("BMKG")

    # Expired: no longer active, still in the history (only those over a place).
    monkeypatch.setattr(weather, "now", lambda: AT + timedelta(days=1))
    assert ra.get("/api/ra/weather-warnings").json["items"] == []
    history = ra.get("/api/ra/weather-warnings?status=history&from=2026&to=2026").json
    assert [item["code"] for item in history["items"]] == ["CYG20261118001"]
    assert (history["from_year"], history["to_year"], history["first_year"]) == (2026, 2026, 2026)
    assert ra.get("/api/ra/weather-warnings?status=later").status_code == 422

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get("/api/ra/weather-warnings").status_code == 200


def test_the_hazard_page_counts_the_warnings_over_the_building(ra, monkeypatch):
    bantul = create_location(ra, name="Bantul", **BANTUL)
    jakarta = create_location(ra, name="Jakarta", latitude=-6.2, longitude=106.8)
    weather.poll(weather.folder_feeder(DATA), at=AT)
    # The same area warned again later that day and the next day.
    again = db.session.get(RaWeatherWarning, "2.49.0.1.360.0.2026.11.18.03.34.001")
    for suffix, hours in (("b", 3), ("c", 24)):
        db.session.add(
            RaWeatherWarning(
                **{
                    column.name: getattr(again, column.name)
                    for column in RaWeatherWarning.__table__.columns
                    if column.name not in ("id", "effective_at", "expires_at")
                },
                id=f"{again.id}{suffix}",
                effective_at=again.effective_at + timedelta(hours=hours),
                expires_at=again.expires_at + timedelta(hours=hours),
            )
        )
    db.session.commit()
    monkeypatch.setattr(weather, "now", lambda: AT + timedelta(days=2))
    found = ra.get(f"/api/ra/locations/{bantul['id']}/past-disasters?from=2026&to=2026").json
    warned = found["weather"]
    assert (warned["hazard_code"], warned["events"], warned["days"]) == ("H06", 3, 2)
    assert warned["items"][0]["effective_at"] == "2026-11-19T03:45:00Z"
    assert warned["held_from"] == "2026-11-18T03:45:00Z"
    elsewhere = ra.get(f"/api/ra/locations/{jakarta['id']}/past-disasters").json["weather"]
    assert (elsewhere["events"], elsewhere["has_coordinates"]) == (0, True)
    earlier = ra.get(f"/api/ra/locations/{bantul['id']}/past-disasters?from=2020&to=2025").json
    assert earlier["weather"]["events"] == 0


def test_bcm_sets_the_weather_warnings(ra):
    weather.poll(weather.folder_feeder(DATA), at=AT)
    view = ra.get(CONFIG).json
    assert (view["enabled"], view["hazard_code"], view["rows"], view["over_places"]) == (
        True,
        "H06",
        2,
        0,
    )
    assert ra.put(CONFIG, json={"enabled": True, "hazard_code": "H99"}).json["details"] == {
        "hazard_code": "H99 is not an RA hazard."
    }
    saved = ra.put(CONFIG, json={"enabled": False, "hazard_code": "H01"}).json
    assert (saved["enabled"], saved["hazard_code"]) == (False, "H01")
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.weather_settings_updated")
    ).one()
    assert event.detail["changed"]["hazard_code"] == {"from": "H06", "to": "H01"}
    assert ra.post(f"{CONFIG}/read").json["polled_at"] is None

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(CONFIG, json={"enabled": True, "hazard_code": "H06"}).status_code == 403


def test_a_warning_published_twice_is_kept_once(ra, monkeypatch):
    """BMKG published the same warning (event, headline, start, end) under two identifiers: the
    second is folded into the first, its polygons added, and not read again."""
    near = create_location(ra, name="Bantul", **BANTUL)
    # Inside only the copy's extra polygon.
    sleman = create_location(ra, name="Sleman", latitude=-7.70, longitude=110.40)
    original = (DATA / "CYG20261118001_alert.xml").read_text()
    copy = original.replace(
        "2.49.0.1.360.0.2026.11.18.03.34.001", "2.49.0.1.360.0.2026.11.18.04.34.007"
    ).replace(
        "</area>",
        "<polygon>-7.6,110.3 -7.6,110.5 -7.8,110.5 -7.8,110.3 -7.6,110.3</polygon></area>",
        1,
    )
    base = "https://www.bmkg.go.id/alerts/nowcast/id/"
    feed = (
        '<rss version="2.0"><channel>'
        f"<item><link>{base}CYG20261118001_alert.xml</link>"
        "<guid>2.49.0.1.360.0.2026.11.18.03.34.001</guid></item>"
        f"<item><link>{base}CYG20261118007_alert.xml</link>"
        "<guid>2.49.0.1.360.0.2026.11.18.04.34.007</guid></item>"
        "</channel></rss>"
    ).encode()
    calls = []

    def feeder(url):
        calls.append(url.rsplit("/", 1)[-1])
        if url.endswith("rss.xml"):
            return feed
        return copy.encode() if "CYG20261118007" in url else original.encode()

    result = weather.poll(feeder, at=AT)
    assert (result.listed, result.new, result.merged) == (2, 1, 1)
    rows = db.session.scalars(db.select(RaWeatherWarning)).all()
    assert len(rows) == 1
    kept = rows[0]
    assert kept.id == "2.49.0.1.360.0.2026.11.18.03.34.001"
    assert kept.aliases == ["2.49.0.1.360.0.2026.11.18.04.34.007"]
    assert len(kept.polygons) == 3
    assert sorted(kept.location_ids) == sorted([near["id"], sleman["id"]])
    assert float(kept.max_lat) == -7.6

    # The map lists it once, with both places.
    monkeypatch.setattr(weather, "now", lambda: AT)
    active = ra.get("/api/ra/weather-warnings").json
    assert len(active["items"]) == 1
    assert {place["name"] for place in active["items"][0]["places"]} == {"Bantul", "Sleman"}

    # The next poll reads neither again.
    calls.clear()
    assert weather.poll(feeder, at=AT + timedelta(minutes=10)).merged == 0
    assert calls == ["rss.xml"]
