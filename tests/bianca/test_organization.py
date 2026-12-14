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
        "Existing",
        "New unit",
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
    # Administration > Organization structure, no longer under Master data (2026-12-02).
    organization = next(i for i in admin["children"] if i["code"] == "admin.organization")
    assert organization["route"] == "/admin/organization"
    master = next(item for item in admin["children"] if item["code"] == "admin.masterdata")
    assert master["route"] is None
    assert "masterdata.structure" not in [item["code"] for item in master["children"]]
    # Who read the structure under Master data still sees it.
    sign_in(client, RINA, roles=("bcm_admin",))
    admin = next(i for i in client.get("/api/me/menu").json["items"] if i["code"] == "admin")
    assert "admin.organization" in [item["code"] for item in admin["children"]]
    sign_in(client, ALAN, roles=("administrator",))

    path = {}
    for field, name in [("directorate", "New"), ("sub_directorate", "Area"), ("org_group", "Team")]:
        path[field] = name
        assert client.post(API, json=path).status_code == 201
        assert client.post(API, json=path).status_code == 409
    assert lookups.org_exists("New", "Area", "Team")

    sign_in(client, RINA)
    assert client.post("/api/bianca/assessments", json=path).status_code == 422
    sign_in(client, ALAN, roles=("administrator",))
    response = client.post("/api/bianca/assessments", json=path)
    assert response.status_code == 201, response.json
    assert response.json["status"] == "draft"
    assert {field: response.json[field] for field in path} == path


def test_edit_manual_hierarchy_preserves_bia_snapshot_and_hides_inactive_children(client):
    sign_in(client, ALAN, roles=("administrator",))
    original = {"directorate": "New", "sub_directorate": "Area", "org_group": "Team"}
    for unit in ({"directorate": "New"}, {**original, "org_group": ""}, original):
        assert client.post(API, json=unit).status_code == 201
    bia = client.post("/api/bianca/assessments", json=original)
    assert bia.status_code == 201, bia.json
    path = {"directorate": "New"}
    edited = client.put(API, json={"path": path, "unit": {"directorate": "Renamed", "code": "RN"}})
    assert edited.status_code == 200, edited.json
    assert lookups.org_exists("Renamed", "Area", "Team")
    assert not lookups.org_exists("New", "Area", "Team")
    # The BIA keeps the path it was made with; the rename marks the running draft Need Update.
    kept = client.get(f"/api/bianca/assessments/{bia.json['id']}").json
    assert kept["directorate"] == "New"
    assert kept["status"] == "draft" and kept["needs_update"] is True
    assert client.post("/api/bianca/assessments", json=original).status_code == 422
    renamed = {"directorate": "Renamed"}
    inactive = client.put(API, json={"path": renamed, "unit": {**renamed, "is_active": False}})
    assert inactive.status_code == 200, inactive.json
    assert inactive.json["id"] == edited.json["id"]
    # Closing the unit cancels the running BIA, making it read-only.
    cancelled = client.get(f"/api/bianca/assessments/{bia.json['id']}").json
    assert cancelled["status"] == "cancelled"
    updated = client.put(f"/api/bianca/assessments/{bia.json['id']}", json=original)
    assert updated.status_code == 409, updated.json
    assert not lookups.org_exists("Renamed", "Area", "Team")
    rows = client.get(API, query_string={"details": 1}).json["items"]
    assert next(row for row in rows if row["org_group"] == "Team")["available"] is False


def test_hr_mapping_and_excel_export(client):
    owner = make_user(RINA, directorate="Bank", sub_directorate="Operations", org_group="HR Group")
    sign_in(client, ALAN, roles=("administrator",))
    path = {"directorate": "Bank", "sub_directorate": "Operations", "org_group": "HR Group"}
    body = {**path, "code": "HRG", "owner_id": owner.id, "description": "=1+1"}
    result = client.put(API, json={"path": path, "unit": body})
    assert result.status_code == 200, result.json
    assert result.json["source"] == "hr" and result.json["owner"]["id"] == owner.id
    blocked = client.put(API, json={"path": path, "unit": {**body, "is_active": False}})
    assert blocked.status_code == 422
    assert lookups.org_exists("Bank", "Operations", "HR Group")
    export = client.get(f"{API}/export.xlsx")
    assert export.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(export.data))["Group"]
    assert sheet["C2"].value == "HRG"
    assert sheet["H2"].value == "=1+1" and sheet["H2"].data_type == "s"
    # The structure is its own data (2026-12-02): a unit stays when its last person leaves.
    make_user(RINA, is_active=False)
    assert lookups.org_exists("Bank", "Operations", "HR Group")
    sign_in(client, ALAN, roles=("bcm_user",))
    assert client.get(f"{API}/export.xlsx").status_code == 403


def test_the_bia_looks_up_the_group_in_master_data(client):
    """The Group's description in Master data is the BIA's (typed only when the master has none);
    Part 2b's upstream / downstream names offer the master's Groups."""
    from app.extensions import db
    from app.models import OrganizationUnit

    make_user(RINA, directorate="Bank", sub_directorate="Operations", org_group="Existing")
    sign_in(client, ALAN, roles=("administrator",))
    group = {"directorate": "Bank", "sub_directorate": "Operations", "org_group": "Payments"}
    assert client.post(API, json=group).status_code == 201
    unit = db.session.scalar(db.select(OrganizationUnit).filter_by(**group))
    unit.description = "  Runs the bank's payments.  "
    db.session.commit()

    assert client.get("/api/bianca/org-unit", query_string=group).json == {
        "description": "Runs the bank's payments."
    }
    other = {**group, "org_group": "Unknown"}
    assert client.get("/api/bianca/org-unit", query_string=other).json == {"description": None}
    assert "Payments" in client.get("/api/bianca/lookups").json["org_groups"]

    bia = client.post(
        "/api/bianca/assessments", json={**group, "group_description": "Typed by hand"}
    ).json
    assert bia["group_description"] == "Runs the bank's payments."

    unit.description = None
    db.session.commit()
    bia = client.put(
        f"/api/bianca/assessments/{bia['id']}", json={"group_description": "Typed by hand"}
    ).json
    assert bia["group_description"] == "Typed by hand"
