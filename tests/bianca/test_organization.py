"""Organization master, permissions, BIA lookups and workbook integration."""

import io

import openpyxl

from app.services.bianca import lookups
from tests.conftest import ALAN, RINA, make_user, sign_in

API = "/api/masterdata/organization"


def test_manual_and_hr_hierarchy(client):
    make_user(RINA, directorate="Bank", sub_directorate="Operations", org_group="Existing")
    sign_in(client, ALAN, roles=("administrator",))
    parent = {"directorate": "Bank", "sub_directorate": "Operations"}
    group = {**parent, "org_group": "New unit"}
    assert client.post(API, json=group).status_code == 201
    assert client.post(API, json={**group, "org_group": " new UNIT "}).status_code == 409
    assert client.post(API, json={**group, "sub_directorate": "Unknown"}).status_code == 422
    assert client.get("/api/bianca/org-options", query_string=parent).json["groups"] == [
        "Existing", "New unit",
    ]
    assert lookups.org_exists("Bank", "Operations", "New unit")
    assert not lookups.org_exists("Other", "Operations", "New unit")
    assert group in client.get(API).json["items"]

    response = client.get("/api/bianca/imports/template", query_string=group)
    assert response.status_code == 200
    workbook = openpyxl.load_workbook(io.BytesIO(response.data))
    assert workbook["Sign Off Page"]["G8"].value == "New unit"
    assert "New unit" in [cell.value for cell in workbook["Master Group"]["A"]]


def test_build_hierarchy_without_hr_users(client):
    sign_in(client, ALAN)
    assert client.post(API, json={"directorate": "New"}).status_code == 403
    sign_in(client, ALAN, roles=("administrator",))
    menu = client.get("/api/me/menu").json["items"]
    admin = next(item for item in menu if item["code"] == "admin")
    master = next(item for item in admin["children"] if item["code"] == "admin.masterdata")
    assert master["route"] is None
    organization = next(item for item in master["children"] if item["code"] == "masterdata.structure")
    assert organization["route"] == "/masterdata/organization"

    path = {}
    for field, name in [("directorate", "New"), ("sub_directorate", "Area"), ("org_group", "Team")]:
        path[field] = name
        assert client.post(API, json=path).status_code == 201
        assert client.post(API, json=path).status_code == 409
    assert lookups.org_exists("New", "Area", "Team")

    sign_in(client, RINA)
    response = client.post("/api/bianca/assessments", json=path)
    assert response.status_code == 201, response.json
    assert response.json["status"] == "draft"
    assert {field: response.json[field] for field in path} == path
