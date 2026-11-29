"""Master data > BCP scenario and procedure: seeded from the template, edited live, copied into
the BCP configuration draft."""

import pytest

from app.extensions import db
from app.models import Menu
from app.services.bcp import config
from tests.conftest import ALAN, sign_in

BASE = "/api/masterdata/bcp-scenarios"
CONFIG = "/api/admin/bcp-config/versions"
SEED = [
    "k1_alternate_site",
    "k1_work_from_home",
    "k2_bankwide_a_b_down",
    "k2_bankwide_a_down_b_up",
    "k2_local",
    "k3_staff_shortage",
    "k4_pandemic",
    "k5_endpoint",
    "k5_ransomware",
]


@pytest.fixture
def admin(client):
    config.seed()
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    return client


def save(client, scenarios):
    return client.put(BASE, json={"scenarios": scenarios})


def test_seed_on_first_read(admin):
    body = admin.get(BASE).json
    assert [row["code"] for row in body["scenarios"]] == SEED
    assert body["conditions"][0]["code"] == "k1_main_site"
    staff = next(row for row in body["scenarios"] if row["code"] == "k3_staff_shortage")
    assert [p["code"] for p in staff["procedures"]] == ["report", "facilitate"]


def test_save_updates_the_open_draft(admin):
    draft = admin.post(CONFIG).json
    scenarios = admin.get(BASE).json["scenarios"]
    scenarios[5]["name"] = "Kekurangan karyawan kritikal"
    assert save(admin, scenarios).status_code == 200
    after = admin.get(f"{CONFIG}/{draft['code']}").json
    names = {row["code"]: row["name"] for row in after["payload"]["scenarios"]}
    assert names["k3_staff_shortage"] == "Kekurangan karyawan kritikal"
    assert any(
        c["path"][:3] == ["scenarios", "k3_staff_shortage", "name"] for c in after["changes"]
    )
    active = admin.get(f"{CONFIG}/V1").json
    names = {row["code"]: row["name"] for row in active["payload"]["scenarios"]}
    assert names["k3_staff_shortage"] == "Kekurangan karyawan"


def test_published_scenario_codes_cannot_be_removed(admin):
    scenarios = admin.get(BASE).json["scenarios"]
    without = [row for row in scenarios if row["code"] != "k5_ransomware"]
    response = save(admin, without)
    assert response.status_code == 422
    assert "Make it inactive instead" in response.json["details"]["scenarios"]
    scenarios[-1]["active"] = False
    assert save(admin, scenarios).status_code == 200


def test_unknown_condition_is_rejected(admin):
    scenarios = admin.get(BASE).json["scenarios"]
    scenarios[0]["condition_code"] = "k9_flood"
    response = save(admin, scenarios)
    assert response.status_code == 422
    assert "k9_flood" in response.json["details"]["scenarios"]


def test_condition_without_active_scenario_is_a_problem(admin):
    draft = admin.post(CONFIG).json
    scenarios = admin.get(BASE).json["scenarios"]
    for row in scenarios:
        if row["condition_code"] == "k3_staff_shortage":
            row["active"] = False
    assert save(admin, scenarios).status_code == 200
    problems = admin.get(f"{CONFIG}/{draft['code']}").json["problems"]
    assert any("condition k3_staff_shortage has no active scenario" in p for p in problems)


def test_procedure_form_round_trip(admin):
    draft = admin.post(CONFIG).json
    scenarios = admin.get(BASE).json["scenarios"]
    scenarios[0]["procedures"][0]["form"] = "Form Relokasi F-01"
    assert save(admin, scenarios).json["scenarios"][0]["procedures"][0]["form"] == (
        "Form Relokasi F-01"
    )
    snapshot = admin.get(f"{CONFIG}/{draft['code']}").json["payload"]["scenarios"]
    assert snapshot[0]["procedures"][0]["form"] == "Form Relokasi F-01"


def test_permissions(client):
    config.seed()
    db.session.commit()
    sign_in(client, ALAN)
    assert client.get(BASE).status_code == 403
    menu = db.session.scalar(db.select(Menu).where(Menu.code == "masterdata.bcp_scenario"))
    assert menu.route == "/masterdata/bcp-scenarios"


def test_scenarios_part_is_read_only_in_config(admin):
    draft = admin.post(CONFIG).json
    response = admin.put(
        f"{CONFIG}/{draft['code']}/parts/scenarios",
        json={"revision": draft["revision"], "value": []},
    )
    assert response.status_code == 404


def test_new_draft_and_publish_take_the_master(admin):
    scenarios = admin.get(BASE).json["scenarios"]
    scenarios[0]["description"] = "Deskripsi baru"
    assert save(admin, scenarios).status_code == 200
    draft = admin.post(CONFIG).json
    assert draft["payload"]["scenarios"][0]["description"] == "Deskripsi baru"


def test_save_withdraws_a_pending_publication_request(admin):
    from tests.bcp.factories import sign_fixed_steps

    draft = sign_fixed_steps(admin, admin.post(CONFIG).json)
    url = f"{CONFIG}/{draft['code']}"
    requested = admin.post(url + "/request-publish", json={"revision": draft["revision"]})
    assert requested.status_code == 200, requested.json
    scenarios = admin.get(BASE).json["scenarios"]
    scenarios[5]["name"] = "Kekurangan karyawan kritikal"
    assert save(admin, scenarios).status_code == 200
    after = admin.get(url).json
    assert after["requested_by_id"] is None
    assert after["revision"] > requested.json["revision"]
