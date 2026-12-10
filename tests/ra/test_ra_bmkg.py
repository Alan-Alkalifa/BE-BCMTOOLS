"""BMKG earthquakes: reading the feeds, which earthquakes are kept (magnitude 5.0 or more, or
felt), the email to BCM when one is near a building or branch, the building map's list, and an
incident declared from one."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.cli import ra_poll_bmkg
from app.extensions import db
from app.models import AuditEvent, Menu, Permission, RaEarthquake, Role
from app.services.menus import SITES_MENU
from app.services.ra import admin_config, bmkg
from app.services.ra.crisis import QUAKE_HAZARD
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_playbook, seed_ra_formula
from tests.ra.test_ra_crisis import pinned

CRISES = "/api/ra/crises"
QUAKES = "/api/ra/earthquakes"
BOGOR = (-6.5944, 106.8060)  # a branch
BINTARO = (-6.271633, 106.719358)  # a building
MAKASSAR = (-5.1477, 119.4327)  # far from both


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    seed_playbook()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        bmkg.mail,
        "send",
        lambda to, subject, html, **kw: (
            sent.append({"to": to, "subject": subject, "html": html}) or True
        ),
    )
    return sent


def stamp(hours_ago: float) -> str:
    moment = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=hours_ago)
    return moment.isoformat()


def record(when: str, lat: float, lng: float, magnitude: str, **extra) -> dict:
    """A BMKG record as the feeds send it: every value is text."""
    return {
        "Tanggal": "06 Nov 2026",
        "Jam": "13:42:10 WIB",
        "DateTime": when,
        "Coordinates": f"{lat:.2f},{lng:.2f}",
        "Lintang": f"{abs(lat):.2f} {'LS' if lat < 0 else 'LU'}",
        "Bujur": f"{lng:.2f} BT",
        "Magnitude": magnitude,
        "Kedalaman": "10 km",
        "Wilayah": "Pusat gempa berada di darat 12 km Tenggara Kab. Bogor",
        **extra,
    }


def feeds(near: str, felt_small: str, far: str, small: str) -> dict:
    """The three feeds: a M5.6 near Bogor in all three (felt there, with a shakemap), a felt
    M3.4 near Bintaro, a M6.1 far away, a M4.2 nobody felt, and a record that doesn't parse."""
    bogor = record(near, *BOGOR, "5.6")
    return {
        "autogempa": {
            "Infogempa": {
                "gempa": {
                    **bogor,
                    "Potensi": "Gempa ini dirasakan untuk diteruskan pada masyarakat",
                    "Dirasakan": "IV Bogor, III Jakarta",
                    "Shakemap": "20261106134210.mmi.jpg",
                }
            }
        },
        "gempaterkini": {
            "Infogempa": {
                "gempa": [
                    {**bogor, "Potensi": "Tidak berpotensi tsunami"},
                    {**record(far, *MAKASSAR, "6.1"), "Potensi": "Tidak berpotensi tsunami"},
                    {**record(small, *BINTARO, "4.2"), "Potensi": "Tidak berpotensi tsunami"},
                ]
            }
        },
        "gempadirasakan": {
            "Infogempa": {
                "gempa": [
                    {**bogor, "Dirasakan": "IV Bogor, III Jakarta"},
                    {**record(felt_small, *BINTARO, "3.4"), "Dirasakan": "II Tangerang Selatan"},
                    {"DateTime": "not a date", "Magnitude": "x"},
                ]
            }
        },
    }


def feeder(data: dict, broken: str | None = None):
    def read(feed: str) -> dict:
        if feed == broken:
            raise OSError("timed out")
        return data[feed]

    return read


def places(client):
    return {
        "building": pinned(client, "Griya CIMB Niaga 2", BINTARO),
        "branch": pinned(client, "KCP Bogor Pajajaran", BOGOR, kind="branch"),
    }


def test_records_are_parsed_from_bmkgs_text():
    quake = bmkg.parse(
        {
            "DateTime": "2026-11-06T06:42:10+00:00",
            "Coordinates": "-6.59,106.81",
            "Magnitude": "5.6",
            "Kedalaman": "10 km",
            "Wilayah": "Pusat gempa di darat",
            "Shakemap": "20261106134210.mmi.jpg",
        },
        "autogempa",
    )
    assert quake.occurred_at == datetime(2026, 11, 6, 6, 42, 10)
    assert (quake.magnitude, quake.depth_km) == (Decimal("5.6"), 10)
    assert (quake.latitude, quake.longitude) == (Decimal("-6.59"), Decimal("106.81"))
    assert quake.key == "2026-11-06T06:42:10Z|-6.59,106.81"
    assert quake.is_felt is False and quake.shakemap == "20261106134210.mmi.jpg"
    # Without Coordinates: Lintang and Bujur (LS is south).
    fallback = bmkg.parse(
        {
            "DateTime": "2026-11-06T06:42:10+00:00",
            "Lintang": "1.14 LS",
            "Bujur": "120.15 BT",
            "Magnitude": "3.4",
            "Dirasakan": "III Sigi",
            "Shakemap": "../evil.jpg",
        },
        "autogempa",
    )
    assert (fallback.latitude, fallback.longitude) == (Decimal("-1.14"), Decimal("120.15"))
    assert fallback.is_felt is True  # it says where it was felt
    assert fallback.shakemap is None  # not a plain file name
    assert bmkg.parse({**record(stamp(1), 0, 120, "2.0")}, "gempadirasakan").is_felt is True
    for bad in ({"DateTime": "x", "Magnitude": "5"}, {"DateTime": stamp(1), "Magnitude": "5.0"}):
        with pytest.raises(ValueError):
            bmkg.parse(bad, "gempaterkini")


def test_poll_keeps_magnitude_5_or_felt_merged_from_the_feeds(ra, mails):
    data = feeds(near=stamp(1), felt_small=stamp(2), far=stamp(3), small=stamp(4))
    result = bmkg.poll(feeder(data))
    assert (result.read, result.skipped, result.errors) == (7, 1, [])
    rows = {
        str(row.magnitude): row
        for row in db.session.scalars(db.select(RaEarthquake).order_by(RaEarthquake.id))
    }
    # M5.6 (and felt), M6.1, and the felt M3.4; not the M4.2 nobody felt.
    assert set(rows) == {"5.6", "6.1", "3.4"}
    assert (result.kept, result.new) == (3, 3)
    bogor = rows["5.6"]
    assert bogor.feeds == ["autogempa", "gempadirasakan", "gempaterkini"]
    assert bogor.is_felt and bogor.felt == "IV Bogor, III Jakarta"
    assert bogor.tsunami == "Gempa ini dirasakan untuk diteruskan pada masyarakat"
    assert bogor.shakemap == "20261106134210.mmi.jpg"
    assert set(bogor.raw) == {"autogempa", "gempaterkini", "gempadirasakan"}
    settings = admin_config.settings()
    assert settings.bmkg_polled_at is not None and settings.bmkg_poll_error is None

    # The next run updates the same rows; nothing is added twice.
    again = bmkg.poll(feeder(data))
    assert (again.kept, again.new) == (3, 0)
    assert db.session.scalar(db.select(db.func.count(RaEarthquake.id))) == 3


def test_a_feed_that_fails_is_reported_and_the_others_still_count(ra, mails):
    data = feeds(near=stamp(1), felt_small=stamp(2), far=stamp(3), small=stamp(4))
    result = bmkg.poll(feeder(data, broken="gempadirasakan"))
    assert result.errors == ["gempadirasakan: timed out"]
    # Without the felt feed, the felt M3.4 isn't known; the rest is.
    magnitudes = {str(m) for m in db.session.scalars(db.select(RaEarthquake.magnitude))}
    assert magnitudes == {"5.6", "6.1"}
    assert admin_config.settings().bmkg_poll_error == "gempadirasakan: timed out"


def test_bcm_is_emailed_once_about_a_recent_earthquake_near_a_place(ra, mails):
    places(ra)
    sign_in(ra, RINA, roles=("bcm_user",))  # declares, but doesn't update: not emailed
    sign_in(ra, ALAN, roles=("bcm_admin",))
    data = feeds(near=stamp(1), felt_small=stamp(30), far=stamp(3), small=stamp(4))
    result = bmkg.poll(feeder(data))
    # The M5.6 is near both places; the felt M3.4 near Bintaro is older than a day; the M6.1
    # near no place.
    assert result.alerts == 1
    assert len(mails) == 1
    email = mails[0]
    assert email["to"] == [ALAN["email"]]
    assert email["subject"] == "Earthquake M5,6 near KCP Bogor Pajajaran: declare a disaster?"
    assert "KCP Bogor Pajajaran (branch), 0,7 km from the epicentre" in email["html"]
    assert "Griya CIMB Niaga 2 (building)" in email["html"]
    assert "Within 225 km:" in email["html"]
    assert "Source: BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)" in email["html"]
    assert "/sites/map?quake=" in email["html"]
    row = db.session.scalars(db.select(RaEarthquake).filter_by(magnitude=Decimal("5.6"))).one()
    assert row.alert_sent is True and len(row.alerted_location_ids) == 2

    # Never twice.
    assert bmkg.poll(feeder(data)).alerts == 0
    assert len(mails) == 1


def test_the_settings_change_what_is_kept_and_can_switch_it_off(ra, mails):
    assert ra.get("/api/admin/sites-config/bmkg").json == {
        "enabled": True,
        "min_magnitude": 5.0,
        "polled_at": None,
        "poll_error": None,
        "stale": True,
    }
    wrong = ra.put("/api/admin/sites-config/bmkg", json={"min_magnitude": 9.5})
    assert wrong.json["details"] == {"min_magnitude": "Use a magnitude from 3.0 to 9.0."}
    saved = ra.put(
        "/api/admin/sites-config/bmkg",
        json={"enabled": True, "min_magnitude": 6.0},
    )
    assert saved.status_code == 200, saved.json
    assert saved.json["min_magnitude"] == 6.0
    data = feeds(near=stamp(1), felt_small=stamp(2), far=stamp(3), small=stamp(4))
    bmkg.poll(feeder(data))
    # From 6.0: the M6.1 and the felt ones (the M5.6 was felt too).
    magnitudes = {str(m) for m in db.session.scalars(db.select(RaEarthquake.magnitude))}
    assert magnitudes == {"6.1", "5.6", "3.4"}

    ra.put("/api/admin/sites-config/bmkg", json={"enabled": False, "min_magnitude": 5.0})
    off = bmkg.poll(feeder(data, broken="autogempa"))
    assert off.read == 0 and off.errors == [
        "Earthquakes from BMKG are switched off (Sites configuration)."
    ]

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put("/api/admin/sites-config/bmkg", json={"enabled": True}).status_code == 403


def test_the_building_map_lists_recent_earthquakes_with_the_places_near(ra, mails):
    found = places(ra)
    data = feeds(near=stamp(1), felt_small=stamp(2), far=stamp(24 * 10), small=stamp(4))
    bmkg.poll(feeder(data))
    listed = ra.get(QUAKES).json
    assert listed["source"] == "BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
    assert listed["source_url"] == "https://data.bmkg.go.id/gempabumi/"
    assert (listed["stale"], listed["min_magnitude"]) == (False, 5.0)
    assert "alert_radius_km" not in listed
    assert (listed["hazard_code"], listed["can_declare"]) == ("H03", True)
    # The last 7 days, newest first: the far M6.1 ten days ago isn't listed.
    assert [item["magnitude"] for item in listed["items"]] == [5.6, 3.4]
    near = listed["items"][0]
    assert near["shakemap_url"] == "https://static.bmkg.go.id/20261106134210.mmi.jpg"
    assert [row["location"]["name"] for row in near["nearby"]] == [
        "KCP Bogor Pajajaran",
        "Griya CIMB Niaga 2",
    ]
    assert near["nearby"][0]["distance_m"] < 1000
    # Each earthquake's radius follows its magnitude.
    assert [item["alert_radius_km"] for item in listed["items"]] == [224.7, 25.4]
    assert near["incidents"] == []
    assert [item["magnitude"] for item in ra.get(f"{QUAKES}?days=30").json["items"]] == [
        5.6,
        3.4,
        6.1,
    ]

    # Declared from the earthquake: linked both ways.
    body = {
        "hazard_code": "H03",
        "latitude": near["latitude"],
        "longitude": near["longitude"],
        "radius_m": 100_000,
        "earthquake_id": near["id"],
        "description": "M5.6, felt IV in Bogor (BMKG).",
    }
    declared = ra.post(CRISES, json=body)
    assert declared.status_code == 201, declared.json
    assert declared.json["earthquake"]["magnitude"] == 5.6
    assert declared.json["affected_count"] == 2
    item = ra.get(QUAKES).json["items"][0]
    assert item["incidents"] == [
        {"id": declared.json["id"], "ref_no": declared.json["ref_no"], "status": "pending"}
    ]
    unknown = ra.post(CRISES, json={**body, "earthquake_id": 999})
    assert unknown.json["details"] == {"earthquake_id": "This earthquake is not in BCM Tools."}
    # Its hazard stays an earthquake, when declaring and when updating.
    flood = ra.post(CRISES, json={**body, "hazard_code": "H01"})
    assert flood.status_code == 422
    assert flood.json["details"] == {"hazard_code": QUAKE_HAZARD}
    changed = ra.put(
        f"{CRISES}/{declared.json['id']}", json={"hazard_code": "H01", "note": "Not a quake."}
    )
    assert changed.status_code == 422
    assert changed.json["details"] == {"hazard_code": QUAKE_HAZARD}
    assert found["branch"]["id"] in {row["location"]["id"] for row in item["nearby"]}

    # Anyone who reads the map sees the list; only who may declare gets the button.
    sign_in(ra, RINA, roles=("viewer",))
    assert ra.get(QUAKES).json["can_declare"] is False


def test_poll_bmkg_reads_saved_feeds_from_a_folder(ra, mails, app, tmp_path):
    data = feeds(near=stamp(1), felt_small=stamp(2), far=stamp(3), small=stamp(4))
    for name, payload in data.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")
    result = app.test_cli_runner().invoke(ra_poll_bmkg, ["--from", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Read 7 records: 3 earthquakes kept (3 new), 1 skipped, 0 emails to BCM." in (
        result.output
    )


def test_sites_configuration_has_its_own_permissions(ra):
    """sites.config.view reads Sites configuration (the earthquakes and the hazard types),
    sites.config.manage changes it. RA configuration's permissions don't open it, and its
    Past disasters and Emergency places need ra.config.* (tests/ra/test_ra_live_sources.py)."""

    def role(code: str, *permissions: str) -> None:
        held = list(
            db.session.scalars(db.select(Permission).where(Permission.code.in_(permissions)))
        )
        db.session.add(Role(code=code, name=code, description=code, permissions=held))
        db.session.commit()

    role("ra_config_only", "ra.config.view", "ra.config.manage")
    sign_in(ra, RINA, roles=("ra_config_only",))
    assert ra.get("/api/admin/sites-config/bmkg").status_code == 403
    assert ra.get("/api/admin/ra-config/settings").status_code == 200
    assert ra.get("/api/ra/hazard-types").json.get("can_edit") in (False, None)

    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.get("/api/admin/sites-config/bmkg").status_code == 200
    assert ra.get("/api/admin/ra-config/weather").status_code == 200
    assert ra.put("/api/admin/sites-config/bmkg", json={"enabled": False}).status_code == 403

    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.put("/api/admin/sites-config/bmkg", json={"enabled": False}).status_code == 200
    assert ra.get("/api/ra/hazard-types").json["can_edit"] is True


@pytest.mark.parametrize(
    ("magnitude", "km"),
    [(3.0, 17.1), (4.0, 46.1), (5.0, 124.0), (6.0, 333.8), (7.0, 898.5), (Decimal("5.6"), 224.7)],
)
def test_the_alert_radius_follows_the_magnitude(magnitude, km):
    """e^(M / 1.01 - 0.13) km, one decimal."""
    assert bmkg.alert_radius_km(magnitude) == km


def test_with_the_sites_menu_off_bmkg_is_stored_but_bcm_is_not_emailed(ra, mails):
    places(ra)
    sites = db.session.scalar(db.select(Menu).filter_by(code=SITES_MENU))
    if sites is None:
        sites = Menu(code=SITES_MENU, label="Sites", route="/sites")
        db.session.add(sites)
    sites.is_active = False
    db.session.commit()
    data = feeds(near=stamp(1), felt_small=stamp(30), far=stamp(3), small=stamp(4))
    result = bmkg.poll(feeder(data))
    # Polled and kept as usual, but no "declare a disaster?" email.
    assert (result.kept, result.alerts, mails) == (3, 0, [])
    row = db.session.scalars(db.select(RaEarthquake).filter_by(magnitude=Decimal("5.6"))).one()
    # Marked handled, so switching Sites on later never sends this old alert.
    assert row.alerted_at is not None and row.alert_sent is False
    audit = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.earthquake_alert_sent", target_id=row.id)
    ).one()
    assert audit.detail["sent"] is False and audit.detail["skipped"] == "Sites menu off"

    sites.is_active = True
    db.session.commit()
    assert bmkg.poll(feeder(data)).alerts == 0
    assert mails == []
