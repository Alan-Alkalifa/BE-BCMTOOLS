"""BCP > Manage over HTTP: the sync preview and the sync (D64-D66)."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import BcpPlan
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, sign_in

BASE = "/api/bcp/plans"


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, user, created.json


def newer(user, ref_no="BIA-2026-0002", day=25):
    return make_final_bia(
        user,
        ref_no=ref_no,
        finalised_at=datetime(2026, 11, day),
        # Laporan (seq 2) is gone: with nothing at seq 2 it can't be taken for a rename.
        functions=(("Kliring", "2 hours", ()),),
    )


def sync(client, plan_id, revision, bia_id):
    return client.post(f"{BASE}/{plan_id}/sync", json={"revision": revision, "bia_id": bia_id})


def test_preview_open_to_viewer_sync_to_coordinator_only(plan):
    client, user, body = plan
    bia = newer(user)
    sign_in(client, RINA, roles=("bcm_management",))
    assert client.get(f"{BASE}/{body['id']}/sync-preview").status_code == 200
    assert sync(client, body["id"], body["revision"], bia.id).status_code == 403


def test_sync_from_newer_bia(plan):
    client, user, body = plan
    bia = newer(user)
    preview = client.get(f"{BASE}/{body['id']}/sync-preview").json
    assert preview["to_bia"]["id"] == bia.id
    response = sync(client, body["id"], body["revision"], bia.id)
    assert response.status_code == 200, response.json
    synced = response.json
    assert synced["bia"]["ref_no"] == "BIA-2026-0002" and synced["sync"] is None
    assert synced["revision"] == body["revision"] + 1
    assert synced["events"][0]["action"] == "synced"


def test_sync_conflicts(plan):
    client, user, body = plan
    bia = newer(user)
    assert sync(client, body["id"], 99, bia.id).status_code == 409
    newer(user, ref_no="BIA-2026-0003", day=27)
    old_target = sync(client, body["id"], body["revision"], bia.id)
    assert old_target.status_code == 409
    assert old_target.json["message"] == "A newer BIA was finalised. Review the changes again."
    target = client.get(f"{BASE}/{body['id']}/sync-preview").json["to_bia"]["id"]
    done = sync(client, body["id"], body["revision"], target)
    assert done.status_code == 200
    again = sync(client, body["id"], done.json["revision"], target)
    assert again.status_code == 409
    assert again.json["message"] == "This BCP is already up to date."
    assert client.get(f"{BASE}/{body['id']}/sync-preview").status_code == 409


def test_in_approval_only_warns(plan):
    client, user, body = plan
    bia = newer(user)
    row = db.session.get(BcpPlan, body["id"])
    row.status = "in_approval"
    db.session.commit()
    viewed = client.get(f"{BASE}/{body['id']}").json
    assert viewed["sync"]["reasons"] == ["newer_bia"]
    response = sync(client, body["id"], viewed["revision"], bia.id)
    assert response.status_code == 403
    assert response.json["message"] == "This BCP is in approval and can't be changed."


def _synced(client, user, body):
    bia = newer(user)
    response = sync(client, body["id"], body["revision"], bia.id)
    assert response.status_code == 200, response.json
    return response.json


def remove(client, plan_id, function_id, revision):
    return client.delete(f"{BASE}/{plan_id}/functions/{function_id}", json={"revision": revision})


def test_remove_function_not_in_bia(plan):
    client, user, body = plan
    synced = _synced(client, user, body)
    laporan = next(fn for fn in synced["functions"] if fn["name"] == "Laporan")
    assert laporan["in_bia"] is False
    response = remove(client, body["id"], laporan["id"], synced["revision"])
    assert response.status_code == 200, response.json
    assert "Laporan" not in [fn["name"] for fn in response.json["functions"]]
    assert response.json["events"][0]["action"] == "function_removed"


def test_cannot_remove_function_in_bia(plan):
    client, user, body = plan
    kliring = next(fn for fn in body["functions"] if fn["name"] == "Kliring")
    response = remove(client, body["id"], kliring["id"], body["revision"])
    assert response.status_code == 409
    assert (
        response.json["message"] == "Only a function that is no longer in the BIA can be removed."
    )


def test_remove_needs_current_revision(plan):
    client, user, body = plan
    synced = _synced(client, user, body)
    laporan = next(fn for fn in synced["functions"] if fn["name"] == "Laporan")
    assert remove(client, body["id"], laporan["id"], body["revision"]).status_code == 409
    assert remove(client, body["id"], 999999, synced["revision"]).status_code == 404
