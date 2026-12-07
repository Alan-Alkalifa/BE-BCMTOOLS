"""The region list behind a building's address (emsifa's "API Wilayah Indonesia"): the proxy,
its 30 day cache, the codes saved with a building and the past-disaster match of its city.
The source is faked: nothing here reaches the internet."""

import io
import json
import urllib.error
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import RaLocation, RaPastDisaster, RaWilayahCache
from app.services.ra import dibi, wilayah
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula
from tests.ra.test_ra_api import create_location

BASE = "https://www.emsifa.com/api-wilayah-indonesia/v2"
AT = datetime(2026, 12, 1, 3, 0)


def ref(code: str, name: str) -> dict:
    return {"id": code, "name": name, "has_path": False}


# The answers as the source sends them (field names read from the live files on 1 Dec 2026).
PROVINCE = ref("31", "Daerah Khusus Ibukota Jakarta")
REGENCY = ref("31.74", "Kota Administrasi Jakarta Selatan")
DISTRICT = ref("31.74.07", "Kebayoran Baru")
ANSWERS = {
    "provinces": [
        {**PROVINCE, "capital": "Jakarta", "lat": -6.17, "lng": 106.82, "elv": -4, "tz": 7,
         "population": 11038216, "total_area": 660.98, "has_path": True},
        {"id": "34", "name": "DAERAH ISTIMEWA YOGYAKARTA", "has_path": True},
        {"id": "11", "name": "Aceh", "has_path": True},
    ],
    "regencies/31": [
        REGENCY,
        ref("31.01", "Kabupaten Administrasi Kepulauan Seribu"),
    ],
    "regencies/34": [],
    "regencies/11": [],
    "districts/31.74": [DISTRICT, ref("31.74.01", "Tebet")],
    "districts/31.01": [],
    "villages/31.74.07": [
        {"id": "31.74.07.1007", "name": "Pulo", "postal_code": "12160", "lat": -6.2459,
         "lng": 106.809, "has_path": True},
        {"id": "31.74.07.1001", "name": "Melawai", "postal_code": "12160", "lat": -6.2456,
         "lng": 106.8022, "has_path": True},
    ],
    "postal-codes/12160": [
        {"id": "31.74.07.1001", "name": "Melawai", "postal_code": "12160", "has_path": False,
         "province": PROVINCE, "regency": REGENCY, "district": DISTRICT},
    ],
    # One polygon (a list of rings) and, for islands, a list of polygons.
    "paths/31.74.07.1001": {
        "id": "31.74.07.1001",
        "path": [[[-6.247, 106.806], [-6.248, 106.805], [-6.243, 106.798], [-6.247, 106.806]]],
    },
    "paths/31.01.01.1001": {
        "id": "31.01.01.1001",
        "path": [
            [[[-5.769, 106.553], [-5.770, 106.554], [-5.769, 106.553]]],
            [[[-5.690, 106.532], [-5.691, 106.531], [-5.690, 106.532]]],
        ],
    },
}  # fmt: skip


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def source(monkeypatch):
    """The faked source: `calls` are the paths read, `down` fails every read."""
    calls: list[str] = []
    state = {"down": False, "answers": dict(ANSWERS), "calls": calls, "requests": []}

    def fake(request, timeout):
        url = request.full_url
        assert url.startswith(f"{BASE}/") and url.endswith(".json") and timeout == 10
        path = url[len(BASE) + 1 : -len(".json")]
        calls.append(path)
        state["requests"].append(request)
        if state["down"]:
            raise urllib.error.URLError("timed out")
        if path not in state["answers"]:
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
        body = {"data": state["answers"][path], "meta": {"level": 1, "updated_at": "2026-11-29"}}
        return Answer(json.dumps(body).encode())

    monkeypatch.setattr(wilayah, "urlopen", fake)
    monkeypatch.setattr(wilayah, "now", lambda: AT)
    return state


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def test_each_lookup_answers_with_readable_names(ra, source):
    assert ra.get("/api/wilayah/provinces").json == {
        "items": [
            {"id": "11", "name": "Aceh"},
            {"id": "34", "name": "DI Yogyakarta"},
            {"id": "31", "name": "DKI Jakarta"},
        ]
    }
    assert ra.get("/api/wilayah/regencies/31").json["items"] == [
        {"id": "31.01", "name": "Kabupaten Kepulauan Seribu"},
        {"id": "31.74", "name": "Kota Jakarta Selatan"},
    ]
    assert [row["name"] for row in ra.get("/api/wilayah/districts/31.74").json["items"]] == [
        "Kebayoran Baru",
        "Tebet",
    ]
    assert ra.get("/api/wilayah/villages/31.74.07").json["items"][0] == {
        "id": "31.74.07.1001",
        "name": "Melawai",
        "postal_code": "12160",
        "lat": -6.2456,
        "lng": 106.8022,
    }
    assert ra.get("/api/wilayah/postal-codes/12160").json["items"] == [
        {
            "id": "31.74.07.1001",
            "name": "Melawai",
            "postal_code": "12160",
            "province": {"id": "31", "name": "DKI Jakarta"},
            "regency": {"id": "31.74", "name": "Kota Jakarta Selatan"},
            "district": {"id": "31.74.07", "name": "Kebayoran Baru"},
        }
    ]
    one = ra.get("/api/wilayah/paths/31.74.07.1001").json
    assert one["id"] == "31.74.07.1001" and len(one["polygons"]) == 1
    assert one["polygons"][0][0] == [-6.247, 106.806]
    # An area of several islands: one ring each.
    assert len(ra.get("/api/wilayah/paths/31.01.01.1001").json["polygons"]) == 2
    assert source["requests"][0].get_header("User-agent").startswith("BCM-Tools/")


@pytest.mark.parametrize(
    ("name", "readable"),
    [
        ("DKI JAKARTA", "DKI Jakarta"),
        ("Daerah Khusus Ibukota Jakarta", "DKI Jakarta"),
        ("DI YOGYAKARTA", "DI Yogyakarta"),
        ("KOTA ADMINISTRASI JAKARTA SELATAN", "Kota Jakarta Selatan"),
        ("Kota Adm. Jakarta Barat", "Kota Jakarta Barat"),
        ("KABUPATEN BOGOR", "Kabupaten Bogor"),
        ("KOTO XI TARUSAN", "Koto XI Tarusan"),
        ("  Jawa   Barat ", "Jawa Barat"),
    ],
)
def test_names_are_saved_as_people_write_them(name, readable):
    assert wilayah.readable(name) == readable


def test_an_answer_is_kept_30_days_in_the_database(ra, source, monkeypatch):
    ra.get("/api/wilayah/provinces")
    ra.get("/api/wilayah/provinces")
    assert source["calls"] == ["provinces"]
    assert db.session.get(RaWilayahCache, "provinces").fetched_at == AT

    monkeypatch.setattr(wilayah, "now", lambda: AT + timedelta(days=29))
    ra.get("/api/wilayah/provinces")
    assert source["calls"] == ["provinces"]
    monkeypatch.setattr(wilayah, "now", lambda: AT + timedelta(days=31))
    ra.get("/api/wilayah/provinces")
    assert source["calls"] == ["provinces", "provinces"]


def test_the_older_copy_answers_while_the_source_is_down(ra, source, monkeypatch):
    ra.get("/api/wilayah/regencies/31")
    source["down"] = True
    monkeypatch.setattr(wilayah, "now", lambda: AT + timedelta(days=40))
    response = ra.get("/api/wilayah/regencies/31")
    assert response.status_code == 200 and len(response.json["items"]) == 2


@pytest.mark.parametrize(
    "path",
    [
        "provinces",
        "regencies/31",
        "districts/31.74",
        "villages/31.74.07",
        "postal-codes/12160",
        "paths/31.74.07.1001",
    ],
)
def test_a_503_says_why_when_the_source_is_down_and_nothing_is_cached(ra, source, path):
    source["down"] = True
    response = ra.get(f"/api/wilayah/{path}")
    assert response.status_code == 503
    assert response.json == {
        "error": "service_unavailable",
        "message": "The region list can't be reached right now.",
    }
    assert db.session.query(RaWilayahCache).count() == 0


def test_an_unexpected_answer_is_not_cached(ra, source):
    source["answers"]["provinces"] = [{"nama": "Aceh"}]
    assert ra.get("/api/wilayah/provinces").status_code == 503
    assert db.session.query(RaWilayahCache).count() == 0


@pytest.mark.parametrize(
    "path", ["regencies/3x", "regencies/31.74", "districts/..", "villages/31", "paths/abc"]
)
def test_a_code_that_cannot_exist_is_never_asked_for(ra, source, path):
    assert ra.get(f"/api/wilayah/{path}").status_code == 404
    assert source["calls"] == []


def test_a_region_or_postal_code_that_does_not_exist(ra, source):
    assert ra.get("/api/wilayah/regencies/99").status_code == 404
    assert ra.get("/api/wilayah/postal-codes/99999").json == {"items": []}
    assert ra.get("/api/wilayah/postal-codes/1x").json == {"items": []}


def test_the_region_list_needs_the_location_read_permission(ra, source):
    sign_in(ra, RINA, roles=("scca_user",))
    assert ra.get("/api/wilayah/provinces").status_code == 403
    sign_in(ra, RINA, roles=("ra_branch_user",))
    assert ra.get("/api/wilayah/provinces").status_code == 200


def test_sync_wilayah_fills_provinces_cities_and_districts(app, source):
    result = app.test_cli_runner().invoke(args=["ra", "sync-wilayah"])
    assert result.exit_code == 0, result.output
    assert "3 provinces, 2 cities and regencies, 2 districts in the cache" in result.output
    assert sorted(source["calls"]) == sorted(
        ["provinces", "regencies/11", "regencies/31", "regencies/34",
         "districts/31.01", "districts/31.74"]
    )  # fmt: skip
    source["calls"].clear()
    assert app.test_cli_runner().invoke(args=["ra", "sync-wilayah"]).exit_code == 0
    assert source["calls"] == []
    assert app.test_cli_runner().invoke(args=["ra", "sync-wilayah", "--force"]).exit_code == 0
    assert len(source["calls"]) == 6


def test_sync_wilayah_stops_when_the_source_is_down(app, source):
    source["down"] = True
    result = app.test_cli_runner().invoke(args=["ra", "sync-wilayah"])
    assert result.exit_code == 1
    assert source["calls"] == ["provinces"]
    source["down"] = False
    source["answers"] = {"provinces": [ref(str(code), f"P{code}") for code in range(11, 21)]}
    source["calls"].clear()
    result = app.test_cli_runner().invoke(args=["ra", "sync-wilayah", "--force"])
    # The provinces answer, then every city list is missing: stopped after five.
    assert result.exit_code == 1 and "Stopped" in result.output
    assert len(source["calls"]) == 1 + wilayah.GIVE_UP_AFTER


# --- the codes saved with a building ---------------------------------------------------------

CODES = {"province_code": "31", "regency_code": "31.74", "district_code": "31.74.07"}


def test_a_building_saves_the_codes_picked_from_the_list(ra):
    location = create_location(ra, city="Kota Jakarta Selatan", **CODES)
    url = f"/api/ra/locations/{location['id']}"
    saved = ra.get(url).json
    assert {key: saved[key] for key in CODES} == CODES

    # The same names again keep the codes; a name changed without its code drops that code.
    ra.put(url, json={"province": ADDRESS["province"], "city": "Kota Jakarta Selatan"})
    assert ra.get(url).json["regency_code"] == "31.74"
    changed = ra.put(url, json={"city": "Depok"}).json
    assert (changed["province_code"], changed["regency_code"], changed["district_code"]) == (
        "31", None, "31.74.07",
    )  # fmt: skip
    cleared = ra.put(url, json={"province_code": None, "district_code": None}).json
    assert cleared["province_code"] is None and cleared["province"] == ADDRESS["province"]


def test_a_code_in_the_wrong_shape_is_refused(ra):
    response = ra.post(
        "/api/ra/locations",
        json={**ADDRESS, "name": "Wrong code", "regency_code": "3174"},
    )
    assert response.status_code == 422 and "regency_code" in response.json["details"]


@pytest.mark.parametrize(
    ("emsifa", "dibi_name"),
    [
        ("Kota Administrasi Jakarta Selatan", "Kota Adm. Jakarta Selatan"),
        ("Kabupaten Administrasi Kepulauan Seribu", "Kab. Adm. Kepulauan Seribu"),
        ("Kabupaten Bogor", "Bogor"),
        ("Kota Bogor", "Kota Bogor"),
    ],
)
def test_a_city_from_the_region_list_matches_dibis_regency(ra, emsifa, dibi_name):
    db.session.add(
        RaPastDisaster(
            id="d1", occurred_at=datetime(2026, 1, 2), year=2026, regency=dibi_name,
            regency_key=dibi.regency_key(dibi_name), is_disaster=True, category="Banjir",
            synced_at=AT,
        )
    )  # fmt: skip
    db.session.commit()
    location = create_location(ra, city=wilayah.readable(emsifa))
    assert dibi.match(db.session.get(RaLocation, location["id"])) == dibi.regency_key(dibi_name)
