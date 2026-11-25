"""WHO's outbreak news (H11) and OpenAQ's air quality (H10): reading them, the scheduled reads,
the hazard page's suggestion and RA configuration > Past disasters."""

from datetime import date, datetime, timedelta
from urllib.parse import parse_qs

import pytest

from app.extensions import db
from app.models import AuditEvent, RaAirQuality, RaOutbreakNews
from app.services.ra import admin_config, air_quality, outbreaks
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 17, 3, 0)
WHO = "/api/admin/sites-config/outbreaks"
AIR = "/api/admin/sites-config/air-quality"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


# --- WHO -------------------------------------------------------------------------------------


def item(name, published, title="Poliomyelitis - Indonesia", don=None):
    return {"UrlName": name, "PublicationDate": published, "Title": title, "DonId": don}


ITEMS = [
    item("2024-DON500", "2024-01-11T19:23:24Z", don="2024-DON500"),
    item("2023-DON462", "2023-04-28T17:52:52Z", "Measles - Indonesia", "2023-DON462"),
    item("27-february-2019-polio-indonesia-en", "2019-02-27T00:00:00Z", don="2019DON"),
    # Republished in 2024: the name holds the real year or date.
    item("2004DON137", "2024-03-13T11:38:10Z", "Dengue fever in Indonesia", "2004DON137"),
    item("2012_08_10b-en", "2012-08-10T00:00:00Z", "Avian influenza - Indonesia"),
    item("2006_05_22-en", "2021-06-04T13:52:09Z", "Avian influenza - Indonesia"),
    item("", "2020-01-01T00:00:00Z"),  # no name: left out
]


def test_the_date_an_item_is_about():
    on = {row["UrlName"]: outbreaks.occurred_on(row) for row in ITEMS[:6]}
    assert on == {
        "2024-DON500": date(2024, 1, 11),
        "2023-DON462": date(2023, 4, 28),
        "27-february-2019-polio-indonesia-en": date(2019, 2, 27),
        "2004DON137": date(2004, 1, 1),
        "2012_08_10b-en": date(2012, 8, 10),
        "2006_05_22-en": date(2006, 5, 22),
    }


def test_the_feeds_query_asks_for_the_country(app):
    asked = parse_qs(outbreaks.query("Indonesia", "07b6ab29-8e22-4822-90ba-550907430f0d", 100))
    assert asked["$filter"] == [
        "regionscountries/any(x:x eq 07b6ab29-8e22-4822-90ba-550907430f0d) "
        "or contains(Title,'Indonesia')"
    ]
    assert (asked["$top"], asked["$skip"]) == (["100"], ["100"])


def test_who_news_suggests_the_epidemic_rating(ra):
    assert outbreaks.sync(lambda: ITEMS, at=AT) == 6
    building = create_location(ra, name="Griya")
    found = ra.get(f"/api/ra/locations/{building['id']}/past-disasters").json["outbreaks"]
    # In 2016-11 to 2026-11: 2019, 2023 and 2024.
    assert (found["hazard_code"], found["country"], found["events"], found["rating"]) == (
        "H11",
        "Indonesia",
        3,
        2,
    )
    assert found["items"][0] == {
        "title": "Poliomyelitis - Indonesia",
        "on": "2024-01-11",
        "url": "https://www.who.int/emergencies/disease-outbreak-news/item/2024-DON500",
    }

    # A read replaces the last one.
    outbreaks.sync(lambda: ITEMS[:1], at=AT)
    assert db.session.scalar(db.select(db.func.count(RaOutbreakNews.id))) == 1


def test_a_failed_who_read_keeps_the_news_and_waits(ra):
    outbreaks.sync(lambda: ITEMS, at=AT)

    def down():
        raise RuntimeError("HTTP 503 from WHO.")

    with pytest.raises(RuntimeError):
        outbreaks.sync(down, at=AT + timedelta(days=1))
    settings = admin_config.settings()
    assert settings.who_error == "HTTP 503 from WHO."
    assert db.session.scalar(db.select(db.func.count(RaOutbreakNews.id))) == 6
    # Due daily, but not again within RETRY_AFTER of a failure.
    assert not outbreaks.is_due(settings, AT + timedelta(days=1, hours=1))
    assert outbreaks.is_due(settings, AT + timedelta(days=1, hours=7))


def test_the_scheduled_who_read_runs_daily(ra):
    calls = []

    def feed():
        calls.append(1)
        return ITEMS

    assert outbreaks.sync_if_due(feed, at=AT) == 6
    assert outbreaks.sync_if_due(feed, at=AT + timedelta(hours=12)) is None
    assert outbreaks.sync_if_due(feed, at=AT + timedelta(days=1)) == 6
    admin_config.settings().who_enabled = False
    assert outbreaks.sync_if_due(feed, at=AT + timedelta(days=3)) is None
    assert len(calls) == 2


def test_bcm_sets_who_and_reads_it_now(ra, monkeypatch):
    view = ra.get(WHO).json
    assert (view["enabled"], view["hazard_code"], view["rows"]) == (True, "H11", 0)
    assert ra.put(WHO, json={"enabled": True, "hazard_code": "H99"}).json["details"] == {
        "hazard_code": "H99 is not an RA hazard."
    }
    saved = ra.put(WHO, json={"enabled": False, "hazard_code": "H12"}).json
    assert (saved["enabled"], saved["hazard_code"]) == (False, "H12")
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.outbreak_settings_updated")
    ).one()
    assert event.detail["changed"]["hazard_code"] == {"from": "H11", "to": "H12"}

    monkeypatch.setattr(outbreaks, "http_feeder", lambda: lambda: ITEMS)
    read = ra.post(f"{WHO}/read").json
    assert (read["rows"], read["error"], read["first"]) == (6, None, "2004-01-01")

    def broken():
        def read():
            raise RuntimeError("HTTP 500 from WHO.")

        return read

    monkeypatch.setattr(outbreaks, "http_feeder", broken)
    assert ra.post(f"{WHO}/read").json["error"] == "HTTP 500 from WHO."

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(WHO, json={"enabled": True, "hazard_code": "H11"}).status_code == 403


# --- OpenAQ ----------------------------------------------------------------------------------


def station(id_, distance, last="2026-11-16T00:00:00Z", pm25=True, name=None):
    sensors = [{"id": id_ * 10, "parameter": {"id": 2 if pm25 else 1, "name": "pm25"}}]
    if not pm25:
        sensors[0]["parameter"]["name"] = "pm10"
    return {
        "id": id_,
        "name": name or f"Station {id_}",
        "distance": distance,
        "sensors": sensors,
        "datetimeLast": {"utc": last},
    }


def day(on: date, value, coverage=100):
    return {
        "value": value,
        "period": {"datetimeFrom": {"local": f"{on.isoformat()}T00:00:00+07:00"}},
        "coverage": {"percentCoverage": coverage},
    }


class FakeOpenAQ:
    def __init__(self, stations, days):
        self.stations, self.days, self.calls = stations, days, []

    def __call__(self, path, params):
        self.calls.append((path, params))
        if path == "/v3/locations":
            return {"results": self.stations}
        page = params["page"]
        return {"results": self.days[(page - 1) * 1000 : page * 1000]}


def jakarta(client, name="Griya"):
    return create_location(client, name=name, latitude=-6.2088, longitude=106.8456)


def test_openaq_counts_unhealthy_days_at_the_nearest_station(ra):
    building = jakarta(ra)
    start = date(2024, 1, 1)
    days = [day(start + timedelta(days=n), 60 if n % 2 else 20) for n in range(1000)]
    days.append(day(date(2026, 11, 15), 140.26))
    days.append(day(date(2026, 11, 16), 300, coverage=30))  # thinly covered: left out
    fake = FakeOpenAQ(
        [
            station(1, 900, pm25=False),  # no PM2.5
            station(2, 1200, last="2024-01-01T00:00:00Z"),  # silent for more than a year
            station(3, 4800, name="Far"),
            station(4, 2500, name="US Embassy Jakarta South"),
        ],
        days,
    )
    result = air_quality.sync(fake, at=AT)
    assert (result.read, result.errors) == (1, [])
    assert fake.calls[0][1]["coordinates"] == "-6.2088,106.8456"
    # The days of sensor 40 page by 1000.
    assert [call[1]["page"] for call in fake.calls[1:]] == [1, 2]

    found = ra.get(f"/api/ra/locations/{building['id']}/past-disasters").json["air"]
    assert (found["station"], found["distance_km"], found["days"]) == (
        "US Embassy Jakarta South",
        2.5,
        1001,
    )
    assert (found["unhealthy_days"], found["rating"], found["threshold"]) == (501, 5, 55.4)
    assert found["worst"] == {"value": 140.3, "on": "2026-11-15"}
    assert found["latest"] == {"value": 140.3, "on": "2026-11-15"}
    assert (found["from"], found["hazard_code"]) == ("2024-01-01", "H10")


def test_a_building_without_a_station_says_so(ra):
    building = jakarta(ra)
    air_quality.sync(FakeOpenAQ([], []), at=AT)
    found = air_quality.view(_loc(building))
    assert found["station"] is None
    assert found["error"] == "No PM2.5 station that reported in the past year within 25 km."
    # Read again only after the interval.
    assert air_quality.due_locations(AT + timedelta(days=1), 10) == []
    assert len(air_quality.due_locations(AT + timedelta(days=7), 10)) == 1


def _loc(building):
    from app.models import RaLocation

    return db.session.get(RaLocation, building["id"])


def test_openaq_refusing_stops_the_run(ra):
    jakarta(ra, "One")
    jakarta(ra, "Two")

    def refuse(path, params):
        raise air_quality.StopReading("OpenAQ refused the API key (HTTP 401).")

    result = air_quality.sync(refuse, at=AT)
    assert result.read == 0
    settings = admin_config.settings()
    assert settings.openaq_error == "OpenAQ refused the API key (HTTP 401)."
    assert db.session.scalar(db.select(db.func.count(RaAirQuality.location_id))) == 0


def test_the_scheduled_openaq_read_needs_a_key(ra, app):
    jakarta(ra)
    create_location(ra, name="No point")  # without coordinates: never read
    fake = FakeOpenAQ([station(4, 2500)], [day(date(2026, 11, 1), 70)])
    assert air_quality.sync_if_due(fake, at=AT) is None  # no key
    app.config["OPENAQ_API_KEY"] = "test-key"
    assert air_quality.sync_if_due(fake, at=AT).read == 1
    assert air_quality.sync_if_due(fake, at=AT + timedelta(hours=1)) is None  # nothing due


def test_bcm_sets_openaq(ra, app):
    building = jakarta(ra)
    air_quality.sync(
        FakeOpenAQ([station(4, 2500)], [day(date(2026, 11, 1), 50)]), at=air_quality.now()
    )
    view = ra.get(AIR).json
    assert (view["configured"], view["locations"], view["read"], view["with_station"]) == (
        False,
        1,
        1,
        1,
    )
    body = {"enabled": True, "hazard_code": "H10", "threshold": 35.5, "every_days": 7}
    assert ra.put(AIR, json={**body, "threshold": 0}).json["details"] == {
        "threshold": "Use 1 to 500 µg/m³."
    }
    saved = ra.put(AIR, json=body).json
    # A new threshold: the building is read again at the next runs.
    assert (saved["threshold"], saved["read"]) == (35.5, 0)
    assert [row.id for row in air_quality.due_locations(AT, 10)] == [building["id"]]
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.air_quality_settings_updated")
    ).one()
    assert event.detail["changed"]["threshold"] == {"from": 55.4, "to": 35.5}
    # Until then the hazard page shows the last count with its own threshold.
    shown = ra.get(f"/api/ra/locations/{building['id']}/past-disasters").json["air"]
    assert (shown["threshold"], shown["unhealthy_days"]) == (55.4, 0)

    assert ra.post(f"{AIR}/read").json["read"] == 0

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(AIR, json=body).status_code == 403


# --- the building map's reports ----------------------------------------------------------------


def test_the_building_map_lists_who_news_newest_first(ra):
    outbreaks.sync(lambda: ITEMS, at=AT)
    report = ra.get("/api/ra/outbreaks").json
    assert (report["country"], report["total"], report["source"]) == (
        "Indonesia",
        6,
        "WHO Disease Outbreak News",
    )
    dates = [item["on"] for item in report["items"]]
    assert dates[:3] == ["2024-01-11", "2023-04-28", "2019-02-27"]
    assert report["items"][0]["url"].endswith("/2024-DON500")

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get("/api/ra/outbreaks").status_code == 200


def test_the_building_map_lists_air_quality_the_worst_first(ra):
    clean, dirty = jakarta(ra, "Clean"), jakarta(ra, "Dirty")
    jakarta(ra, "Not read")
    places = {row.id: row for row in [_loc(clean), _loc(dirty)]}
    air_quality.sync(
        FakeOpenAQ([station(4, 2500)], [day(date(2026, 11, 15), 12)]),
        at=AT,
        locations=[places[clean["id"]]],
    )
    air_quality.sync(
        FakeOpenAQ([station(5, 3100)], [day(date(2026, 11, 14), 80), day(date(2026, 11, 15), 160)]),
        at=AT,
        locations=[places[dirty["id"]]],
    )
    report = ra.get("/api/ra/air-quality").json
    assert (report["places"], report["threshold"], report["source"]) == (3, 55.4, "OpenAQ")
    assert [item["location_id"] for item in report["items"]] == [dirty["id"], clean["id"]]
    worst = report["items"][0]
    assert worst["latest"] == {"value": 160.0, "on": "2026-11-15", "band": "sangat_tidak_sehat"}
    assert (worst["unhealthy_days"], worst["rating"], worst["distance_km"]) == (2, 2, 3.1)
    assert report["items"][1]["latest"]["band"] == "baik"
    assert [air_quality.ispu(value) for value in (15.5, 15.6, 55.4, 150.4, 250.4, 251)] == [
        "baik",
        "sedang",
        "sedang",
        "tidak_sehat",
        "sangat_tidak_sehat",
        "berbahaya",
    ]


# --- review years ------------------------------------------------------------------------------


def test_each_hazard_keeps_its_review_years(ra):
    from tests.ra.test_ra_api import ASSESSMENTS, create

    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    years = {"code": "H01", "review_from_year": 2018, "review_to_year": 2025}
    saved = ra.put(url, json={"ratings": [years]})
    assert saved.status_code == 200, saved.json
    row = next(item for item in saved.json["ratings"] if item["code"] == "H01")
    assert (row["review_from_year"], row["review_to_year"]) == (2018, 2025)
    swapped = {**years, "review_from_year": 2025, "review_to_year": 2018}
    backwards = ra.put(url, json={"ratings": [swapped]})
    assert backwards.json["details"] == {
        "ratings.H01.review_to_year": "Cannot be before the from year."
    }
    later = ra.put(url, json={"ratings": [{"code": "H01", "review_to_year": 2100}]})
    assert "ratings.H01.review_to_year" in later.json["details"]


def test_the_hazard_page_counts_over_the_review_years(ra, monkeypatch):
    from app.services.ra import dibi

    monkeypatch.setattr(dibi, "now", lambda: AT)
    monkeypatch.setattr(outbreaks, "now", lambda: AT)
    rows = {
        year: [{"id": f"f{year}", "dt": f"{year}-02-01", "kabupaten": "Kota Adm. Jakarta Selatan",
                "kategori_bencana": "Banjir", "is_bencana": True}]
        for year in (2015, 2020, 2022, 2023)
    }  # fmt: skip
    dibi.sync(lambda year: rows.get(year, []), at=AT, years=sorted(rows))
    outbreaks.sync(lambda: ITEMS, at=AT)
    building = create_location(ra, name="Griya")
    url = f"/api/ra/locations/{building['id']}/past-disasters"
    # Without years: the last 10, this one included (2017 to 2026).
    plain = ra.get(url).json
    assert (plain["from_year"], plain["to_year"], plain["held_from"]) == (2017, 2026, 2015)
    assert plain["hazards"]["H01"]["events"] == 3
    picked = ra.get(f"{url}?from=2022&to=2023").json
    assert (picked["from"], picked["to"], picked["years"]) == ("2022-01-01", "2023-12-31", 2)
    assert picked["hazards"]["H01"]["events"] == 2
    assert picked["outbreaks"]["events"] == 1  # measles, April 2023
    assert (picked["air"]["from_year"], picked["air"]["to_year"]) == (2022, 2023)
    assert ra.get(f"{url}?from=2024&to=2020").json["details"] == {
        "to": "Cannot be before the from year."
    }
    assert ra.get(f"{url}?from=abc").status_code == 422


def test_who_news_on_the_map_filters_by_year(ra):
    outbreaks.sync(lambda: ITEMS, at=AT)
    report = ra.get("/api/ra/outbreaks?from=2019&to=2023").json
    assert [item["id"] for item in report["items"]] == [
        "2023-DON462",
        "27-february-2019-polio-indonesia-en",
    ]
    assert (report["matching"], report["total"], report["from_year"], report["to_year"]) == (
        2,
        6,
        2019,
        2023,
    )
    assert (report["first_year"], report["last_year"]) == (2004, 2024)


def test_openaq_days_are_kept_per_station_and_counted_by_year(ra):
    one, two = jakarta(ra, "One"), jakarta(ra, "Two")
    days = [day(date(2025, 6, 1), 70), day(date(2025, 6, 2), 30), day(date(2026, 1, 3), 90)]
    fake = FakeOpenAQ([station(4, 2500)], days)
    assert air_quality.sync(fake, at=AT).read == 2
    # One station near both: its days were read once.
    assert [call[0] for call in fake.calls].count("/v3/sensors/40/days") == 1
    from app.models import RaAirDaily

    assert db.session.scalar(db.select(db.func.count()).select_from(RaAirDaily)) == 3

    year_2025 = air_quality.view(_loc(one), from_year=2025, to_year=2025)
    assert (year_2025["days"], year_2025["unhealthy_days"], year_2025["worst"]) == (
        2,
        1,
        {"value": 70.0, "on": "2025-06-01"},
    )
    assert air_quality.view(_loc(two))["unhealthy_days"] == 2

    trend = ra.get(f"/api/ra/air-quality/{two['id']}/days?from=2026&to=2026").json
    assert trend["items"] == [{"day": "2026-01-03", "value": 90.0}]
    assert (trend["station"], trend["threshold"]) == ("Station 4", 55.4)
    assert ra.get("/api/ra/air-quality/999/days").status_code == 404
