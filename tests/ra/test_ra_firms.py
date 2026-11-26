"""NASA FIRMS's fire hotspots: the map's last 7 days over Indonesia, each building's history
(the past year, then from where it stopped) and Sites configuration. FIRMS is never called: a
fake answers each URL as FIRMS does."""

from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, RaFirmsDaily, RaFirmsHotspot, RaFirmsRead
from app.services.ra import admin_config, firms
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 23, 4, 0)
KEY = "abcdef0123456789abcdef0123456789"
CONFIG = "/api/admin/sites-config/firms"
# A building in Pekanbaru (Riau), and one in Jakarta far from any fire.
PEKANBARU = {"latitude": 0.5071, "longitude": 101.4478, "city": "Kota Pekanbaru"}
SUDIRMAN = {"latitude": -6.2088, "longitude": 106.8215}
VIIRS = (
    "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,"
    "confidence,version,bright_ti5,frp,daynight"
)


@pytest.fixture
def ra(signed_in, app, monkeypatch):
    monkeypatch.setitem(app.config, "FIRMS_MAP_KEY", KEY)
    monkeypatch.setattr(firms, "now", lambda: AT)  # the API answers as at AT
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def within(rows, start, days):
    """FIRMS answers the days asked for only."""
    last = start + timedelta(days=days - 1)
    return [row for row in rows if start <= date.fromisoformat(row[2]) <= last]


def csv_of(*rows: tuple) -> bytes:
    """Rows of (lat, lon, day, time, confidence, frp)."""
    lines = [VIIRS] + [
        f"{lat},{lon},330.5,0.4,0.4,{day},{time},N,VIIRS,{confidence},2.0NRT,290.1,{frp},D"
        for lat, lon, day, time, confidence, frp in rows
    ]
    return ("\n".join(lines) + "\n").encode()


class Fake:
    """Answers FIRMS's area and data availability URLs. `area(source, box, days, start)` gives
    a CSV's bytes (or raises); every URL is recorded."""

    def __init__(self, area=None, archive_until="2026-08-31"):
        self.area = area or (lambda *_args: csv_of())
        self.archive_until = archive_until
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        parts = url.split("/")
        if "data_availability" in parts:
            return (
                "data_id,min_date,max_date\n"
                f"VIIRS_SNPP_SP,2012-01-20,{self.archive_until}\n"
                "VIIRS_SNPP_NRT,2026-09-01,2026-11-23\n"
            ).encode()
        assert parts[parts.index("csv") + 1] == KEY
        source, box, days, start = parts[-4:]
        answer = self.area(source, box, int(days), date.fromisoformat(start))
        if isinstance(answer, Exception):
            raise answer
        return answer


def near_pekanbaru(source, box, days, start):
    if source != "VIIRS_SNPP_NRT":
        return csv_of()
    rows = [
        (0.5200, 101.4600, "2026-11-22", "0612", "h", 12.5),  # 2 km from the building
        (0.5201, 101.4601, "2026-11-22", "0612", "l", 3.0),  # low confidence: left out
        (-1.6100, 103.6100, "2026-11-21", "1830", "n", 40.2),  # Jambi, no building near
    ]
    return csv_of(*within(rows, start, days))


def test_firms_is_off_without_a_map_key(ra, app):
    app.config["FIRMS_MAP_KEY"] = ""
    assert firms.poll_if_due(Fake(), at=AT) is None
    status = ra.get(CONFIG).json
    assert (status["configured"], status["enabled"], status["switched_on"]) == (False, False, True)
    assert ra.get("/api/ra/firms").json["enabled"] is False


def test_the_map_reads_indonesia_and_lists_the_buildings_near_a_hotspot(ra):
    pekanbaru = create_location(ra, name="KC Pekanbaru", **PEKANBARU)
    create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    fake = Fake(near_pekanbaru)
    result = firms.poll(fake, at=AT)
    assert (result.sources, result.read, result.kept, result.errors) == (3, 2, 2, [])
    # The last 7 days in requests of 5 days at most, for each VIIRS satellite, over Indonesia.
    assert len(fake.urls) == 6
    assert all("/94.7,-11.2,141.1,6.3/" in url for url in fake.urls)
    assert [url.rsplit("/", 2)[-2:] for url in fake.urls[:2]] == [
        ["5", "2026-11-17"],
        ["2", "2026-11-22"],
    ]
    # An hour later: from the day before the last read, nothing kept twice.
    fake.urls.clear()
    again = firms.poll(fake, at=AT + timedelta(hours=1))
    assert again.kept == 0 and fake.urls[0].endswith("/2/2026-11-22")
    assert db.session.scalar(db.select(db.func.count(RaFirmsHotspot.id))) == 2

    report = ra.get("/api/ra/firms").json
    assert (report["matching"], report["affected"], report["radius_km"]) == (2, 1, 5.0)
    first = report["items"][0]
    assert first["near"] is True and first["confidence"] == "high" and first["frp"] == 12.5
    assert report["items"][1]["near"] is False
    building = report["buildings"][0]
    assert (building["id"], building["count"], building["max_frp"]) == (pekanbaru["id"], 1, 12.5)
    assert building["nearest_km"] < 3
    assert report["source"].startswith("NASA FIRMS")
    assert ra.get("/api/ra/firms?days=1").json["matching"] == 1
    assert ra.get("/api/ra/firms?days=x").status_code == 422

    # Kept 7 days.
    firms.poll(Fake(), at=AT + timedelta(days=8))
    assert db.session.scalar(db.select(db.func.count(RaFirmsHotspot.id))) == 0
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get("/api/ra/firms").status_code == 200


def test_a_source_that_fails_is_reported_without_the_key(ra):
    def area(source, *_args):
        return b"Invalid MAP_KEY." if source == "VIIRS_NOAA21_NRT" else csv_of()

    result = firms.poll(Fake(area), at=AT)
    assert result.errors == ["VIIRS_NOAA21_NRT: FIRMS: Invalid MAP_KEY."]
    settings = admin_config.settings()
    assert settings.firms_polled_at == AT and KEY not in settings.firms_poll_error


def test_the_scheduled_map_read_runs_every_hour_while_on(ra):
    assert firms.poll_if_due(Fake(), at=AT) is not None
    assert firms.poll_if_due(Fake(), at=AT + timedelta(minutes=59)) is None
    assert firms.poll_if_due(Fake(), at=AT + timedelta(minutes=61)) is not None
    admin_config.settings().firms_enabled = False
    db.session.commit()
    assert firms.poll_if_due(Fake(), at=AT + timedelta(hours=3)) is None


def test_each_buildings_history_is_read_from_the_archive_then_near_real_time(ra):
    pekanbaru = create_location(ra, name="KC Pekanbaru", **PEKANBARU)

    def area(source, box, days, start):
        assert box.count(",") == 3 and float(box.split(",")[0]) > 101.3  # around the building
        rows = []
        for offset in range(days):
            day = start + timedelta(days=offset)
            if day in (date(2026, 3, 2), date(2026, 11, 20)):
                rows.append((0.5100, 101.4500, day.isoformat(), "0610", "n", 20.0))
                rows.append((0.5300, 101.4700, day.isoformat(), "0610", "h", 35.5))
                rows.append((0.6000, 101.5500, day.isoformat(), "0610", "h", 99.0))  # 15 km
        return csv_of(*rows)

    fake = Fake(area)
    first = firms.sync(fake, at=AT, limit=30)
    # The data availability, then 29 requests of 5 days going forward from a year ago.
    assert (first.buildings, first.requests, first.errors) == (1, 30, [])
    read = db.session.get(RaFirmsRead, pekanbaru["id"])
    assert read.held_from == date(2025, 11, 23) and read.read_until == date(2026, 4, 16)
    assert "/VIIRS_SNPP_SP/" in fake.urls[1]
    # The next runs go on from there, past the archive's last day in near real time.
    while firms.due_places(AT):
        firms.sync(fake, at=AT, limit=30)
    assert read.read_until == date(2026, 11, 22)
    for url in fake.urls:
        if "/area/" in url:
            source, _box, days, start = url.split("/")[-4:]
            last = date.fromisoformat(start) + timedelta(days=int(days) - 1)
            archive = last <= date(2026, 8, 31)
            assert source == ("VIIRS_SNPP_SP" if archive else "VIIRS_SNPP_NRT"), url
            assert archive or date.fromisoformat(start) >= date(2026, 9, 1), url
    days = db.session.scalars(db.select(RaFirmsDaily).order_by(RaFirmsDaily.day)).all()
    assert [(row.day, row.count, float(row.max_frp)) for row in days] == [
        (date(2026, 3, 2), 2, 35.5),
        (date(2026, 11, 20), 2, 35.5),
    ]

    seen = ra.get(f"/api/ra/locations/{pekanbaru['id']}/past-disasters?from=2026&to=2026").json
    fires = seen["firms"]
    assert (fires["hotspots"], fires["days"], fires["last"], fires["max_frp"]) == (
        4,
        2,
        "2026-11-20",
        35.5,
    )
    assert (fires["hazard_code"], fires["held_from"], fires["enabled"]) == (
        "H09",
        "2025-11-23",
        True,
    )
    assert [item["day"] for item in fires["items"]] == ["2026-11-20", "2026-03-02"]

    # A day later, only the last day read and the new one.
    fake.urls.clear()
    assert firms.sync_if_due(fake, at=AT + timedelta(days=1)) is not None
    assert [url.rsplit("/", 2)[-2:] for url in fake.urls if "/area/" in url] == [
        ["2", "2026-11-22"]
    ]


def test_a_building_that_fails_is_tried_again_later(ra):
    create_location(ra, name="KC Pekanbaru", **PEKANBARU)
    result = firms.sync(Fake(lambda *_args: RuntimeError("HTTP 503 from FIRMS.")), at=AT)
    assert result.errors == ["KC Pekanbaru: HTTP 503 from FIRMS."]
    assert firms.due_places(AT + timedelta(hours=1)) == []
    assert len(firms.due_places(AT + timedelta(hours=7))) == 1
    assert ra.get(CONFIG).json["history"]["failing"] == 1


def test_bcm_sets_firms(ra):
    pekanbaru = create_location(ra, name="KC Pekanbaru", **PEKANBARU)
    firms.poll(Fake(near_pekanbaru), at=AT)
    db.session.add(RaFirmsDaily(location_id=pekanbaru["id"], day=date(2026, 11, 20), count=3))
    db.session.add(RaFirmsRead(location_id=pekanbaru["id"], read_until=date(2026, 11, 22)))
    db.session.commit()
    status = ra.get(CONFIG).json
    assert status["sources"] == firms.DEFAULT_SOURCES and status["confidence"] == "nominal"
    assert status["hotspots"] == 2 and status["history"]["read"] == 1
    body = {
        "enabled": True,
        "radius_km": 10,
        "hazard_code": "H10",
        "sources": ["MODIS_NRT", "VIIRS_SNPP_NRT"],
        "confidence": "high",
        "every_days": 2,
    }
    saved = ra.put(CONFIG, json=body).json
    assert saved["sources"] == ["VIIRS_SNPP_NRT", "MODIS_NRT"] and saved["hazard_code"] == "H10"
    # A new radius and confidence: the history and the map are read again.
    assert saved["hotspots"] == 0 and saved["history"]["read"] == 0 and saved["polled_at"] is None
    assert db.session.scalar(db.select(db.func.count(RaFirmsDaily.day))) == 0
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.firms_settings_updated")
    ).one()
    assert set(event.detail["changed"]) == {
        "radius_km",
        "hazard_code",
        "sources",
        "confidence",
        "every_days",
    }

    for wrong, field in (
        ({"hazard_code": "H99"}, "hazard_code"),
        ({"sources": ["LANDSAT_NRT"]}, "sources"),
        ({"sources": []}, "sources"),
        ({"confidence": "maybe"}, "confidence"),
    ):
        refused = ra.put(CONFIG, json={**body, **wrong})
        assert refused.status_code == 422 and field in refused.json["details"]
    assert ra.post(f"{CONFIG}/read").json["polled_at"] is None
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(CONFIG, json=body).status_code == 403
