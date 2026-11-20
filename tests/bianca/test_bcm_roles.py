import pytest

from app.services.admin import rbac
from tests.bianca import test_config as configs
from tests.bianca import test_import as workbook
from tests.conftest import ALAN, RINA, make_user, sign_in

client_a = workbook.client_a
MASTER = "/api/masterdata/bcm-roles"
CANDIDATES = "/api/bianca/bcm-roles/bcm_head/candidates"


def test_appointments_use_directory_and_do_not_grant_permissions(client):
    person = make_user(RINA, roles=(), employee_id="12345")
    sign_in(client, ALAN, roles=("administrator",))
    assert client.get(MASTER + "/people?q=12345").json["items"][0]["id"] == person.id
    assignment = {"role": "bcm_head", "user_id": person.id, "description": "Primary"}
    made = client.post(MASTER, json=assignment)
    assert made.status_code == 201 and made.json["user"]["employee_id"] == "12345"
    assert client.post(MASTER, json=assignment).status_code == 409
    assert client.post(MASTER, json={**assignment, "role": "bcm_admin"}).status_code == 201
    assert rbac.permission_codes(person) == []
    assert not client.get(CANDIDATES).json["items"]
    make_user(RINA, employee_id="56789")
    assert client.get(CANDIDATES).json["items"][0]["employee_id"] == "56789"
    assert len(client.get(MASTER + "?role=bcm_admin").json["items"]) == 1
    make_user(RINA, is_active=False)
    assert not client.get(CANDIDATES).json["items"]
    sign_in(client, ALAN)
    assert client.get(MASTER).status_code == 403
    assert client.put(f"{MASTER}/{made.json['id']}", json=assignment).status_code == 403


@pytest.mark.parametrize("mode", ["chosen", "default", "fixed"])
def test_template_role_is_optional_and_rechecked_until_submit(client_a, mode):
    client = client_a
    admin = sign_in(client, ALAN, roles=("administrator",))
    person = make_user(RINA)
    assignment = {"role": "bcm_coordinator", "user_id": person.id}
    created = client.post(MASTER, json=assignment)
    assert created.status_code == 201
    url = f"{MASTER}/{created.json['id']}"
    version = configs.draft(client)
    payload = version["payload"]
    step = {
        "code": "reviewer",
        "title": "Unit reviewer",
        "signer_mode": mode,
        "required": True,
        "bcm_role": "bcm_coordinator",
        "user_id": person.id if mode != "chosen" else None,
    }
    payload["signoff_steps"] = [payload["signoff_steps"][0], step]
    if mode != "chosen":
        step["user_id"] = admin.id
        assert configs.save(client, version, payload).status_code == 422
        step["user_id"] = person.id
    saved = configs.save(client, version, payload)
    assert saved.status_code == 200, saved.json
    configs.publish(client, saved.json)
    sign_in(client, ALAN, roles=("administrator",))
    bia = workbook.upload(client, workbook.fill(workbook.template(client))).json
    endpoint = f"/api/bianca/assessments/{bia['id']}"
    workbook.attach_org_structure(client, bia["id"])
    if mode == "chosen":
        assert (
            client.put(endpoint, json={"signoff_users": {"reviewer": admin.id}}).status_code == 422
        )
        assert (
            client.put(endpoint, json={"signoff_users": {"reviewer": person.id}}).status_code == 200
        )
    assert client.put(url, json={**assignment, "is_active": False}).status_code == 200
    assert client.post(endpoint + "/submit").status_code == 422
    assert client.put(url, json=assignment).status_code == 200
    result = client.post(endpoint + "/submit")
    assert result.status_code == 200, result.json
    assert result.json["pending_role"] == "reviewer"
    assert result.json["signoffs"][1]["user_id"] == person.id
    assert client.put(url, json={**assignment, "is_active": False}).status_code == 200
    sign_in(client, RINA)
    assert client.post(endpoint + "/approve", json={"note": "OK"}).json["status"] == "final"
