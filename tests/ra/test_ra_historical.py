"""Master data > Historical data: every BNPB column kept (read from the chart and imported from
its download), and each source's tab with its filters, sorting, paging, buildings nearby and
Excel download. Nothing is read from outside: rows are written as each source's reader would."""

import io
from datetime import date, datetime
from decimal import Decimal

import pytest
from click.testing import CliRunner
from openpyxl import Workbook, load_workbook

from app.cli import ra_sync_dibi
from app.extensions import db
from app.models import (
    Menu,
    RaEarthquake,
    RaFirmsDaily,
    RaGdacsEvent,
    RaLocation,
    RaPastDisaster,
    RaSitesEvent,
    RaSitesEventLocation,
    RaWeatherWarning,
)
from app.services.ra import admin_config, crisis, dibi, historical
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 23, 4, 0)
BASE = "/api/ra/historical-data"
PIN = {"latitude": -6.2088, "longitude": 106.8215}  # Jakarta Selatan, Sudirman

# One record of DIBI's table chart, every column, as the chart answers (display names).
CHART_ROW = {
    "id": "4702fd99-445c-431a-b985-95af68143e90",
    "Tanggal / Waktu Kejadian": 1735689600000.0,
    "Minggu": 1,
    "Bulan": 1,
    "Tahun": 2025,
    "Kode Provinsi": 31,
    "Provinsi": "DKI Jakarta",
    "Kode Kabupaten": "31.74",
    "Kabupaten": "Kota Adm. Jakarta Selatan",
    "Kode Jenis Kejadian": 1010,
    "Nama Kejadian": "Banjir",
    "Jenis Bencana": "Banjir",
    "is_bencana": True,
    "Jumlah Kejadian": 0.5,
    "Meninggal": 1,
    "Hilang": 2,
    "Luka / Sakit": 3,
    "menderita_mengungsi": 40,
    "Rumah Rusak Berat": 2,
    "Rumah Rusak Sedang": 8,
    "Rumah Rusak Ringan": 3,
    "Rumah Terendam": 120,
    "Satuan Pendidikan Rusak": 4,
    "Rumah Ibadat Rusak": 5,
    "Fasilitas Pelayanan Kesehatan Rusak": 6,
    "Kantor Rusak": 7,
    "Jembatan Rusak": 9,
}
EXPECTED = {
    "week": 1,
    "month": 1,
    "year": 2025,
    "province_code": "31",
    "province": "DKI Jakarta",
    "regency_code": "31.74",
    "regency": "Kota Adm. Jakarta Selatan",
    "kind_code": "1010",
    "kind": "Banjir",
    "category": "Banjir",
    "is_disaster": True,
    "event_share": Decimal("0.5000"),
    "events": 1,
    "deaths": 1,
    "missing": 2,
    "injured": 3,
    "displaced": 40,
    "houses_heavy": 2,
    "houses_moderate": 8,
    "houses_light": 3,
    "houses_damaged": 13,
    "houses_flooded": 120,
    "schools_damaged": 4,
    "worship_damaged": 5,
    "health_damaged": 6,
    "offices_damaged": 7,
    "bridges_damaged": 9,
}


@pytest.fixture
def ra(signed_in, monkeypatch):
    monkeypatch.setattr(dibi, "now", lambda: AT)
    monkeypatch.setattr(crisis, "now", lambda: AT)
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def kept(row_id: str) -> RaPastDisaster:
    db.session.expire_all()
    return db.session.get(RaPastDisaster, row_id)


def assert_every_column(row: RaPastDisaster):
    for name, value in EXPECTED.items():
        assert getattr(row, name) == value, name
    assert row.occurred_at == datetime(2025, 1, 1)


# --- every BNPB column ---------------------------------------------------------------------------


def test_every_column_of_the_chart_is_kept_typed_with_the_record_as_sent(ra):
    names = {
        item["label"]: item["sqlExpression"]
        for item in [
            {"label": label, "sqlExpression": name}
            for label, name in (
                ("Tanggal / Waktu Kejadian", "dt"),
                ("Kode Kabupaten", "id_kab_sdi"),
                ("Rumah Terendam", "rumah_terendam"),
            )
        ]
    }
    # The chart's labels renamed back, the rest read by their display names.
    record = dibi.rename(CHART_ROW, names)
    dibi.sync(lambda year: [record] if year == 2025 else [], at=AT, years=[2025])
    row = kept(CHART_ROW["id"])
    assert_every_column(row)
    # The three house counts are their own columns; houses_damaged is their total.
    assert row.houses_heavy + row.houses_moderate + row.houses_light == row.houses_damaged
    assert row.source_row == record


def test_a_download_with_every_display_name_fills_the_same_columns(ra, tmp_path):
    book = Workbook()
    sheet = book.active
    header = [key for key in CHART_ROW if key != "Tanggal / Waktu Kejadian"]
    sheet.append(["Tanggal / Waktu Kejadian", *header])
    sheet.append([datetime(2025, 1, 1), *(CHART_ROW[key] for key in header)])
    path = tmp_path / "DIBI.xlsx"
    book.save(path)
    records = dibi.read_file(path.name, path.read_bytes())
    dibi.import_records(records)
    row = kept(CHART_ROW["id"])
    assert_every_column(row)
    assert row.source_row["Kode Kabupaten"] == "31.74"
    assert row.source_row["Tanggal / Waktu Kejadian"] == "2025-01-01T00:00:00"


def test_a_record_without_house_counts_has_no_total(ra):
    record = {"id": "x", "dt": "2025-02-03", "kabupaten": "Bogor"}
    row = dibi.to_row(record, AT)
    assert row.houses_damaged is None and row.houses_heavy is None
    assert row.month == 2 and row.source_row == record


def test_all_years_reads_every_year_of_the_window_again(ra, tmp_path):
    admin_config.settings().dibi_years = 3
    db.session.commit()
    asked = []

    def read(year):
        asked.append(year)
        return []

    import app.services.ra.dibi as module

    original = module.folder_feeder
    module.folder_feeder = lambda folder: read
    try:
        result = CliRunner().invoke(ra_sync_dibi, ["--from", str(tmp_path), "--all-years"])
    finally:
        module.folder_feeder = original
    assert result.exit_code == 0, result.output
    assert asked == [2024, 2025, 2026]
    assert dibi.window_years(date(2026, 5, 1)) == [2024, 2025, 2026]


# --- the page ------------------------------------------------------------------------------------


def test_it_is_open_to_ra_and_ra_branch_users_and_to_nobody_else(ra):
    assert ra.get(f"{BASE}/bnpb").status_code == 200
    for role in ("bcm_user", "ra_hq_user", "ra_branch_user"):
        sign_in(ra, RINA, roles=(role,))
        for url in ("bnpb", "filters", "bnpb/export"):
            assert ra.get(f"{BASE}/{url}").status_code == 200, (role, url)
    # A side the user doesn't have, and no RA access at all.
    assert ra.get(f"{BASE}/bnpb", query_string={"kind": "ho"}).status_code == 403
    assert ra.get(f"{BASE}/bnpb", query_string={"kind": "other"}).status_code == 422
    sign_in(ra, RINA, roles=("scca_user",))
    for url in ("bnpb", "filters", "bnpb/export"):
        assert ra.get(f"{BASE}/{url}").status_code == 403, url


def test_the_buildings_are_of_the_module_and_of_those_the_user_may_see(ra):
    add("a1", "2026-03-01")
    create_location(ra, name="Griya", city="Jakarta Selatan", **PIN)
    create_location(ra, name="KC Sudirman", city="Jakarta Selatan", kind="branch", **PIN)

    def seen(kind):
        options = ra.get(f"{BASE}/filters", query_string={"kind": kind}).json
        names = [item["label"].split(" · ")[-1] for item in options["buildings"]]
        record = listing(ra, "bnpb", kind=kind)["items"][0]
        near = ra.get(f"{BASE}/bnpb/a1/buildings", query_string={"kind": kind}).json["items"]
        rows = sheet(ra.get(f"{BASE}/bnpb/export", query_string={"kind": kind}))
        assert rows[1][rows[0].index("Buildings nearby")] == len(near) == record["nearby"]
        assert [item["name"] for item in near] == names
        return names

    # BCM sees every building of the module asking.
    assert seen("ho") == ["Griya"]
    assert seen("branch") == ["KC Sudirman"]
    # A user with no RA of theirs and no access scope rule for them sees the records only.
    sign_in(ra, RINA, roles=("bcm_user",))
    assert seen("ho") == [] and seen("branch") == []
    assert listing(ra, "bnpb", kind="ho")["total"] == 1


def test_the_menu_items_are_in_ra_ho_and_ra_branch_after_approval(ra):
    from app.services.admin import rbac

    rbac.sync()
    for group, route, code in (
        ("ra", "/ra/historical-data", "ra.access"),
        ("ra_branch", "/ra-branch/historical-data", "ra_branch.access"),
    ):
        item = db.session.scalars(db.select(Menu).filter_by(code=f"{group}.historical_data")).one()
        approval = db.session.scalars(db.select(Menu).filter_by(code=f"{group}.approval")).one()
        assert item.route == route and item.permission.code == code
        assert item.parent_id == approval.parent_id and item.sort_order > approval.sort_order


def test_an_unknown_tab_is_refused(ra):
    response = ra.get(f"{BASE}/news")
    assert response.status_code == 422 and "tab" in response.json["details"]


# --- BNPB ----------------------------------------------------------------------------------------


def add(id_, when, category="Banjir", regency="Kota Adm. Jakarta Selatan", **extra):
    row = dibi.to_row(
        {
            "id": id_,
            "dt": when,
            "provinsi": extra.pop("province", "DKI Jakarta"),
            "kabupaten": regency,
            "jenis_bencana": extra.pop("kind", category),
            "kategori_bencana": category,
            **extra,
        },
        AT,
    )
    db.session.add(row)
    db.session.commit()
    return row


@pytest.fixture
def bnpb(ra):
    add("a1", "2026-03-01", meninggal=5)
    add("a2", "2025-07-09", meninggal=1)
    add("a3", "2024-01-02", "Cuaca ekstrem", kind="Puting Beliung", meninggal=None)
    add("b1", "2025-06-02", "Longsor", "Bogor", province="Jawa Barat", meninggal=3)
    building = create_location(ra, name="Griya", city="Jakarta Selatan", **PIN)
    ra.ids = {"building": building["id"]}
    return ra


def listing(client, tab, **query):
    response = client.get(f"{BASE}/{tab}", query_string=query)
    assert response.status_code == 200, response.json
    return response.json


def ids(page):
    return [item["id"] for item in page["items"]]


def test_bnpb_lists_every_record_newest_first_with_its_columns(bnpb):
    page = listing(bnpb, "bnpb")
    assert ids(page) == ["a1", "a2", "b1", "a3"]
    assert page["total"] == 4 and page["name"] == "BNPB disaster records"
    first = page["items"][0]
    assert (first["year"], first["month"], first["month_name"]) == (2026, 3, "March")
    assert first["values"]["deaths"] == 5 and first["values"]["regency"] == (
        "Kota Adm. Jakarta Selatan"
    )
    assert first["values"]["event_type"] == "Disaster"  # Banjir -> H01, a disaster
    groups = {column["group"] for column in page["columns"]}
    assert {"When and where", "What happened", "People", "Houses", "Facilities damaged"} <= groups
    assert "record" not in {column["key"] for column in page["columns"]}  # download only
    # The record's regency has the building: one building nearby; Bogor has none.
    nearby = {item["id"]: item["nearby"] for item in page["items"]}
    assert nearby == {"a1": 1, "a2": 1, "b1": 0, "a3": 1}


def test_bnpb_filters(bnpb):
    assert ids(listing(bnpb, "bnpb", q="bogor")) == ["b1"]
    assert ids(listing(bnpb, "bnpb", hazard="H01")) == ["a1", "a2"]
    assert ids(listing(bnpb, "bnpb", province="jawa barat")) == ["b1"]
    assert ids(listing(bnpb, "bnpb", city="Jakarta Selatan")) == ["a1", "a2", "a3"]
    assert ids(listing(bnpb, "bnpb", building=bnpb.ids["building"])) == ["a1", "a2", "a3"]
    assert ids(listing(bnpb, "bnpb", year_from=2025, year_to=2025)) == ["a2", "b1"]
    assert ids(listing(bnpb, "bnpb", hazard_type="Longsor")) == ["b1"]
    assert ids(listing(bnpb, "bnpb", nearby="without")) == ["b1"]
    assert ids(listing(bnpb, "bnpb", nearby="with")) == ["a1", "a2", "a3"]
    assert ids(listing(bnpb, "bnpb", event_type="incident")) == []


def test_bnpb_sorts_a_number_column_with_empty_values_last(bnpb):
    assert ids(listing(bnpb, "bnpb", sort="deaths", order="desc")) == ["a1", "b1", "a2", "a3"]
    assert ids(listing(bnpb, "bnpb", sort="deaths", order="asc")) == ["a2", "b1", "a1", "a3"]


def test_paging(bnpb):
    page = listing(bnpb, "bnpb", page=2, page_size=3)
    assert ids(page) == ["a3"] and page["pages"] == 2 and page["total"] == 4


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({"year_from": "20x"}, "year_from"),
        ({"year_from": "2026", "year_to": "2020"}, "year_from"),
        ({"building": "abc"}, "building"),
        ({"nearby": "maybe"}, "nearby"),
        ({"sort": "regency"}, "sort"),
        ({"order": "up"}, "order"),
        ({"page_size": "500"}, "page_size"),
    ],
)
def test_a_value_that_cant_be_is_refused(bnpb, query, field):
    response = bnpb.get(f"{BASE}/bnpb", query_string=query)
    assert response.status_code == 422 and field in response.json["details"]


def test_the_buildings_near_a_bnpb_record(bnpb):
    response = bnpb.get(f"{BASE}/bnpb/a1/buildings")
    assert response.status_code == 200
    assert [item["name"] for item in response.json["items"]] == ["Griya"]
    assert response.json["items"][0]["distance_km"] is None  # the same regency or city
    assert bnpb.get(f"{BASE}/bnpb/b1/buildings").json["items"] == []
    assert bnpb.get(f"{BASE}/bnpb/zzz/buildings").status_code == 422


def sheet(response):
    assert response.status_code == 200
    book = load_workbook(io.BytesIO(response.data))
    return [list(row) for row in book.worksheets[0].iter_rows(values_only=True)]


def test_the_bnpb_download_has_every_column_ungrouped(bnpb):
    response = bnpb.get(f"{BASE}/bnpb/export", query_string={"year_from": 2025})
    assert response.headers["Content-Disposition"] == (
        'attachment; filename="BNPB disaster records - 2026-11-23.xlsx"'
    )
    rows = sheet(response)
    header = rows[0]
    for heading in ("Year", "Month", "Deaths", "Heavily damaged", "BNPB record number",
                    "Regency code", "Buildings nearby", "Source"):  # fmt: skip
        assert heading in header, heading
    assert [row[header.index("BNPB record number")] for row in rows[1:]] == ["a1", "a2", "b1"]
    assert rows[1][:2] == [2026, "March"]


def test_the_filters_offer_places_years_and_the_disaster_hazards(bnpb):
    options = bnpb.get(f"{BASE}/filters").json
    assert [tab["value"] for tab in options["tabs"]] == list(historical.TABS)
    assert "DKI Jakarta" in options["provinces"] and "Jawa Barat" in options["provinces"]
    assert "Bogor" in options["cities"]
    assert options["years"][:3] == [2026, 2025, 2024]
    assert options["buildings"][0]["label"].endswith("Griya")
    hazards = [item["value"] for item in options["hazards"]["bnpb"]]
    # Banjir -> H01, Longsor -> H02, Cuaca ekstrem -> H06: each a disaster.
    assert {"H01", "H02"} <= set(hazards)
    assert all(not item["label"].startswith("H0") for item in options["hazards"]["bnpb"])
    assert options["hazard_types"] == ["Banjir", "Cuaca ekstrem", "Longsor"]


def test_a_hazard_set_as_an_incident_is_not_offered_but_its_records_show(bnpb):
    crisis.set_hazard_type("H01", "incident", None)
    hazards = [item["value"] for item in bnpb.get(f"{BASE}/filters").json["hazards"]["bnpb"]]
    assert "H01" not in hazards
    assert ids(listing(bnpb, "bnpb", event_type="incident")) == ["a1", "a2"]


# --- the other sources ---------------------------------------------------------------------------


@pytest.fixture
def places(ra):
    jakarta = create_location(ra, name="Griya", city="Jakarta Selatan", **PIN)
    padang = create_location(
        ra, name="KC Padang", city="Padang", province="Sumatera Barat", latitude=-0.95,
        longitude=100.35,
    )  # fmt: skip
    for made, province in ((jakarta, "DKI Jakarta"), (padang, "Sumatera Barat")):
        db.session.get(RaLocation, made["id"]).province = province
    db.session.commit()
    ra.ids = {"jakarta": jakarta["id"], "padang": padang["id"]}
    return ra


def quake(key, when, magnitude, lat=-6.3, lon=106.9, **extra):
    return RaEarthquake(
        source_key=key,
        occurred_at=when,
        magnitude=Decimal(magnitude),
        depth_km=10,
        latitude=Decimal(str(lat)),
        longitude=Decimal(str(lon)),
        region="24 km BaratDaya Kab. Bogor",
        tsunami="Tidak berpotensi tsunami",
        felt="III Jakarta",
        first_seen_at=AT,
        updated_at=AT,
        **extra,
    )


def test_earthquakes_in_wib_with_buildings_within_the_alert_radius(places):
    db.session.add_all(
        [
            quake("q1", datetime(2025, 12, 31, 20, 0), "5.0"),  # 1 Jan 2026 03:00 WIB
            quake("q2", datetime(2025, 3, 1), "3.0", lat=-0.9, lon=100.4),  # near Padang only
            quake("q3", datetime(2024, 3, 1), "2.0", lat=5.0, lon=95.0),  # near no building
        ]
    )
    db.session.commit()
    page = listing(places, "earthquakes")
    first = page["items"][0]
    assert (first["year"], first["month"]) == (2026, 1)
    assert first["values"]["occurred_at"] == "2026-01-01T03:00:00"
    assert first["values"]["tsunami"] is False and first["values"]["magnitude"] == 5.0
    assert [item["nearby"] for item in page["items"]] == [1, 1, 0]
    # A place filter keeps the earthquakes with a building of that place nearby.
    assert [i["values"]["magnitude"] for i in listing(places, "earthquakes",
            province="Sumatera Barat")["items"]] == [3.0]  # fmt: skip
    assert listing(places, "earthquakes", building=places.ids["jakarta"])["total"] == 1
    assert listing(places, "earthquakes", year_from=2026)["total"] == 1
    assert (
        listing(places, "earthquakes", sort="magnitude", order="asc")["items"][0]["values"][
            "magnitude"
        ]
        == 2.0
    )
    assert listing(places, "earthquakes", hazard="H01")["total"] == 0
    first_id = first["id"]
    near = places.get(f"{BASE}/earthquakes/{first_id}/buildings").json["items"]
    assert [item["name"] for item in near] == ["Griya"] and near[0]["distance_km"] > 0


def test_gdacs_alerts_with_their_link_and_hazard(places):
    db.session.add(
        RaGdacsEvent(
            event_type="FL",
            event_id=1,
            alert_level="Orange",
            name="Flood in Indonesia",
            severity="Magnitude 0 (people affected 1200)",
            country="Indonesia",
            latitude=Decimal("-6.25"),
            longitude=Decimal("106.85"),
            from_at=datetime(2025, 2, 1),
            to_at=datetime(2025, 2, 3),
            report_url="https://www.gdacs.org/report.aspx?eventid=1",
            first_seen_at=AT,
            updated_at=AT,
        )
    )
    db.session.commit()
    item = listing(places, "gdacs", hazard="H01")["items"][0]
    assert item["source_url"] == "https://www.gdacs.org/report.aspx?eventid=1"
    assert item["values"]["alert"] == "Orange" and item["nearby"] == 1
    assert item["values"]["hazard"] != "H01"  # the hazard's name, not its code
    assert listing(places, "gdacs", hazard="H03")["total"] == 0


def test_weather_warnings_with_their_level_and_area(places):
    lat, lon = PIN["latitude"], PIN["longitude"]
    ring = [[lat - 1, lon - 1], [lat - 1, lon + 1], [lat + 1, lon + 1], [lat + 1, lon - 1]]
    db.session.add(
        RaWeatherWarning(
            id="w1",
            event="Thunderstorm",
            severity="Severe",
            province="DKI Jakarta",
            description="Heavy rain over Jakarta Selatan, Depok",
            effective_at=datetime(2025, 5, 1, 1, 0),
            expires_at=datetime(2025, 5, 1, 4, 0),
            polygons=[ring],
            min_lat=lat - 1,
            max_lat=lat + 1,
            min_lon=lon - 1,
            max_lon=lon + 1,
            first_seen_at=AT,
        )
    )
    db.session.commit()
    item = listing(places, "weather")["items"][0]
    assert item["values"]["level"] == {"label": "Siaga", "severity": "Severe"}
    assert item["values"]["effective_at"] == "2025-05-01T08:00:00"
    assert item["nearby"] == 1
    assert listing(places, "weather", city="Padang")["total"] == 0


def test_fires_one_row_per_building_and_day(places):
    db.session.add_all(
        [
            RaFirmsDaily(
                location_id=places.ids["padang"],
                day=date(2025, 8, 2),
                count=3,
                max_frp=Decimal(150),
            ),
            RaFirmsDaily(
                location_id=places.ids["jakarta"], day=date(2025, 8, 1), count=1, max_frp=Decimal(4)
            ),
        ]
    )
    db.session.commit()
    page = listing(places, "fires")
    assert [item["values"]["building"] for item in page["items"]] == ["KC Padang", "Griya"]
    assert [item["values"]["strength"] for item in page["items"]] == ["Strong", "Weak"]
    assert page["items"][0]["nearby"] is None
    assert "max_frp" not in {column["key"] for column in page["columns"]}
    assert listing(places, "fires", building=places.ids["jakarta"])["total"] == 1
    assert listing(places, "fires", q="padang")["total"] == 1
    rows = sheet(places.get(f"{BASE}/fires/export"))
    assert "Strongest fire (MW)" in rows[0] and rows[1][rows[0].index("Strongest fire (MW)")] == 150


def test_sites_events_with_the_buildings_they_affected(places):
    event = RaSitesEvent(
        ref_no="DS-2025-0001",
        type="disaster",
        hazard_code="H01",
        hazard_name="Banjir",
        status="closed",
        started_at=datetime(2025, 3, 4, 5, 6),
        closed_at=datetime(2025, 3, 9),
        latitude=Decimal("-6.2"),
        longitude=Decimal("106.8"),
        radius_m=5000,
        url="https://sites.example/disasters/1",
        read_at=AT,
    )
    db.session.add(event)
    db.session.flush()
    db.session.add(
        RaSitesEventLocation(event_id=event.id, location_id=places.ids["jakarta"], distance_km=1.25)
    )
    db.session.commit()
    item = listing(places, "sites")["items"][0]
    assert item["values"]["ref_no"] == "DS-2025-0001" and item["values"]["status"] == "Closed"
    assert item["source_url"] == "https://sites.example/disasters/1" and item["nearby"] == 1
    near = places.get(f"{BASE}/sites/{item['id']}/buildings").json["items"]
    assert near == [
        {"id": places.ids["jakarta"], "code": near[0]["code"], "name": "Griya",
         "city": "Jakarta Selatan", "distance_km": 1.25}
    ]  # fmt: skip
    assert listing(places, "sites", province="Sumatera Barat")["total"] == 0
    rows = sheet(places.get(f"{BASE}/sites/export"))
    assert rows[0][:2] == ["Year", "Month"] and rows[1][:2] == [2025, "March"]


@pytest.mark.parametrize("tab", historical.TABS)
def test_every_tab_answers_empty_and_downloads(ra, tab):
    page = listing(ra, tab)
    assert page["total"] == 0 and page["items"] == [] and page["columns"]
    rows = sheet(ra.get(f"{BASE}/{tab}/export"))
    assert rows[0][:2] == ["Year", "Month"] and len(rows) == 1
