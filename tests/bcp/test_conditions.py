"""BCP > Manage: condition fields as template ver.23 has them (D69) and the priority-unit option
of a condition (D70, Kondisi 5: the 4 priority transactions)."""

import pytest

from app.extensions import db
from app.services.bcp import config as bcp_config
from tests.bcp.factories import application, make_active_config, make_final_bia
from tests.conftest import ALAN, sign_in

BASE = "/api/bcp/plans"
PRIORITY = {
    "label": "Unit kerja menjalankan salah satu dari 4 transaksi priority",
    "text": "Untuk workaround skenario gangguan siber yang berdampak Bankwide ini merujuk pada"
    " dokumen B.04.07.P.07 Bankwide Business Continuity Plan (BCP) For Cyber Attack.",
}


def _condition(payload, code):
    return next(c for c in payload["workaround"]["conditions"] if c["code"] == code)


def template_columns(payload):
    _condition(payload, "k2_system_network")["columns"] += [
        {
            "code": "scenario_other",
            "label": "Skenario lainnya",
            "example": "",
            "active": True,
            "required_for": "none",
        },
        {
            "code": "rto_gap",
            "label": "Penjelasan gap RTO > MTD",
            "example": "",
            "active": True,
            "required_for": "rto_over_mtd",
        },
    ]
    _condition(payload, "k5_cyber")["priority_option"] = PRIORITY


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    make_active_config(template_columns)
    user = sign_in(client, ALAN, roles=("bcm_user",))
    slow = application("TFS", "Trade Finance System", "6-12 hrs")
    bia = make_final_bia(
        user,
        functions=(("Kliring", "4 hours", (slow,)), ("Setelmen", "2 hours", ())),
    )
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, created.json


def test_rto_gap_is_required_only_for_a_function_whose_rto_exceeds_its_mtd(plan):
    _, body = plan
    k2 = _condition({"workaround": {"conditions": body["conditions"]}}, "k2_system_network")
    assert {c["code"]: c["required_for"] for c in k2["columns"]} == {
        "core_banking": "critical",
        "other_system": "critical",
        "scenario_other": "none",
        "rto_gap": "rto_over_mtd",
    }
    missing = body["missing"]["k2_system_network"]
    assert "Penjelasan gap RTO > MTD of Kliring is required." in missing
    assert not any("Penjelasan gap" in item and "Setelmen" in item for item in missing)
    assert not any("Skenario lainnya" in item for item in missing)


def test_priority_unit_is_saved_with_the_condition(plan):
    client, body = plan
    k5 = next(c for c in body["conditions"] if c["code"] == "k5_cyber")
    assert k5["priority_option"] == PRIORITY and k5["priority_unit"] is False
    rows = [
        {
            key: row[key]
            for key in (
                "id",
                "scenario_code",
                "scenario_name",
                "procedure",
                "form",
                "pic",
                "functions",
            )
        }
        for row in k5["rows"]
    ]
    saved = client.put(
        f"{BASE}/{body['id']}/conditions/k5_cyber",
        json={"revision": body["revision"], "rows": rows, "priority_unit": True},
    )
    assert saved.status_code == 200, saved.json
    k5 = next(c for c in saved.json["conditions"] if c["code"] == "k5_cyber")
    assert k5["priority_unit"] is True
    # Left out, the choice stays as it is.
    again = client.put(
        f"{BASE}/{body['id']}/conditions/k5_cyber",
        json={"revision": saved.json["revision"], "rows": rows},
    ).json
    assert next(c for c in again["conditions"] if c["code"] == "k5_cyber")["priority_unit"] is True


def test_priority_unit_needs_the_option(plan):
    client, body = plan
    response = client.put(
        f"{BASE}/{body['id']}/conditions/k1_main_site",
        json={"revision": body["revision"], "rows": [], "priority_unit": True},
    )
    assert response.status_code == 422
