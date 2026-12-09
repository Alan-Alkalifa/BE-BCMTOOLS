from datetime import date

import pytest

from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation, RaOccupantUnit
from tests.bianca.periods import made_last_year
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
    # One BIA a Group a period: another this year is refused, naming the one there is.
    again = client_a.post("/api/bianca/assessments", json={})
    assert again.status_code == 422
    assert again.json["details"]["org_group"] == (
        f"Group A already has a BIA for {date.today().year}: {body['ref_no']} (a draft)."
        " Continue that draft, or delete it to start a new one."
    )
    made_last_year(body["id"])
    assert client_a.post("/api/bianca/assessments", json={}).json["ref_no"].endswith("-0002")


GROUP_B = {"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"}


def test_the_organisation_is_picked_from_the_list(client_a):
    make_user(RINA, **GROUP_B)
    sign_in(client_a, ALAN, roles=("bcm_admin",))  # only a BCM Admin picks another Group
    response = client_a.post("/api/bianca/assessments", json=GROUP_B)
    assert response.status_code == 201
    assert response.json["org_group"] == "Group B"
    moved = client_a.put(f"/api/bianca/assessments/{response.json['id']}", json=GROUP)
    assert moved.json["org_group"] == "Group A"


def test_an_organisation_not_in_the_list_is_refused(client_a):
    for body in ({"org_group": "Other"}, {**GROUP, "sub_directorate": None}):
        response = client_a.post("/api/bianca/assessments", json=body)
        assert response.status_code == 422
        assert "org_group" in response.json["details"]


def test_org_options_cascade(client_a):
    make_user(RINA, **GROUP_B)
    make_user({"email": "x@example.co.id", "name": "X"}, **{**GROUP_B, "org_group": "Group C"})
    top = client_a.get("/api/bianca/org-options").json
    assert top == {"directorates": ["Dir A", "Dir B"], "sub_directorates": [], "groups": []}
    subs = client_a.get("/api/bianca/org-options", query_string={"directorate": "Dir B"}).json
    assert subs["sub_directorates"] == ["Sub B"] and subs["groups"] == []
    both = {"directorate": "Dir B", "sub_directorate": "Sub B"}
    groups = client_a.get("/api/bianca/org-options", query_string=both).json["groups"]
    assert groups == ["Group B", "Group C"]


def test_main_location_comes_from_the_database(client_a, masters):
    url = "/api/bianca/main-location"
    assert client_a.get(url, query_string=GROUP).json["location"] is None
    # 3. where most of the Group's people work
    make_user(ALAN, office_location="Graha CIMB ")
    db.session.commit()
    found = client_a.get(url, query_string=GROUP).json
    assert (found["location"]["id"], found["source"]) == (masters["hq"], "people")
    # 2. a building whose occupants list the Group, with its floor
    tower = RaLocation(name="Tower", code="HO-0003", kind="head_office")
    tower.occupants = [RaOccupantUnit(seq=1, unit_name="group a", floor="12")]
    db.session.add(tower)
    db.session.commit()
    found = client_a.get(url, query_string=GROUP).json
    expected = ("Tower", "12", "occupants")
    assert (found["location"]["name"], found["floor"], found["source"]) == expected
    # 1. a location registered to the Group
    own = RaLocation(name="Own", code="HO-0004", kind="head_office", org_group="Group A")
    db.session.add(own)
    db.session.commit()
    found = client_a.get(url, query_string=GROUP).json
    assert (found["location"]["name"], found["source"]) == ("Own", "location")


def test_people_fill_the_bcm_coordinator(client_a):
    make_user(
        RINA, **GROUP_B, display_name="Rina", employee_id="N-2", mobile_phone="0812", job_title="VP"
    )
    items = client_a.get("/api/bianca/people", query_string={"q": "rina"}).json["items"]
    assert items == [
        {
            "id": items[0]["id"],
            "name": "Rina",
            "nik": "N-2",
            "email": RINA["email"],
            "phone": "0812",
            "job_title": "VP",
            "org_group": "Group B",
            "label": "Rina (N-2)",
        }
    ]
    everyone = client_a.get("/api/bianca/people", query_string={"org_group": "Group B"}).json
    assert everyone["items"][0]["name"] == "Rina"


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


def test_a_picked_coordinator_fills_what_the_directory_has(client_a):
    rina = make_user(RINA, **GROUP, employee_id="N-2", mobile_phone=None, job_title="VP")
    body = {
        "bcm_coordinator_id": rina.id,
        # Typed over the picked person: the directory wins, except the phone it lacks.
        "bcm_coordinator": "Someone else",
        "bcm_coordinator_nik": "999",
        "bcm_coordinator_email": "other@example.co.id",
        "bcm_coordinator_phone": "0812-555",
    }
    made = client_a.post("/api/bianca/assessments", json=body).json
    assert (made["bcm_coordinator"], made["bcm_coordinator_nik"]) == ("Rina", "N-2")
    assert made["bcm_coordinator_email"] == RINA["email"]
    assert made["bcm_coordinator_phone"] == "0812-555"
    assert made["bcm_coordinator_user"]["id"] == rina.id
    assert made["bcm_alternate_user"] is None

    # A change in the directory reaches the BIA when it is saved again.
    make_user(RINA, mobile_phone="0811-000")
    again = client_a.put(f"/api/bianca/assessments/{made['id']}", json=body).json
    assert again["bcm_coordinator_phone"] == "0811-000"


def test_an_inactive_or_unknown_coordinator_is_refused(client_a):
    rina = make_user(RINA, **GROUP, is_active=False)
    for user_id in (rina.id, 99_999):
        response = client_a.post("/api/bianca/assessments", json={"bcm_alternate_id": user_id})
        assert response.status_code == 422
        assert "bcm_alternate_id" in response.json["details"]
        db.session.rollback()  # the refused BIA is dropped, as at the end of a real request
