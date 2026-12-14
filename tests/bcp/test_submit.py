"""BCP > Manage: the signers, what is missing, and Submit."""

import pytest

from app.extensions import db
from app.services.bcp import config as bcp_config
from app.services.bcp import submit as submit_service
from tests.bcp.factories import complete_template, make_active_config, make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/bcp/plans"
# Ketua RTF/IMT come from the Crisis teams tab (D79); the other two are picked on Sign-off.
PICKED = ("rcu_head", "head_of")
LEADS = ("rtf_lead", "imt_lead")
PEOPLE = {
    code: {"email": f"{code}@example.co.id", "name": f"Signer {code}"} for code in PICKED + LEADS
}


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, created.json


def people() -> dict[str, int]:
    return {
        code: make_user(person, roles=("viewer",), job_title=f"{code} head").id
        for code, person in PEOPLE.items()
    }


def signers() -> dict[str, int]:
    """The picks of the chosen steps (RCU Head, Head of terkait)."""
    ids = people()
    return {code: ids[code] for code in PICKED}


def save_summary(client, body, **extra):
    return client.put(
        f"{BASE}/{body['id']}/summary",
        json={"revision": body["revision"], "name": body["name"], **extra},
    )


def complete(client, body) -> dict:
    """Fill what a new BCP misses: the signers, Kondisi 2's fields and the template tabs."""
    ids = people()
    body = save_summary(client, body, signoff_users={code: ids[code] for code in PICKED}).json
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
    return complete_template(client, saved.json, rtf_lead=ids["rtf_lead"], imt_lead=ids["imt_lead"])


# --- Signers and completeness (Task 3) -----------------------------------------------------------


def test_summary_saves_signers(plan):
    client, body = plan
    ids = signers()
    saved = save_summary(client, body, signoff_users=ids)
    assert saved.status_code == 200, saved.json
    steps = {step["code"]: step for step in saved.json["steps"]}
    assert steps["head_of"]["user"]["id"] == ids["head_of"]
    assert steps["head_of"]["pickable"] is True
    assert steps["rtf_lead"]["pickable"] is False and steps["rtf_lead"]["from_teams"] is True
    assert steps["bcm_head"]["pickable"] is False
    assert steps["bcm_head"]["name"] == "Bernard Budidharma" and steps["bcm_head"]["user"] is None
    body = saved.json
    fixed = save_summary(client, body, signoff_users={"bcm_head": ids["head_of"]})
    assert fixed.status_code == 422 and "signoff_users.bcm_head" in fixed.json["details"]
    unknown = save_summary(client, body, signoff_users={"nobody": ids["head_of"]})
    assert unknown.status_code == 422


def test_completeness_lists_what_is_missing(plan):
    client, body = plan
    missing = body["missing"]
    assert sum("Choose the signer for" in m for m in missing["summary"]) == 2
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


def test_submit_names_every_tab_that_still_misses_something(plan):
    client, body = plan
    response = submit(client, body)
    assert response.status_code == 422
    message = response.json["details"]["bcp"]
    missing = {tab: items for tab, items in body["missing"].items() if items}
    total = sum(len(items) for items in missing.values())
    assert message.startswith(f"The BCP isn't complete: {total} items to fill in. Summary BIA (")
    # Every item of the first tab is spelled out, not only the first three (T4).
    for item in missing["summary"]:
        assert item in message
    assert f"Crisis teams ({len(missing['teams'])})" in message
    assert "more" not in message


def test_the_incomplete_message_follows_the_tab_order_and_names_conditions_short():
    payload = {
        "workaround": {
            "conditions": [{"code": "k2_system_network", "title": "Kondisi 2: Gangguan Sistem"}]
        }
    }
    missing = {
        "summary": [],
        "k2_system_network": ["Core System of Kliring is required."],
        "teams": ["Enter the director of the unit (Appendix 5).", "Only one lead per team (RTF)."],
        "locations": ["Enter the building and address of the main location."],
    }
    assert submit_service.incomplete_message(missing, payload) == (
        "The BCP isn't complete: 4 items to fill in. Locations (1): Enter the building and "
        "address of the main location. Also: Kondisi 2 (1), Crisis teams (2). Each tab lists "
        "what it still needs."
    )
    one = {"document": ["Add at least one document history row."]}
    assert submit_service.incomplete_message(one, payload) == (
        "The BCP isn't complete: 1 item to fill in. Document (1): Add at least one document "
        "history row."
    )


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
    sign_in(client, admin, roles=("bcm_management",))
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
        db.text("DELETE FROM users WHERE id = :id"),
        {"id": next(s for s in body["steps"] if s["code"] == "head_of")["user"]["id"]},
    )
    db.session.commit()
    response = submit(client, body)
    assert response.status_code == 422
    assert "The signer is no longer an active user." in response.json["details"]["bcp"]


# --- Signer rules (D71-D73) ----------------------------------------------------------------


def test_steps_show_the_minimum_level_of_ketua_rtf_and_imt(plan):
    _, body = plan
    steps = {step["code"]: step for step in body["steps"]}
    assert steps["rtf_lead"]["min_level"] == "D3"
    assert steps["imt_lead"]["min_level"] == "D2"
    assert steps["head_of"]["min_level"] is None


def test_coordinator_cannot_sign_a_review_or_approval_step(plan):
    client, body = plan
    me = body["coordinator"]["id"]
    refused = save_summary(client, body, signoff_users={"head_of": me})
    assert refused.status_code == 422
    assert "signoff_users.head_of" in refused.json["details"]
    # The coordinator may still prepare it: by default they are Ketua RTF (Crisis teams).
    steps = {s["code"]: s for s in body["steps"]}
    assert steps["rtf_lead"]["user"]["id"] == me


def test_a_signer_without_bcp_access_is_refused_because_they_could_not_approve(plan):
    client, body = plan
    outsider = make_user({"email": "no.bcp@example.co.id", "name": "No Access"}, roles=())
    refused = save_summary(client, body, signoff_users={"head_of": outsider.id})
    assert refused.status_code == 422
    assert "no access to BCP" in refused.json["details"]["signoff_users.head_of"]


def test_a_crisis_team_lead_without_bcp_access_is_listed_as_missing(plan):
    client, body = plan
    outsider = make_user({"email": "no.bcp@example.co.id", "name": "No Access"}, roles=())
    sign_in(client, ALAN, roles=("bcm_user",))
    body = complete_template(client, body, rtf_lead=outsider.id)
    missing = [item for items in body["missing"].values() for item in items]
    assert any("RTF, Ketua" in item and "no access to BCP" in item for item in missing), missing


def test_each_picked_crisis_team_person_carries_their_organization_level(plan):
    client, body = plan
    lead = make_user({"email": "lead.d3@example.co.id", "name": "Lead D3"}, org_level="D-3")
    sign_in(client, ALAN, roles=("bcm_user",))
    body = complete_template(client, body, rtf_lead=lead.id)
    rtf_lead = next(p for p in body["people"] if p["team"] == "rtf" and p["crisis_role"] == "lead")
    assert rtf_lead["org_level"] == "D-3"
    # A typed person has no user, so no level.
    assert all(p["org_level"] is None for p in body["people"] if not p["user_id"])


def test_a_bcm_admin_who_changed_the_bcp_cannot_also_sign_a_review_or_approval_step(plan):
    client, body = plan
    admin = sign_in(client, RINA, roles=("bcm_admin",))
    refused = save_summary(client, body, signoff_users={"head_of": admin.id})
    assert refused.status_code == 422
    assert "made or changed this BCP" in refused.json["details"]["signoff_users.head_of"]


def test_a_bcm_admin_who_did_not_change_the_bcp_may_sign(plan):
    client, body = plan
    other = make_user(RINA, roles=("bcm_admin",))
    assert save_summary(client, body, signoff_users={"head_of": other.id}).status_code == 200


def test_the_administrator_may_sign_a_bcp_they_changed_during_development(plan):
    client, body = plan
    admin = sign_in(client, RINA, roles=("administrator",))
    saved = save_summary(client, body, signoff_users={"head_of": admin.id})
    assert saved.status_code == 200, saved.json


def test_chosen_step_with_a_bcm_role_needs_the_assignment(client):
    from app.models.bianca.bcm_role import BcmRoleAssignment

    bcp_config.seed()
    db.session.commit()

    def head_of_is_bcm_head(payload):
        next(s for s in payload["approval_steps"] if s["code"] == "head_of")["bcm_role"] = (
            "bcm_head"
        )

    make_active_config(head_of_is_bcm_head)
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user)
    body = client.post(BASE, json={"bia_id": bia.id}).json
    other = make_user(RINA, roles=("viewer",))
    refused = save_summary(client, body, signoff_users={"head_of": other.id})
    assert (
        refused.status_code == 422
        and "BCM HEAD" in refused.json["details"]["signoff_users.head_of"]
    )
    db.session.add(BcmRoleAssignment(role="bcm_head", user_id=other.id, is_active=True))
    db.session.commit()
    assert save_summary(client, body, signoff_users={"head_of": other.id}).status_code == 200


def test_fixed_signers_are_snapshot_with_their_user(client):
    bcp_config.seed()
    db.session.commit()
    head = make_user({"email": "bcm.head@example.co.id", "name": "Bernard"}, roles=("viewer",))

    def sign(payload):
        for step in payload["approval_steps"]:
            if step["signer_mode"] == "fixed":
                step["user_id"] = head.id

    make_active_config(sign)
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    body = complete(client, client.post(BASE, json={"bia_id": bia.id}).json)
    steps = {step["code"]: step for step in body["steps"]}
    assert steps["bcm_head"]["user"]["id"] == head.id
    assert steps["bcm_head"]["name"] == "Bernard Budidharma"
    submitted = client.post(f"{BASE}/{body['id']}/submit", json={"revision": body["revision"]})
    assert submitted.status_code == 200, submitted.json
    row = next(s for s in submitted.json["signoffs"] if s["code"] == "bcm_head")
    assert row["user_id"] == head.id and row["name"] == "Bernard Budidharma"


def test_bcm_role_candidates_list_active_assignments(plan):
    from app.models.bianca.bcm_role import BcmRoleAssignment

    client, _ = plan
    head = make_user({"email": "head@example.co.id", "name": "Hana Head"}, roles=("viewer",))
    other = make_user({"email": "other@example.co.id", "name": "Oscar"}, roles=("viewer",))
    db.session.add(BcmRoleAssignment(role="bcm_head", user_id=head.id, is_active=True))
    db.session.add(BcmRoleAssignment(role="bcm_head", user_id=other.id, is_active=False))
    db.session.commit()
    found = client.get("/api/bcp/bcm-roles/bcm_head/candidates").json["items"]
    assert [person["id"] for person in found] == [head.id]
    assert client.get("/api/bcp/bcm-roles/nobody/candidates").status_code == 404


def test_a_fixed_signer_who_is_the_coordinator_says_who_can_fix_it(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))

    def coordinator_signs(payload):
        next(s for s in payload["approval_steps"] if s["code"] == "bcm_head")["user_id"] = user.id

    make_active_config(coordinator_signs)
    bia = make_final_bia(user)
    body = client.post(BASE, json={"bia_id": bia.id}).json
    found = [m for m in body["missing"]["summary"] if "Business Continuity Management Head" in m]
    assert found and "ask BCM" in found[0] and "coordinator or alternate in the BIA" in found[0]


def test_summary_save_checks_only_the_picks_that_changed(plan):
    from app.models import BcpPlan

    client, body = plan
    me = body["coordinator"]["id"]
    row = db.session.get(BcpPlan, body["id"])
    row.signoff_users = {"head_of": me}  # stale: picked before D73
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    renamed = save_summary(client, body, signoff_users={"head_of": me})
    assert renamed.status_code == 200, renamed.json
    refused = save_summary(client, renamed.json, signoff_users={"head_of": me, "rcu_head": me})
    assert refused.status_code == 422
    assert refused.json["details"]["signoff_users.rcu_head"].startswith(
        "Kaji ulang: Risk Control Unit Head:"
    )
