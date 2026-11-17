import pytest

from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation
from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}


@pytest.fixture
def masters(app):
    omni = Application(
        application_code="OMNI", application_name="Omni", rto_hours="6-12 hrs", rpo="LDB"
    )
    off = Application(application_code="OFF", application_name="Dormant", is_active=False)
    hq = RaLocation(name="Graha CIMB", code="HO-0001", kind="head_office")
    gone = RaLocation(name="Old", code="HO-0002", kind="head_office", is_active=False)
    db.session.add_all([omni, off, hq, gone])
    db.session.commit()
    return {"app": omni.id, "off": off.id, "hq": hq.id, "gone": gone.id}


@pytest.fixture
def client_a(client, masters):
    make_user(ALAN, **GROUP)
    sign_in(client, ALAN)
    return client


def function(**over):
    base = {
        "name": "Payments",
        "loss": [1, 2, 3, 4, 5, 6, 7, 8],
        "regulatory_scores": [1] * 8,
        "customer_scores": [2] * 8,
        "suggested_mtd": "1 day",
        "expected_mtd": "1 day",
    }
    return {**base, **over}


def test_create_takes_the_users_group_and_numbers_the_bia(client_a):
    response = client_a.post("/api/bianca/assessments", json={})
    assert response.status_code == 201
    body = response.json
    assert body["status"] == "draft" and body["ref_no"].endswith("-0001")
    assert (body["directorate"], body["org_group"]) == ("Dir A", "Group A")
    assert client_a.post("/api/bianca/assessments", json={}).json["ref_no"].endswith("-0002")


def test_the_organisation_cannot_be_sent(client_a):
    response = client_a.post("/api/bianca/assessments", json={"org_group": "Other"})
    assert response.status_code == 422


def test_a_user_without_a_group_cannot_create(client, masters):
    sign_in(client, RINA)
    assert client.post("/api/bianca/assessments", json={}).status_code == 422


def test_functions_are_calculated_and_saved(client_a, masters):
    body = {
        "staff_senior": 1,
        "staff_middle": 2,
        "staff_manager": 3,
        "staff_non_staff": 4,
        "staff_others": 5,
        "main_location_id": masters["hq"],
        "functions": [
            function(
                it_dependencies=[
                    {"application_id": masters["app"], "backlog_hours": 2, "workaround": "Yes"}
                ]
            ),
            function(name="Settlement", expected_mtd="4 hours"),
        ],
    }
    result = client_a.post("/api/bianca/assessments", json=body).json
    assert result["total_staff"] == 15
    assert result["main_location"]["code"] == "HO-0001"
    first, second = result["functions"]
    assert first["category"] == "Important" and second["category"] == "Business Critical"
    row = first["it_dependencies"][0]
    # From the application master: RTO 6-12 hrs reads as 12, so 24 - 12 - 2 = 10, with a warning.
    assert (row["rto"], row["rpo_code"], row["daat_hours"]) == ("6-12 hrs", "LDB", 10.0)
    assert any("range" in w for w in row["daat_warnings"])
    assert result["loss_totals"] == [2, 4, 6, 8, 10, 12, 14, 16]


def test_update_replaces_functions_and_keeps_unsent_fields(client_a):
    created = client_a.post(
        "/api/bianca/assessments", json={"group_description": "Keep", "functions": [function()]}
    ).json
    url = f"/api/bianca/assessments/{created['id']}"
    updated = client_a.put(url, json={"functions": [function(name="B"), function(name="C")]}).json
    assert [f["name"] for f in updated["functions"]] == ["B", "C"]
    assert [f["seq"] for f in updated["functions"]] == [1, 2]
    assert updated["group_description"] == "Keep"
    assert client_a.put(url, json={"functions": []}).json["functions"] == []


def test_a_bad_location_is_refused(client_a):
    response = client_a.post("/api/bianca/assessments", json={"main_location_id": 9999})
    assert response.status_code == 422


def test_it_system_must_be_in_the_master(client_a):
    body = {"functions": [function(it_dependencies=[{"application_id": 9999}])]}
    assert client_a.post("/api/bianca/assessments", json=body).status_code == 422


def test_only_a_draft_is_changed_or_deleted(client_a):
    created = client_a.post("/api/bianca/assessments", json={}).json
    url = f"/api/bianca/assessments/{created['id']}"
    bia = db.session.get(BiancaAssessment, created["id"])
    bia.status = "in_approval"
    db.session.commit()
    assert client_a.put(url, json={}).status_code == 409
    assert client_a.delete(url).status_code == 409
    bia.status = "draft"
    db.session.commit()
    assert client_a.delete(url).status_code == 204
    assert client_a.get(url).status_code == 404


def test_the_group_sees_the_bia_but_only_the_owner_edits(client_a, client):
    created = client_a.post("/api/bianca/assessments", json={}).json
    url = f"/api/bianca/assessments/{created['id']}"
    make_user(RINA, **GROUP)
    sign_in(client, RINA)
    assert client.get(url).status_code == 200
    assert client.put(url, json={}).status_code == 403
    assert client.get("/api/bianca/assessments").json["total"] == 1


def test_another_group_cannot_see_it(client_a, client):
    created = client_a.post("/api/bianca/assessments", json={}).json
    make_user(RINA, directorate="Dir B", sub_directorate="Sub B", org_group="Group B")
    sign_in(client, RINA)
    assert client.get(f"/api/bianca/assessments/{created['id']}").status_code == 404
    assert client.get("/api/bianca/assessments").json["total"] == 0


def test_list_filters_by_status(client_a):
    client_a.post("/api/bianca/assessments", json={})
    assert client_a.get("/api/bianca/assessments?status=draft").json["total"] == 1
    assert client_a.get("/api/bianca/assessments?status=final").json["total"] == 0


def test_masters_come_from_the_database(client_a):
    apps = client_a.get("/api/bianca/applications").json["items"]
    assert [a["code"] for a in apps] == ["OMNI"]  # the inactive one is hidden
    assert apps[0]["label"] == "Omni (OMNI)"
    assert client_a.get("/api/bianca/applications?q=zzz").json["items"] == []
    places = client_a.get("/api/bianca/locations").json["items"]
    assert [p["code"] for p in places] == ["HO-0001"]


def test_lookups_list_the_workbook_choices(client_a):
    body = client_a.get("/api/bianca/lookups").json
    assert body["max_functions"] == 30 and "Hyspace" in body["alt_site_strategies"]
    assert body["organisation"]["org_group"] == "Group A"
    assert {"value": "4 hours", "category": "Business Critical"} in body["expected_mtd"]


def test_calculate_previews_without_saving(client_a, masters):
    body = {
        "staff_senior": 2,
        "staff_others": 1,
        "functions": [
            function(
                expected_mtd="1 day",
                loss=[5_000_000_000] + [0] * 7,
                it_dependencies=[{"application_name": "Legacy", "is_other": True, "rto": "30 hrs"}],
            )
        ],
    }
    result = client_a.post("/api/bianca/calculate", json=body).json
    assert result["total_staff"] == 3
    assert result["loss_alerts"][0] is True and result["loss_alerts"][1] is False
    row = result["functions"][0]["it_dependencies"][0]
    assert row["daat_hours"] == -6 and row["rto_reaches_mtd"] is True
    assert any("negative" in w for w in row["warnings"])
    assert db.session.scalar(db.select(db.func.count(BiancaAssessment.id))) == 0


def test_requires_permission(client):
    assert client.get("/api/bianca/assessments").status_code in {401, 403}
