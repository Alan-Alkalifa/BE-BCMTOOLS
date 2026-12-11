"""The hazard rating form's Historical card: each outside source's records for one hazard around
one building, per month, and the Excel file of them. Nothing is read from outside: the sources'
stored rows are written straight into the tables, as each source's own reader would have."""

import io
from datetime import date, datetime
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from app.extensions import db
from app.models import (
    RaAirDaily,
    RaAirQuality,
    RaFirmsDaily,
    RaFirmsRead,
    RaGdacsEvent,
    RaGdeltArticle,
    RaGdeltDaily,
    RaGdeltRead,
    RaLocation,
    RaMediacloudDaily,
    RaMediacloudHazardRead,
    RaMediacloudStory,
    RaOutbreakNews,
    RaPastDisaster,
    RaSitesEvent,
    RaSitesEventLocation,
    RaWeatherWarning,
)
from app.services.ra import admin_config, air_quality, dibi, firms, mediacloud, past_records
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 23, 4, 0)
READ = datetime(2026, 11, 22, 1, 0)
# The test building: Jakarta Selatan, pinned at Sudirman.
PIN = {"latitude": -6.2088, "longitude": 106.8215}


@pytest.fixture
def ra(signed_in, monkeypatch):
    monkeypatch.setattr(dibi, "now", lambda: AT)
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


@pytest.fixture
def building(ra):
    made = create_location(ra, name="Griya", **PIN)
    db.session.get(RaLocation, made["id"]).code = "HO-001"
    db.session.commit()
    return made


def records(ra, building, code, years="from=2021&to=2022"):
    response = ra.get(
        f"/api/ra/locations/{building['id']}/past-disasters/records?code={code}&{years}"
    )
    assert response.status_code == 200, response.json
    return {source["key"]: source for source in response.json["sources"]}


def rows_of(source):
    return [
        {key: row[key] for key in (c["key"] for c in source["columns"])} for row in source["rows"]
    ]


def dibi_record(id_, when, category="Banjir", kind="Banjir", regency="Kota Adm. Jakarta Selatan"):
    return RaPastDisaster(
        id=id_,
        occurred_at=when,
        year=when.year,
        province="DKI Jakarta",
        regency=regency,
        regency_key=dibi.regency_key(regency),
        kind=kind,
        category=category,
        is_disaster=True,
        events=1,
        synced_at=READ,
    )


# --- BNPB DIBI -----------------------------------------------------------------------------------


def test_dibi_rows_are_the_records_of_the_regency_grouped_by_the_month_they_happened(ra, building):
    settings = admin_config.settings()
    settings.dibi_synced_at = READ
    db.session.add_all(
        [
            dibi_record("a", datetime(2021, 3, 4)),
            dibi_record("b", datetime(2021, 3, 20)),
            dibi_record("c", datetime(2022, 1, 9), kind="Banjir bandang"),
            dibi_record("far", datetime(2021, 3, 4), regency="Bogor"),  # another regency
            dibi_record("old", datetime(2019, 3, 4)),  # outside the review years
            dibi_record("fire", datetime(2021, 5, 4), category="Gempa bumi"),  # another hazard
        ]
    )
    db.session.commit()

    source = records(ra, building, "H01")["dibi"]
    assert [column["label"] for column in source["columns"]] == [
        "Type of event",
        "Type of hazard",
        "Name of hazard",
        "Area",
        "Year",
        "Month",
        "Times",
    ]
    assert rows_of(source) == [
        {
            "event_type": "Disaster",
            "hazard_type": "Banjir",
            "hazard": "Banjir bandang",
            "area": "Kota Adm. Jakarta Selatan, DKI Jakarta",
            "year": 2022,
            "month": 1,
            "times": 1,
        },
        {
            "event_type": "Disaster",
            "hazard_type": "Banjir",
            "hazard": "Banjir",
            "area": "Kota Adm. Jakarta Selatan, DKI Jakarta",
            "year": 2021,
            "month": 3,
            "times": 2,
        },
    ]
    assert (source["name"], source["total"]) == ("BNPB DIBI", 3)
    assert source["read_at"] == "2026-11-22T01:00:00Z"


def test_a_city_dibi_does_not_know_has_a_section_with_no_rows_and_the_reason(ra):
    nowhere = create_location(ra, name="Graha", city="Atlantis")
    source = records(ra, nowhere, "H01")["dibi"]
    assert source["rows"] == [] and source["total"] == 0
    assert "Atlantis" in source["error"]


def test_the_review_years_default_to_the_last_ten(ra, building):
    settings = admin_config.settings()
    settings.dibi_synced_at = READ
    db.session.add_all(
        [dibi_record("a", datetime(2017, 3, 4)), dibi_record("b", datetime(2016, 3, 4))]
    )
    db.session.commit()
    found = ra.get(f"/api/ra/locations/{building['id']}/past-disasters/records?code=H01").json
    assert (found["from_year"], found["to_year"]) == (2017, 2026)
    source = next(item for item in found["sources"] if item["key"] == "dibi")
    assert [(row["year"], row["month"]) for row in source["rows"]] == [(2017, 3)]


# --- BCM Sites -----------------------------------------------------------------------------------


def test_sites_has_a_row_per_event_that_affected_the_building(ra, building):
    settings = admin_config.settings()
    settings.sites_events_read_at = READ
    event = RaSitesEvent(
        ref_no="DS-2021-0001",
        type="disaster",
        hazard_code="H01",
        status="closed",
        started_at=datetime(2021, 3, 4, 5, 6),
        closed_at=datetime(2021, 3, 9),
        latitude=Decimal("-6.2"),
        longitude=Decimal("106.8"),
        radius_m=5000,
        description="Flooded basement",
        url="https://sites.example/DS-2021-0001",
        read_at=READ,
    )
    elsewhere = RaSitesEvent(
        ref_no="DS-2021-0002",
        type="disaster",
        hazard_code="H01",
        status="open",
        started_at=datetime(2021, 4, 4),
        latitude=Decimal("0"),
        longitude=Decimal("100"),
        radius_m=1000,
        read_at=READ,
    )
    db.session.add_all([event, elsewhere])
    db.session.flush()
    db.session.add(
        RaSitesEventLocation(event_id=event.id, location_id=building["id"], distance_km=1.25)
    )
    db.session.commit()

    source = records(ra, building, "H01")["sites"]
    # Year and Month of the start come first; Started keeps the exact date and time.
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Reference",
        "Started",
        "Status",
        "Radius",
        "Distance",
        "Description",
    ]
    assert rows_of(source) == [
        {
            "year": 2021,
            "month": 3,
            "ref_no": "DS-2021-0001",
            "started_at": "2021-03-04T05:06:00Z",
            "status": "Closed",
            "radius_km": 5.0,
            "distance_km": 1.25,
            "description": "Flooded basement",
        }
    ]
    assert source["rows"][0]["ref_no_url"] == "https://sites.example/DS-2021-0001"
    assert source["total"] == 1
    assert [(column["key"], column["type"]) for column in source["columns"][:2]] == [
        ("year", "year"),
        ("month", "month"),
    ]


def test_sites_events_come_newest_year_month_and_start_first(ra, building):
    admin_config.settings().sites_events_read_at = READ
    starts = [
        datetime(2021, 3, 4),
        datetime(2022, 1, 9),
        datetime(2021, 3, 20),
        datetime(2021, 11, 1),
    ]  # noqa: E501
    for number, start in enumerate(starts, 1):
        event = RaSitesEvent(
            ref_no=f"DS-{number}",
            type="disaster",
            hazard_code="H01",
            status="open",
            started_at=start,
            latitude=Decimal("-6.2"),
            longitude=Decimal("106.8"),
            radius_m=5000,
            read_at=READ,
        )
        db.session.add(event)
        db.session.flush()
        db.session.add(
            RaSitesEventLocation(event_id=event.id, location_id=building["id"], distance_km=1)
        )
    db.session.commit()

    rows = records(ra, building, "H01")["sites"]["rows"]
    assert [(row["year"], row["month"], row["ref_no"]) for row in rows] == [
        (2022, 1, "DS-2"),
        (2021, 11, "DS-4"),
        (2021, 3, "DS-3"),  # the 20th before the 4th
        (2021, 3, "DS-1"),
    ]


# --- GDACS ---------------------------------------------------------------------------------------


def gdacs_event(event_id, start, level="Green", kind="FL", lat=-6.25, lon=106.85):
    return RaGdacsEvent(
        event_type=kind,
        event_id=event_id,
        alert_level=level,
        latitude=lat,
        longitude=lon,
        from_at=start,
        to_at=start,
        first_seen_at=READ,
        updated_at=READ,
    )


def test_gdacs_counts_the_alerts_within_the_radius_per_month(ra, building):
    settings = admin_config.settings()
    settings.gdacs_polled_at = READ
    db.session.add_all(
        [
            gdacs_event(1, datetime(2021, 3, 2), "Green"),
            gdacs_event(2, datetime(2021, 3, 20), "Orange", lat=-6.30, lon=106.90),
            gdacs_event(3, datetime(2021, 3, 21), "Red", lat=-0.9, lon=100.4),  # Padang: too far
            gdacs_event(4, datetime(2021, 3, 22), "Red", kind="EQ"),  # another hazard's type
            gdacs_event(5, datetime(2022, 1, 5), "Green"),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H01")["gdacs"]
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Alerts",
        "Highest alert level",
        "Nearest distance",
    ]
    rows = rows_of(source)
    assert [(row["year"], row["month"], row["alerts"], row["highest"]) for row in rows] == [
        (2022, 1, 1, "Green"),
        (2021, 3, 2, "Orange"),
    ]
    assert rows[1]["nearest_km"] == pytest.approx(5.5, abs=0.5)
    assert source["total"] == 3


def test_a_source_that_needs_a_pin_says_so_when_the_building_has_none(ra):
    flat = create_location(ra, name="Flat", city="Atlantis")
    db.session.get(RaLocation, flat["id"]).latitude = None
    admin_config.settings().gdacs_polled_at = READ
    db.session.commit()
    source = records(ra, flat, "H01")["gdacs"]
    assert source["rows"] == [] and "no coordinates" in source["error"]


# --- NASA FIRMS ----------------------------------------------------------------------------------


def test_firms_counts_the_days_with_hotspots_and_the_hotspots_per_month(ra, building, monkeypatch):
    monkeypatch.setattr(firms, "configured", lambda: True)
    db.session.add(
        RaFirmsRead(location_id=building["id"], read_at=READ, held_from=date(2021, 1, 1))
    )
    db.session.add_all(
        [
            RaFirmsDaily(location_id=building["id"], day=date(2021, 3, 1), count=4),
            RaFirmsDaily(location_id=building["id"], day=date(2021, 3, 2), count=1),
            RaFirmsDaily(location_id=building["id"], day=date(2019, 3, 2), count=9),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H09")["firms"]
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Days with hotspots",
        "Hotspots",
    ]
    assert rows_of(source) == [{"year": 2021, "month": 3, "days": 2, "hotspots": 5}]
    assert (source["total"], source["read_at"]) == (5, "2026-11-22T01:00:00Z")


# --- BMKG weather warnings -----------------------------------------------------------------------


def warning(id_, when, event, lat=-6.2, lon=106.8):
    ring = [[lat - 1, lon - 1], [lat - 1, lon + 1], [lat + 1, lon + 1], [lat + 1, lon - 1]]
    return RaWeatherWarning(
        id=id_,
        event=event,
        effective_at=when,
        expires_at=when,
        first_seen_at=READ,
        polygons=[ring],
        min_lat=lat - 1,
        max_lat=lat + 1,
        min_lon=lon - 1,
        max_lon=lon + 1,
    )


def test_weather_counts_the_warnings_over_the_building_and_names_their_types(ra, building):
    admin_config.settings().weather_polled_at = READ
    db.session.add_all(
        [
            warning("a", datetime(2021, 3, 2), "Hujan lebat"),
            warning("b", datetime(2021, 3, 9), "Angin kencang"),
            warning("c", datetime(2021, 3, 10), "Hujan lebat"),
            warning("d", datetime(2021, 3, 11), "Hujan lebat", lat=-0.9, lon=100.4),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H06")["weather"]
    assert rows_of(source) == [
        {"year": 2021, "month": 3, "warnings": 3, "types": "Angin kencang, Hujan lebat"}
    ]
    assert source["total"] == 3


# --- WHO outbreak news ---------------------------------------------------------------------------


def test_who_counts_the_news_items_per_month_they_are_about(ra, building):
    admin_config.settings().who_synced_at = READ
    db.session.add_all(
        [
            RaOutbreakNews(id="a", title="Cholera", occurred_on=date(2021, 3, 1), synced_at=READ),
            RaOutbreakNews(id="b", title="Measles", occurred_on=date(2021, 3, 9), synced_at=READ),
            RaOutbreakNews(id="c", title="Polio", occurred_on=date(2022, 6, 9), synced_at=READ),
            RaOutbreakNews(id="d", title="Old", occurred_on=date(2015, 6, 9), synced_at=READ),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H11")["who"]
    assert [column["label"] for column in source["columns"]] == ["Year", "Month", "News items"]
    assert rows_of(source) == [
        {"year": 2022, "month": 6, "items": 1},
        {"year": 2021, "month": 3, "items": 2},
    ]
    assert source["total"] == 3


# --- OpenAQ --------------------------------------------------------------------------------------


def test_openaq_counts_the_days_above_the_threshold_and_the_highest_day_per_month(
    ra, building, monkeypatch
):
    monkeypatch.setattr(air_quality, "configured", lambda: True)
    db.session.add(
        RaAirQuality(
            location_id=building["id"],
            station_name="Gelora",
            sensor_id=7,
            threshold=Decimal("55.0"),
            read_at=READ,
        )
    )
    db.session.add_all(
        [
            RaAirDaily(sensor_id=7, day=date(2021, 3, 1), value=Decimal("60.5")),
            RaAirDaily(sensor_id=7, day=date(2021, 3, 2), value=Decimal("80.0")),
            RaAirDaily(sensor_id=7, day=date(2021, 3, 3), value=Decimal("20.0")),
            RaAirDaily(sensor_id=7, day=date(2021, 4, 3), value=Decimal("20.0")),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H10")["openaq"]
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Days above the threshold",
        "Highest daily PM2.5",
    ]
    assert rows_of(source) == [
        {"year": 2021, "month": 4, "days_above": 0, "highest": 20.0},
        {"year": 2021, "month": 3, "days_above": 2, "highest": 80.0},
    ]
    assert source["total"] == 2


# --- Media Cloud and GDELT -----------------------------------------------------------------------


def test_media_cloud_counts_the_stories_per_month_with_the_latest_headline(
    ra, building, monkeypatch
):
    monkeypatch.setattr(mediacloud, "configured", lambda: True)
    db.session.add(RaMediacloudHazardRead(hazard_code="H14", read_at=READ))
    key = "jakarta selatan"
    db.session.add_all(
        [
            RaMediacloudDaily(city_key=key, hazard_code="H14", day=date(2021, 3, 1), count=2),
            RaMediacloudDaily(city_key=key, hazard_code="H14", day=date(2021, 3, 5), count=1),
            RaMediacloudDaily(city_key=key, hazard_code="H14", day=date(2021, 4, 5), count=1),
            RaMediacloudStory(
                city_key=key,
                hazard_code="H14",
                url="https://news.example/old",
                url_hash="1",
                title="Older fire",
                published_on=date(2021, 3, 1),
            ),
            RaMediacloudStory(
                city_key=key,
                hazard_code="H14",
                url="https://news.example/new",
                url_hash="2",
                title="Newer fire",
                published_on=date(2021, 3, 5),
            ),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H14")["mediacloud"]
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Stories",
        "Latest headline",
    ]
    assert rows_of(source) == [
        {"year": 2021, "month": 4, "stories": 1, "headline": ""},  # no longer kept
        {"year": 2021, "month": 3, "stories": 3, "headline": "Newer fire"},
    ]
    assert source["rows"][1]["headline_url"] == "https://news.example/new"
    assert source["total"] == 4


def test_gdelt_counts_the_articles_per_month_with_the_latest_headline(ra, building):
    key = "jakarta selatan"
    db.session.add(
        RaGdeltRead(city_key=key, hazard_code="H01", city="Jakarta Selatan", read_at=READ)
    )
    db.session.add_all(
        [
            RaGdeltDaily(city_key=key, hazard_code="H01", day=date(2021, 3, 1), count=5),
            RaGdeltDaily(city_key=key, hazard_code="H01", day=date(2021, 3, 2), count=2),
            RaGdeltArticle(
                city_key=key,
                hazard_code="H01",
                url="https://news.example/a",
                url_hash="1",
                title="Banjir di Jakarta",
                seen_at=datetime(2021, 3, 2, 8),
            ),
        ]
    )
    db.session.commit()

    source = records(ra, building, "H01")["gdelt"]
    assert [column["label"] for column in source["columns"]] == [
        "Year",
        "Month",
        "Articles",
        "Latest headline",
    ]
    assert rows_of(source) == [
        {"year": 2021, "month": 3, "articles": 7, "headline": "Banjir di Jakarta"}
    ]
    assert source["rows"][0]["headline_url"] == "https://news.example/a"


# --- which sources have a section ----------------------------------------------------------------


def test_the_sections_come_in_one_order_and_only_for_sources_on_and_linked_to_the_hazard(
    ra, building
):
    found = ra.get(
        f"/api/ra/locations/{building['id']}/past-disasters/records?code=H01&from=2021&to=2022"
    ).json["sources"]
    # H01 is linked to DIBI's Banjir, Sites, GDACS's flood and GDELT's flood keywords; FIRMS,
    # BMKG, WHO and OpenAQ belong to other hazards, Media Cloud has no key.
    assert [source["key"] for source in found] == ["dibi", "sites", "gdacs", "gdelt"]
    # Nothing is read yet: each says so, with no rows.
    assert all(source["read_at"] is None and source["rows"] == [] for source in found)

    settings = admin_config.settings()
    settings.gdacs_enabled = False
    settings.dibi_enabled = False
    db.session.commit()
    again = ra.get(
        f"/api/ra/locations/{building['id']}/past-disasters/records?code=H01&from=2021&to=2022"
    ).json["sources"]
    assert [source["key"] for source in again] == ["sites", "gdelt"]


def test_the_error_of_the_last_read_comes_with_the_section(ra, building):
    settings = admin_config.settings()
    settings.dibi_error = "2026: HTTP 403"
    db.session.commit()
    assert records(ra, building, "H01")["dibi"]["error"] == "2026: HTTP 403"


# --- access and input ----------------------------------------------------------------------------


def test_the_records_need_the_same_access_as_the_past_disasters(ra, building):
    url = f"/api/ra/locations/{building['id']}/past-disasters/records?code=H01"
    assert ra.get(url).status_code == 200
    assert ra.get(f"/api/ra/locations/{building['id']}/past-disasters").status_code == 200
    sign_in(ra, RINA, roles=())
    assert ra.get(url).status_code == 403
    assert ra.get(f"{url}&export=1".replace("records", "records/export")).status_code == 403
    assert ra.get(f"/api/ra/locations/{building['id']}/past-disasters").status_code == 403


def test_a_missing_or_malformed_code_and_bad_years_are_refused(ra, building):
    base = f"/api/ra/locations/{building['id']}/past-disasters/records"
    assert ra.get(base).status_code == 422
    assert "code" in ra.get(f"{base}?code=").json["details"]
    assert ra.get(f"{base}?code=H01;DROP").status_code == 422
    assert ra.get(f"{base}?code=H01&from=2022&to=2021").status_code == 422
    assert ra.get("/api/ra/locations/99999/past-disasters/records?code=H01").status_code == 404


# --- the Excel file ------------------------------------------------------------------------------


def test_the_export_has_a_sheet_per_source_with_the_columns_and_rows_of_the_card(ra, building):
    admin_config.settings().dibi_synced_at = READ
    admin_config.settings().sites_events_read_at = READ
    db.session.add_all(
        [
            dibi_record("a", datetime(2021, 3, 4)),
            dibi_record("b", datetime(2021, 3, 20)),
            # A value that starts like a formula stays text.
            dibi_record("c", datetime(2022, 1, 9), kind="=SUM(1)"),
            RaGdeltDaily(
                city_key="jakarta selatan", hazard_code="H01", day=date(2021, 3, 1), count=3
            ),
        ]
    )
    db.session.commit()

    response = ra.get(
        f"/api/ra/locations/{building['id']}/past-disasters/records/export"
        "?code=H01&from=2021&to=2022"
    )
    assert response.status_code == 200
    assert response.mimetype == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "HO-001 H01 past occurrences 2021-2022.xlsx" in response.headers["Content-Disposition"]
    book = load_workbook(io.BytesIO(response.data))
    # The same sources in the same order; GDACS is on but has no rows: header only.
    assert book.sheetnames == ["BNPB DIBI", "BCM Sites", "GDACS", "GDELT"]
    sheet = book["BNPB DIBI"]
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
    # The header row in capitals; Year and Month in the card's place, newest first.
    assert rows[0] == [
        "TYPE OF EVENT",
        "TYPE OF HAZARD",
        "NAME OF HAZARD",
        "AREA",
        "YEAR",
        "MONTH",
        "TIMES",
    ]  # noqa: E501
    assert rows[1][2:] == ["=SUM(1)", "Kota Adm. Jakarta Selatan, DKI Jakarta", 2022, "January", 1]
    assert sheet["C2"].data_type == "s"
    assert sheet["E2"].data_type == "n"  # the year is a number
    assert rows[2][4:] == [2021, "March", 2]
    assert sheet["A1"].font.bold
    assert [cell.value for cell in book["GDACS"][1]] == [
        "YEAR",
        "MONTH",
        "ALERTS",
        "HIGHEST ALERT LEVEL",
        "NEAREST DISTANCE",
    ]
    assert book["GDACS"].max_row == 1
    assert [[c.value for c in row] for row in book["GDELT"].iter_rows()][1] == [
        2021,
        "March",
        3,
        None,
    ]


def test_the_export_name_uses_the_building_code(ra, building):
    location = db.session.get(RaLocation, building["id"])
    assert (
        past_records.export_name(location, "H03", 2016, 2026)
        == "HO-001 H03 past occurrences 2016-2026.xlsx"
    )
    location.code = None
    assert past_records.export_name(location, "H03", 2016, 2026).startswith(
        f"building-{location.id} H03"
    )


def test_a_hazard_no_source_covers_exports_a_workbook_that_opens(ra, building):
    response = ra.get(f"/api/ra/locations/{building['id']}/past-disasters/records/export?code=H99")
    assert response.status_code == 200
    assert load_workbook(io.BytesIO(response.data)).sheetnames == ["Past occurrences"]
