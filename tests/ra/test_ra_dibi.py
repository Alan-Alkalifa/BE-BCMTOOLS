"""Past disasters from BNPB's DIBI: reading it per year, the scheduled read, matching a building's
city to DIBI's regency, the suggested Historical of occurrence rating and RA configuration >
Past disasters."""

import json
from datetime import datetime, timedelta

import pytest
from click.testing import CliRunner

from app.cli import ra_sync_dibi
from app.extensions import db
from app.models import AuditEvent, RaPastDisaster
from app.services.ra import admin_config, dibi
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 17, 3, 0)
CONFIG = "/api/admin/ra-config/dibi"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def record(id_, when, regency="Kota Adm. Jakarta Selatan", category="Banjir", **extra):
    return {
        "id": id_,
        "dt": when,
        "provinsi": "DKI Jakarta",
        "kabupaten": regency,
        "id_kab_bps": "31.74",
        "jenis_bencana": category,
        "kategori_bencana": category,
        "is_bencana": True,
        "jumlah_kejadian": 1,
        "meninggal": 0,
        "rumah_rusak_berat": 2,
        "rumah_rusak_ringan": 3,
        **extra,
    }


def feeder(years: dict[int, list[dict]]):
    asked = []

    def read(year: int) -> list[dict]:
        asked.append(year)
        return years.get(year, [])

    read.asked = asked
    return read


def test_names_match_whatever_the_prefix():
    key = dibi.regency_key
    assert key("Kota Adm. Jakarta Selatan") == key("KOTA ADMINISTRASI JAKARTA SELATAN")
    assert key("Kota Adm. Jakarta Selatan") == "kota jakarta selatan"
    assert key("Kabupaten Bogor") == key("Kab. Bogor") == key("Bogor") == "bogor"
    assert key("Kota Bogor") == "kota bogor"


def test_the_workbooks_historical_scale():
    # Once 1, 2 to 5 times 2, 6 to 9 times 3, 10 to 14 times 4, 15 or more 5 (past 10 years).
    expected = {0: None, 1: 1, 2: 2, 5: 2, 6: 3, 9: 3, 10: 4, 14: 4, 15: 5, 40: 5}
    assert {times: dibi.historical_rating(times) for times in expected} == expected


def test_a_sync_reads_the_window_then_only_the_recent_years(ra):
    years = {
        2026: [record("a", "2026-11-10 14:00:00"), record("b", 1767225600000)],  # epoch ms
        2017: [record("c", "2017-02-01")],
        2025: [record("bad", None), record("d", "2025-03-01T08:00:00")],
    }
    first = feeder(years)
    result = dibi.sync(first, at=AT)
    # The first read: the last 10 years.
    assert first.asked == list(range(2017, 2027))
    assert (result.rows, result.errors) == (4, [])
    row = db.session.get(RaPastDisaster, "a")
    assert (row.regency_key, row.year, row.houses_damaged) == ("kota jakarta selatan", 2026, 5)
    assert db.session.get(RaPastDisaster, "b").occurred_at.year == 2026
    settings = admin_config.settings()
    assert (settings.dibi_synced_at, settings.dibi_error) == (AT, None)

    # Then the current and the previous year, and the window's years still without a row.
    years[2026] = [record("a", "2026-11-10 14:00:00")]
    again = feeder(years)
    dibi.sync(again, at=AT + timedelta(days=7))
    assert 2026 in again.asked and 2025 in again.asked and 2017 not in again.asked
    # A year read replaces that year's rows.
    assert db.session.get(RaPastDisaster, "b") is None


def test_a_year_that_fails_keeps_what_was_read_and_says_why(ra):
    dibi.sync(feeder({2026: [record("a", "2026-01-02")]}), at=AT, years=[2026])

    def broken(year: int):
        raise RuntimeError("HTTP 403 on /api/v1/chart/data")

    result = dibi.sync(broken, at=AT + timedelta(days=8), years=[2026, 2025, 2024])
    # DIBI refuses: the other years aren't tried this time.
    assert result.errors == ["2026: HTTP 403 on /api/v1/chart/data", "2025, 2024: not tried."]
    assert db.session.get(RaPastDisaster, "a") is not None
    settings = admin_config.settings()
    assert settings.dibi_error.startswith("2026: HTTP 403")
    assert settings.dibi_synced_at == AT  # the last read that worked


def test_the_scheduled_read_runs_when_due(ra):
    read = feeder({})
    assert dibi.sync_if_due(read, at=AT) is not None  # never read
    assert dibi.sync_if_due(read, at=AT + timedelta(days=6)) is None  # every 7 days
    assert dibi.sync_if_due(read, at=AT + timedelta(days=7)) is not None
    settings = admin_config.settings()
    settings.dibi_enabled = False
    db.session.commit()
    assert dibi.sync_if_due(read, at=AT + timedelta(days=30)) is None
    # Without a feeder in tests (DIBI_SCHEDULED off), it never goes to DIBI.
    settings.dibi_enabled = True
    db.session.commit()
    assert dibi.sync_if_due(at=AT + timedelta(days=30)) is None


def test_the_cli_reads_a_folder(ra, tmp_path):
    (tmp_path / "2026.json").write_text(
        json.dumps({"result": [{"data": [record("a", "2026-01-02")]}]}), encoding="utf-8"
    )
    out = CliRunner().invoke(ra_sync_dibi, ["--from", str(tmp_path), "--year", "2026"])
    assert out.exit_code == 0, out.output
    assert "Read 1 DIBI records for 2026." in out.output


def test_the_hazard_page_suggests_the_historical_rating(ra):
    floods = [record(f"f{n}", f"{2017 + n}-01-15") for n in range(7)]  # 7 in the window
    rows = [
        *floods,
        record("old", "2014-05-01"),  # before the window
        record("not", "2024-05-01", is_bencana=False),  # not a disaster
        record("fire", "2023-08-01", category="Kebakaran hutan dan lahan"),  # no hazard
        record("quake", "2022-08-01", category="Gempa bumi", jumlah_kejadian=2),
        record("bogor", "2022-08-01", regency="Bogor"),
    ]
    by_year: dict[int, list[dict]] = {}
    for row in rows:
        by_year.setdefault(int(row["dt"][:4]), []).append(row)
    dibi.sync(feeder(by_year), at=AT, years=sorted(by_year))

    # The test building's city is "Jakarta Selatan": DIBI's "Kota Adm. Jakarta Selatan".
    building = create_location(ra, name="Griya")
    history = ra.get(f"/api/ra/locations/{building['id']}/past-disasters").json
    assert (history["regency"], history["province"]) == ("Kota Adm. Jakarta Selatan", "DKI Jakarta")
    assert history["years"] == 10
    flood, quake = history["hazards"]["H01"], history["hazards"]["H03"]
    assert (flood["events"], flood["rating"], flood["kinds"]) == (7, 3, ["Banjir"])
    assert (quake["events"], quake["rating"]) == (2, 2)
    assert set(history["hazards"]) == {"H01", "H03"}

    # A city DIBI doesn't know: nothing matched, no suggestion.
    elsewhere = create_location(ra, name="Graha", city="Atlantis")
    nothing = ra.get(f"/api/ra/locations/{elsewhere['id']}/past-disasters").json
    assert (nothing["regency"], nothing["hazards"]) == (None, {})


def test_bcm_maps_dibi_categories_to_hazards(ra):
    dibi.sync(
        feeder({2026: [record("fire", "2026-08-01", category="Kebakaran hutan dan lahan")]}),
        at=AT,
        years=[2026],
    )
    view = ra.get(CONFIG).json
    assert (view["enabled"], view["every_days"], view["years"], view["rows"]) == (True, 7, 10, 1)
    fire = next(
        item for item in view["categories"] if item["category"] == "Kebakaran hutan dan lahan"
    )
    assert fire == {"category": "Kebakaran hutan dan lahan", "rows": 1, "hazard_code": None}
    assert {"category": "banjir", "rows": 0, "hazard_code": "H01"} in view["categories"]

    body = {
        "enabled": True,
        "every_days": 14,
        "years": 10,
        "hazards": {"Kebakaran hutan dan lahan": "H09", "Banjir": "H01"},
    }
    assert ra.put(CONFIG, json={**body, "hazards": {"Banjir": "H99"}}).json["details"] == {
        "hazards": "Not RA hazards: H99."
    }
    assert ra.put(CONFIG, json={**body, "every_days": 0}).status_code == 422
    saved = ra.put(CONFIG, json=body).json
    assert saved["every_days"] == 14
    assert {"category": "Kebakaran hutan dan lahan", "rows": 1, "hazard_code": "H09"} in saved[
        "categories"
    ]
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.dibi_settings_updated")
    ).one()
    assert event.detail["changed"]["every_days"] == {"from": 7, "to": 14}

    # Read at the scheduler's next run.
    admin_config.settings().dibi_synced_at = AT
    db.session.commit()
    assert ra.post(f"{CONFIG}/read").json["synced_at"] is None

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(CONFIG, json=body).status_code == 403


def _download(tmp_path, rows):
    """A DIBI download as the Tabular tab saves it: display names as the header."""
    import openpyxl

    header = [
        "Column1", "id", "Tanggal / Waktu Kejadian", "Tahun", "Provinsi", "Kode Kabupaten",
        "Kabupaten", "Nama Kejadian", "Jenis Bencana", "is_bencana", "Jumlah Kejadian",
        "Meninggal", "Rumah Rusak Berat",
    ]  # fmt: skip
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    path = tmp_path / "DIBI 20261116_090424.xlsx"
    book.save(path)
    return path


def test_a_dibi_download_is_imported_with_its_display_names(ra, tmp_path):
    when = datetime(2025, 12, 20, 17, 0, 1)
    path = _download(
        tmp_path,
        [
            [0, "a1", when, 2025, "DKI Jakarta", "31.74", "Kota Adm. Jakarta Selatan", "Banjir",
             "Banjir", True, 1, 0, 2],
            # A disaster split over two regencies counts once in each.
            [1, "a2", datetime(2025, 10, 30, 16, 0), 2025, "DKI Jakarta", "31.74",
             "Kota Adm. Jakarta Selatan", "Banjir", "Banjir", True, 0.5, 0, 0],
            [2, None, when, 2025, "DKI Jakarta", "31.74", "Kota Adm. Jakarta Selatan", "Banjir",
             "Banjir", True, 1, 0, 0],
        ],
    )  # fmt: skip
    with path.open("rb") as handle:
        sent = ra.post(f"{CONFIG}/import", data={"file": (handle, path.name)})
    assert sent.status_code == 200, sent.json
    assert (sent.json["read"], sent.json["kept"], sent.json["skipped"]) == (3, 2, 1)
    assert sent.json["status"]["rows"] == 2
    row = db.session.get(RaPastDisaster, "a1")
    assert (row.regency_key, row.category, row.kind, row.occurred_at) == (
        "kota jakarta selatan", "Banjir", "Banjir", when
    )  # fmt: skip
    assert db.session.get(RaPastDisaster, "a2").events == 1
    building = create_location(ra, name="Griya")
    flood = ra.get(f"/api/ra/locations/{building['id']}/past-disasters").json["hazards"]["H01"]
    assert (flood["events"], flood["rating"]) == (2, 2)

    # Importing again replaces by id and keeps the rest.
    with path.open("rb") as handle:
        assert ra.post(f"{CONFIG}/import", data={"file": (handle, path.name)}).json["kept"] == 2
    assert db.session.scalar(db.select(db.func.count(RaPastDisaster.id))) == 2
    assert db.session.scalars(db.select(AuditEvent).filter_by(event="ra.dibi_imported")).first()

    # The command does the same.
    out = CliRunner().invoke(ra_sync_dibi, ["--file", str(path)])
    assert out.exit_code == 0, out.output
    assert "Kept 2 of 3 records" in out.output

    bad = tmp_path / "notes.txt"
    bad.write_text("hello")
    with bad.open("rb") as handle:
        refused = ra.post(f"{CONFIG}/import", data={"file": (handle, "notes.txt")})
    assert refused.json["details"]["file"].startswith("Upload DIBI's download")


def test_records_dibi_sends_but_that_cant_be_read_are_an_error(ra):
    result = dibi.sync(feeder({2026: [{"what": 1}, {"what": 2}]}), at=AT, years=[2026])
    assert result.errors[0].startswith("2026: 2 records came back but none could be read")
    assert admin_config.settings().dibi_synced_at is None
    # Display names are read as well as column names.
    dibi.sync(
        feeder(
            {2026: [{"id": "x", "Tanggal / Waktu Kejadian": "2026-01-02", "Kabupaten": "Bogor"}]}
        ),
        at=AT,
        years=[2026],
    )
    assert db.session.get(RaPastDisaster, "x").regency_key == "bogor"


def test_the_charts_labelled_columns_are_asked_for_and_renamed_back():
    """DIBI's chart lists most columns as labelled SQL columns: asking only for plain names got
    id, is_bencana and menderita_mengungsi back, so nothing could be read."""
    offered = [
        "id",
        {"label": "Tanggal / Waktu Kejadian", "sqlExpression": "dt", "expressionType": "SQL"},
        {"label": "Kabupaten", "sqlExpression": "kabupaten", "expressionType": "SQL"},
        {"label": "Jenis Bencana", "sqlExpression": "kategori_bencana", "expressionType": "SQL"},
        {"label": "Odd", "sqlExpression": "CASE WHEN x THEN 1 END", "expressionType": "SQL"},
        "is_bencana",
    ]
    columns, names = dibi.chart_columns(offered)
    assert columns == offered
    assert names == {
        "Tanggal / Waktu Kejadian": "dt",
        "Kabupaten": "kabupaten",
        "Jenis Bencana": "kategori_bencana",
    }
    answer = {
        "id": "x",
        "Tanggal / Waktu Kejadian": 1767225600000,
        "Kabupaten": "Kota Adm. Jakarta Selatan",
        "Jenis Bencana": "Banjir",
        "is_bencana": True,
    }
    row = dibi.rename(answer, names)
    kept = dibi.to_row(row, AT)
    assert (kept.regency_key, kept.category, kept.year) == ("kota jakarta selatan", "Banjir", 2026)
    # Without the chart's list, every column of the chart by its plain name.
    plain = dibi.chart_columns(None)[0]
    assert plain[:3] == ["id", "dt", "minggu"]
    assert {"rumah_terendam", "jembatan_rusak", "id_kab_sdi"} <= set(plain)
    assert "id_kab_bps" not in plain


def test_a_year_dibi_is_slow_on_is_read_month_by_month():
    """DIBI timing out on a whole year: the year is read month by month, a month tried twice."""
    asked = []

    def slow_year(window):
        asked.append(window)
        if window == "2019-01-01 : 2020-01-01":
            raise TimeoutError("timed out")
        if window == "2019-03-01 : 2019-04-01" and asked.count(window) == 1:
            raise TimeoutError("timed out")
        return [{"window": window}]

    rows = dibi.read_year(2019, slow_year)
    assert len(rows) == 12
    assert asked[0] == "2019-01-01 : 2020-01-01"
    assert asked[1] == "2019-01-01 : 2019-02-01"
    assert asked.count("2019-03-01 : 2019-04-01") == 2
    assert asked[-1] == "2019-12-01 : 2020-01-01"

    # A year answered at once is one query.
    asked.clear()
    assert dibi.read_year(2020, slow_year) == [{"window": "2020-01-01 : 2021-01-01"}]
    assert asked == ["2020-01-01 : 2021-01-01"]

    # A month that fails twice fails the year, saying which month.
    def down_in_may(window):
        if window.startswith("2019-05") or window == "2019-01-01 : 2020-01-01":
            raise TimeoutError("timed out")
        return []

    with pytest.raises(RuntimeError, match="^May, timed out$"):
        dibi.read_year(2019, down_in_may)
