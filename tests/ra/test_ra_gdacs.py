"""GDACS's disaster alerts: the map's last week over Indonesia, the past year read once a month
at a time going back, the hazard page's history and Sites configuration. GDACS is never called:
a fake answers each URL as GDACS does."""

import json
import urllib.parse
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, RaGdacsEvent
from app.services.ra import admin_config, gdacs
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 23, 4, 0)
CONFIG = "/api/admin/sites-config/gdacs"
# A building in Padang (West Sumatra) and one in Jakarta.
PADANG = {"latitude": -0.9471, "longitude": 100.4172, "city": "Kota Padang"}
SUDIRMAN = {"latitude": -6.2088, "longitude": 106.8215}


@pytest.fixture
def ra(signed_in, monkeypatch):
    monkeypatch.setattr(gdacs, "now", lambda: AT)  # the API answers as at AT
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def alert(kind, event_id, lon, lat, start, level="Green", episode=1, severity=None, name=None):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "eventtype": kind,
            "eventid": event_id,
            "episodeid": episode,
            "name": name or f"{kind} in Indonesia",
            "htmldescription": f"<b>{level}</b> alert",
            "alertlevel": level,
            "alertscore": 1,
            "iscurrent": "true",
            "country": "Indonesia",
            "fromdate": start,
            "todate": start,
            "severitydata": {"severitytext": severity or "Magnitude 5.6M, Depth:10km"},
            "url": {
                "report": f"https://www.gdacs.org/report.aspx?eventid={event_id}&eventtype={kind}"
            },
        },
    }


WEEK = [
    # Off Padang (about 40 km): an Orange earthquake, its second episode.
    alert("EQ", 1500001, 100.10, -1.10, "2026-11-22T03:15:00", "Orange", 2),
    # A flood near Jakarta, Green.
    alert("FL", 1100002, 106.85, -6.25, "2026-11-20T00:00:00", severity="Heavy rain"),
    # A cyclone south of Java, far from any building.
    alert("TC", 1000003, 110.0, -12.5 + 2, "2026-11-19T06:00:00", "Red"),
    # An earthquake in Japan: not over Indonesia.
    alert("EQ", 1500004, 140.0, 35.0, "2026-11-21T10:00:00"),
]


class Fake:
    """Answers GDACS's SEARCH by its date window and page; `pages(start, end)` gives the
    features of the window. Every URL is recorded."""

    def __init__(self, pages=None):
        self.pages = pages or (lambda start, end: [])
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert query["alertlevel"] == "green;orange;red"
        assert query["eventlist"] == "EQ;TC;FL;VO;DR;WF"
        features = self.pages(
            date.fromisoformat(query["fromdate"]), date.fromisoformat(query["todate"])
        )
        page = int(query["pagenumber"])
        chunk = features[(page - 1) * gdacs.PAGE_SIZE : page * gdacs.PAGE_SIZE]
        if isinstance(chunk, Exception):
            raise chunk
        return (
            json.dumps({"type": "FeatureCollection", "features": chunk}).encode() if chunk else b""
        )


def test_the_map_keeps_the_alerts_over_indonesia_with_the_buildings_near(ra):
    padang = create_location(ra, name="KC Padang", **PADANG)
    create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    fake = Fake(lambda start, end: WEEK if start >= date(2026, 11, 16) else [])
    result = gdacs.poll(fake, at=AT)
    assert (result.read, result.new, result.errors) == (3, 3, [])
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(fake.urls[0]).query))
    assert (query["fromdate"], query["todate"]) == ("2026-11-16", "2026-11-24")
    settings = admin_config.settings()
    assert settings.gdacs_polled_at == AT and settings.gdacs_held_from == date(2026, 11, 16)

    report = ra.get("/api/ra/gdacs").json
    assert (report["matching"], report["affected"], report["radius_km"]) == (3, 2, 100.0)
    # Red first, then Orange, then Green.
    assert [item["alert_level"] for item in report["items"]] == ["Red", "Orange", "Green"]
    quake = report["items"][1]
    assert (quake["event_type"], quake["hazard_code"], quake["type_label"]) == (
        "EQ",
        "H03",
        "Earthquake",
    )
    assert quake["places"][0]["id"] == padang["id"] and quake["places"][0]["distance_km"] < 60
    assert quake["severity"] == "Magnitude 5.6M, Depth:10km" and quake["report_url"].startswith(
        "https://"
    )
    assert report["items"][0]["places"] == [] and report["source"].startswith("GDACS")
    assert ra.get("/api/ra/gdacs?days=2").json["matching"] == 1

    # A third episode updates the alert; an older one never overwrites it.
    later = [alert("EQ", 1500001, 100.10, -1.10, "2026-11-22T03:15:00", "Red", 3)]
    gdacs.keep(gdacs.parse_events(json.dumps({"features": later}).encode())[0], AT)
    gdacs.keep(gdacs.parse_events(json.dumps({"features": WEEK[:1]}).encode())[0], AT)
    row = db.session.scalar(db.select(RaGdacsEvent).filter_by(event_id=1500001))
    assert (row.episode_id, row.alert_level) == (3, "Red")
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get("/api/ra/gdacs").status_code == 200


def test_a_failure_is_kept_and_the_schedule_runs_every_hour(ra):
    result = gdacs.poll(lambda url: b"<html>Service unavailable</html>", at=AT)
    assert result.errors == ["GDACS: <html>Service unavailable</html>"]
    assert admin_config.settings().gdacs_polled_at is None
    assert gdacs.poll_if_due(Fake(), at=AT + timedelta(minutes=30)) is None
    assert gdacs.poll_if_due(Fake(), at=AT + timedelta(minutes=61)) is not None
    admin_config.settings().gdacs_enabled = False
    db.session.commit()
    assert gdacs.poll_if_due(Fake(), at=AT + timedelta(hours=3)) is None


def test_the_past_year_is_read_once_a_month_at_a_time_and_counted_per_hazard(ra):
    padang = create_location(ra, name="KC Padang", **PADANG)
    year = [
        alert("EQ", 1400001, 100.30, -0.90, "2026-03-05T12:00:00", "Green"),
        alert("EQ", 1400002, 100.35, -0.95, "2025-12-10T12:00:00", "Orange"),
        alert("FL", 1100009, 100.40, -0.95, "2026-06-01T00:00:00", severity="Flash flood"),
        alert("VO", 1000010, 100.47, -0.38, "2026-01-15T00:00:00"),  # Marapi, 64 km
        alert("EQ", 1400003, 98.67, 3.59, "2026-02-01T00:00:00"),  # Medan, too far
    ]
    # Many small earthquakes elsewhere in one month: three pages.
    busy = [alert("EQ", 1300000 + n, 125.0, 1.0, "2026-04-10T00:00:00") for n in range(230)]

    def pages(start, end):
        found = [
            item
            for item in year
            if start <= date.fromisoformat(item["properties"]["fromdate"][:10]) <= end
        ]
        if start <= date(2026, 4, 10) <= end:
            found += busy
        return found

    gdacs.poll(Fake(), at=AT)
    fake = Fake(pages)
    first = gdacs.backfill(fake, at=AT, limit=6)
    assert (first.pages, first.errors) == (6, [])
    held = admin_config.settings().gdacs_held_from
    assert date(2026, 3, 1) < held < date(2026, 11, 16)
    # Until the past year is in; then the scheduled run has nothing to do.
    while gdacs.backfill_if_due(fake, at=AT) is not None:
        pass
    assert admin_config.settings().gdacs_held_from == date(2025, 11, 23)
    assert db.session.scalar(db.select(db.func.count(RaGdacsEvent.id))) == 5 + 230
    status = ra.get(CONFIG).json
    assert status["history"]["done"] is True and status["events"] == 235

    seen = ra.get(f"/api/ra/locations/{padang['id']}/past-disasters?from=2025&to=2026").json[
        "gdacs"
    ]
    quakes = seen["hazards"]["H03"]
    assert (quakes["events"], quakes["highest"], quakes["last"]) == (
        2,
        "Orange",
        "2026-03-05T12:00:00Z",
    )
    assert [item["event_id"] for item in quakes["items"]] == [1400001, 1400002]
    assert seen["hazards"]["H01"]["events"] == 1 and seen["hazards"]["H08"]["events"] == 1
    assert seen["hazards"]["H05"]["events"] == 0 and seen["held_from"] == "2025-11-23"
    assert (
        ra.get(f"/api/ra/locations/{padang['id']}/past-disasters?from=2026&to=2026").json["gdacs"][
            "hazards"
        ]["H03"]["events"]
        == 1
    )


def test_bcm_sets_gdacs(ra):
    status = ra.get(CONFIG).json
    assert status["hazards"] == gdacs.DEFAULT_HAZARDS and status["event_types"]["DR"] == "Drought"
    assert status["types"] == ["EQ", "TC", "FL", "VO", "DR", "WF"]
    body = {
        "enabled": True,
        "radius_km": 50,
        "types": ["EQ", "TC", "FL", "VO", "DR", "WF"],
        "hazards": {**gdacs.DEFAULT_HAZARDS, "DR": "H23", "WF": None},
    }
    saved = ra.put(CONFIG, json=body).json
    assert (
        saved["radius_km"] == 50.0
        and saved["hazards"]["DR"] == "H23"
        and "WF" not in saved["hazards"]
    )
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.gdacs_settings_updated")
    ).one()
    assert set(event.detail["changed"]) == {"radius_km", "hazards"}
    for wrong in (
        {"hazards": {"XX": "H01"}},
        {"hazards": {"EQ": "H99"}},
        {"radius_km": 1},
        {"types": []},
        {"types": ["XX"]},
    ):
        assert ra.put(CONFIG, json={**body, **wrong}).status_code == 422
    assert ra.post(f"{CONFIG}/read").json["polled_at"] is None
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(CONFIG, json=body).status_code == 403


def test_only_the_alert_types_picked_show_on_the_map_and_the_hazard_page(ra):
    padang = create_location(ra, name="KC Padang", **PADANG)
    week = [
        alert("EQ", 1500001, 100.10, -1.10, "2026-11-22T03:15:00", "Orange"),
        alert("FL", 1100002, 100.40, -0.95, "2026-11-21T00:00:00"),
    ]
    gdacs.poll(Fake(lambda start, end: week), at=AT)
    assert len(ra.get("/api/ra/gdacs").json["items"]) == 2
    body = {
        "enabled": True,
        "radius_km": 100,
        "types": ["FL", "TC"],
        "hazards": gdacs.DEFAULT_HAZARDS,
    }
    saved = ra.put(CONFIG, json=body).json
    assert saved["types"] == ["TC", "FL"] and admin_config.settings().gdacs_types == ["TC", "FL"]
    # Still read and kept, only shown when picked.
    assert saved["events"] == 2
    assert [item["event_type"] for item in ra.get("/api/ra/gdacs").json["items"]] == ["FL"]
    history = ra.get(f"/api/ra/locations/{padang['id']}/past-disasters?from=2026&to=2026").json
    assert set(history["gdacs"]["hazards"]) == {"H01", "H05"}
    assert history["gdacs"]["hazards"]["H01"]["events"] == 1
    # All of them again stores null.
    ra.put(CONFIG, json={**body, "types": list(gdacs.EVENT_TYPES)})
    assert admin_config.settings().gdacs_types is None
