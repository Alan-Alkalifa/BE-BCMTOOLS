"""BCP > Manage: the signers, what is missing, and Submit."""

import pytest

from app.extensions import db
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/bcp/plans"
PICKED = ("rtf_lead", "imt_lead", "rcu_head", "head_of")
PEOPLE = {code: {"email": f"{code}@example.co.id", "name": f"Signer {code}"} for code in PICKED}


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, created.json


def signers() -> dict[str, int]:
    return {
        code: make_user(person, roles=("viewer",), job_title=f"{code} head").id
        for code, person in PEOPLE.items()
    }


def save_summary(client, body, **extra):
    return client.put(
        f"{BASE}/{body['id']}/summary",
        json={"revision": body["revision"], "name": body["name"], **extra},
    )


def complete(client, body) -> dict:
    """Fill what a new BCP misses: the signers and Kondisi 2's fields."""
    body = save_summary(client, body, signoff_users=signers()).json
    k2 = next(c for c in body["conditions"] if c["code"] == "k2_system_network")
    kliring = next(f for f in body["functions"] if f["critical"])
    saved = client.put(
        f"{BASE}/{body['id']}/conditions/k2_system_network",
        json={
            "revision": body["revision"],
            "rows": [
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
                for row in k2["rows"]
            ],
            "fields": [
                {
                    "function_id": kliring["id"],
                    "values": {"core_banking": "Core Banking", "other_system": "Excel"},
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.json
    return saved.json


# --- Signers and completeness (Task 3) -----------------------------------------------------------


def test_summary_saves_signers(plan):
    client, body = plan
    ids = signers()
    saved = save_summary(client, body, signoff_users=ids)
    assert saved.status_code == 200, saved.json
    steps = {step["code"]: step for step in saved.json["steps"]}
    assert steps["rtf_lead"]["user"]["id"] == ids["rtf_lead"]
    assert steps["rtf_lead"]["pickable"] is True
    assert steps["bcm_head"]["pickable"] is False
    assert steps["bcm_head"]["name"] == "Bernard Budidharma" and steps["bcm_head"]["user"] is None
    body = saved.json
    fixed = save_summary(client, body, signoff_users={"bcm_head": ids["rtf_lead"]})
    assert fixed.status_code == 422 and "signoff_users.bcm_head" in fixed.json["details"]
    unknown = save_summary(client, body, signoff_users={"nobody": ids["rtf_lead"]})
    assert unknown.status_code == 422


def test_completeness_lists_what_is_missing(plan):
    client, body = plan
    missing = body["missing"]
    assert sum("Choose the signer for" in m for m in missing["summary"]) == 4
    assert "Core System (A) of Kliring is required." in missing["k2_system_network"]
    assert "Core System (A) of Laporan is required." not in missing["k2_system_network"]
    assert missing["k1_main_site"] == []
    assert body["can_submit"] is True
    k3 = client.put(
        f"{BASE}/{body['id']}/conditions/k3_staff_shortage",
        json={"revision": body["revision"], "rows": []},
    ).json
    assert k3["missing"]["k3_staff_shortage"] == ["Add at least one procedure."]


def test_completeness_counts_active_conditions_only(plan):
    client, body = plan
    version = bcp_config.active_version()
    payload = {**version.payload}
    workaround = {**payload["workaround"]}
    workaround["conditions"] = [
        {**c, "active": c["code"] != "k5_cyber"} for c in workaround["conditions"]
    ]
    version.payload = {**payload, "workaround": workaround}
    db.session.commit()
    missing = client.get(f"{BASE}/{body['id']}").json["missing"]
    assert "k5_cyber" not in missing and "k1_main_site" in missing


def test_complete_bcp_misses_nothing(plan):
    client, body = plan
    body = complete(client, body)
    assert all(not items for items in body["missing"].values()), body["missing"]


# --- Submit (Task 4) -----------------------------------------------------------------------------


def submit(client, body):
    return client.post(f"{BASE}/{body['id']}/submit", json={"revision": body["revision"]})


def test_submit_snapshots_signers(plan):
    client, body = plan
    body = complete(client, body)
    submitted = submit(client, body)
    assert submitted.status_code == 200, submitted.json
    result = submitted.json
    assert result["status"] == "in_approval" and result["submitted_at"]
    assert result["revision"] == body["revision"] + 1
    codes = [row["code"] for row in result["signoffs"]]
    assert codes == [
        "rtf_lead",
        "imt_lead",
        "bcm_head",
        "dw_bcm_head",
        "rcu_head",
        "compliance",
        "orm",
        "legal",
        "aml",
        "head_of",
    ]
    rows = {row["code"]: row for row in result["signoffs"]}
    assert rows["rtf_lead"]["name"] == "Signer rtf_lead"
    assert rows["rtf_lead"]["position"] == "rtf_lead head"
    assert rows["rtf_lead"]["pending_since"] is not None
    assert rows["bcm_head"]["name"] == "Bernard Budidharma" and rows["bcm_head"]["user_id"] is None
    assert all(row["status"] == "pending" for row in result["signoffs"])
    assert result["pending_step"] == "rtf_lead"
    assert result["events"][0]["action"] == "submitted"
    assert result["can_submit"] is False and result["permissions"]["can_edit"] is False
    again = save_summary(client, result)
    assert again.status_code == 403


def test_submit_needs_a_complete_bcp(plan):
    client, body = plan
    response = submit(client, body)
    assert response.status_code == 422
    assert "Choose the signer for" in response.json["details"]["bcp"]


def test_submit_rejects_an_inactive_signer(plan):
    client, body = plan
    body = complete(client, body)
    from app.models import User

    user = db.session.get(User, body["steps"][0]["user"]["id"])
    user.is_active = False
    db.session.commit()
    response = submit(client, body)
    assert response.status_code == 422
    assert "no longer an active user" in response.json["details"]["bcp"]


def test_alternate_can_submit_and_view_all_cannot(client):
    bcp_config.seed()
    db.session.commit()
    alan = sign_in(client, ALAN, roles=("bcm_user",))
    rina = make_user(RINA, roles=("bcm_user",))
    bia = make_final_bia(alan, alternate=rina)
    body = client.post(BASE, json={"bia_id": bia.id}).json
    body = complete(client, body)
    admin = {"email": "admin@example.co.id", "name": "Admin"}
    sign_in(client, admin, roles=("bcm_admin",))
    assert submit(client, body).status_code == 403
    sign_in(client, RINA, roles=("bcm_user",))
    assert submit(client, body).status_code == 200


def test_submit_with_stale_revision_conflicts(plan):
    client, body = plan
    complete(client, body)
    stale = submit(client, body)
    assert stale.status_code == 409


def test_submit_rejects_a_deleted_signer(plan):
    client, body = plan
    body = complete(client, body)
    db.session.execute(
        db.text("DELETE FROM users WHERE id = :id"), {"id": body["steps"][1]["user"]["id"]}
    )
    db.session.commit()
    response = submit(client, body)
    assert response.status_code == 422
    assert "The signer is no longer an active user." in response.json["details"]["bcp"]
