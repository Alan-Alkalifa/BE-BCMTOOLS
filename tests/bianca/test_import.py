import io

import openpyxl
import pytest

from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation
from app.models.bianca import constants as c
from app.services.bianca import layout as L
from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}
MIME = "multipart/form-data"


@pytest.fixture
def client_a(app, client):
    db.session.add_all(
        [
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            RaLocation(name="Graha CIMB", code="HO-0001", kind="head_office"),
            RaLocation(name="Menara", code="HO-0002", kind="head_office"),
        ]
    )
    db.session.commit()
    make_user(ALAN, **GROUP)
    sign_in(client, ALAN)
    return client


def template(client) -> openpyxl.Workbook:
    response = client.get("/api/bianca/imports/template")
    return openpyxl.load_workbook(io.BytesIO(response.data))


def fill(wb: openpyxl.Workbook) -> openpyxl.Workbook:
    """Every required cell, for one function."""
    sign = wb[L.SIGN]
    values = {
        "group_description": "Handles payments",
        "main_location_id": "Graha CIMB (HO-0001)",
        "main_floor": "5",
        "alt_location_id": "Menara (HO-0002)",
        "alt_floor": "2",
        "recovery_strategy": "Move to alternate",
        "bcm_coordinator": "Budi",
        "bcm_coordinator_nik": "123",
        "bcm_coordinator_phone": "0812",
        "bcm_coordinator_email": "budi@example.co.id",
        "bcm_alternate": "Sari",
        "bcm_alternate_nik": "456",
        "bcm_alternate_phone": "0813",
        "bcm_alternate_email": "sari@example.co.id",
        "ra_considers_bc": "Yes",
        "ra_tools": "RA tool",
        "ra_controls_included": "Yes",
        "loss_formula": "Hourly revenue x hours",
        "justification_rto": "Legacy system, accepted by management",
    }
    for name, value in values.items():
        sign[f"D{L.sign_row(name)}"] = value
    for i in range(len(c.STAFF_GRADES)):
        wb[L.RA].cell(L.RA_FIRST_ROW + i, 4, i + 1)
    wb[L.RA][L.RA_OTHERS_NOTE] = "Contractors"
    wb[L.RA][f"D{L.RA_COMPLETED_ROW}"] = "Yes"

    p1, r = wb[L.P1], L.P1_FIRST_ROW
    p1.cell(r, L.P1_NAME_COL, "Payments")
    for i in range(8):
        p1.cell(r, L.P1_LOSS_COL + i, (i + 1) * 1_000_000)
        p1.cell(r, L.P1_REG_COL + i, 1)
        p1.cell(r, L.P1_CUST_COL + i, 2)
    p1.cell(r, L.P1_SUGGESTED_COL, "1 day")

    a = L.P2A_COLS
    p2a = wb[L.P2A]
    p2a.cell(8, a["expected_mtd"], "1 day")
    p2a.cell(8, a["application"], "Omni (OMNI)")
    p2a.cell(8, a["workaround"], "Yes")
    p2a.cell(8, a["backlog_hours"], 2)
    p2a.cell(8, a["system_usage"], "Minimal Dependency")
    p2a.cell(9, a["application"], "Others")
    p2a.cell(9, a["other_name"], "Legacy")
    p2a.cell(9, a["other_rto"], "30 hrs")
    p2a.cell(9, a["other_rpo"], "LST")
    p2a.cell(9, a["workaround"], "Yes")
    p2a.cell(9, a["backlog_hours"], 1)
    p2a.cell(9, a["system_usage"], "Partial Dependency")

    b = L.P2B_COLS
    p2b = wb[L.P2B]
    p2b.cell(8, b["planned_capacity"], "50%")
    for key, value in (("name", "NA"),):
        p2b.cell(8, b[f"up_{key}"], value)
        p2b.cell(8, b[f"down_{key}"], value)

    one = {
        L.P3: dict(
            total_staff=10,
            staff_required=5,
            recovery_level="50%",
            prioritization_strategy="x",
            outstanding_strategy="y",
            alt_site_strategy="Hyspace",
            seats_current=10,
            seats_required=5,
            res_pc=5,
            res_phone=5,
            res_fax=0,
            res_copier=1,
            vital_record="Contracts",
            vital_record_location="Safe",
        ),
        L.P4: dict(
            description="d", frequency="Daily", critical_timings="09:00", critical_activity="a"
        ),
    }
    for sheet, fields in one.items():
        cols = L.one_row_cols(L.P3_FIELDS if sheet == L.P3 else L.P4_FIELDS)
        for key, value in fields.items():
            wb[sheet].cell(L.ONE_ROW_FIRST, cols[key], value)
    return wb


def upload(client, wb, url="/api/bianca/imports", name="whatever.xlsx"):
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return client.post(url, data={"file": (buffer, name)}, content_type=MIME)


def test_a_complete_template_makes_a_draft_whatever_the_file_is_called(client_a):
    response = upload(client_a, fill(template(client_a)), name="my copy (3).xlsx")
    assert response.status_code == 201, response.json["problems"]
    body = response.json
    assert body["status"] == "draft" and body["input_method"] == "excel"
    assert body["problems"] == [] and body["import_result"]["can_import"] is True
    assert (body["org_group"], body["main_location"]["code"]) == ("Group A", "HO-0001")
    assert body["total_staff"] == 15 and body["loss_totals"][0] == 1_000_000
    fn = body["functions"][0]
    assert (fn["name"], fn["category"]) == ("Payments", "Important")
    omni, legacy = fn["it_dependencies"]
    assert (omni["rto"], omni["daat_hours"]) == ("6", 16.0)  # RTO from the database: 24 - 6 - 2
    assert (legacy["is_other"], legacy["daat_hours"]) == (True, -7.0)
    assert any("negative" in w for w in legacy["daat_warnings"])


def test_an_empty_cell_stops_the_upload_and_says_what(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN][f"D{L.sign_row('bcm_coordinator_email')}"] = None
    wb[L.P4].cell(L.ONE_ROW_FIRST, 3).value = None
    response = upload(client_a, wb)
    assert response.status_code == 422
    messages = [p["message"] for p in response.json["problems"]]
    assert any("BCM Coordinator email" in m for m in messages)
    assert any("Function 1 (Payments) > Function description" in m for m in messages)
    assert db.session.scalar(db.select(db.func.count(BiancaAssessment.id))) == 0


def test_preview_does_not_save(client_a):
    response = upload(client_a, fill(template(client_a)), "/api/bianca/imports/preview")
    assert response.status_code == 200 and response.json["can_import"] is True
    assert response.json["functions"] == 1
    assert db.session.scalar(db.select(db.func.count(BiancaAssessment.id))) == 0


def test_a_file_that_is_not_the_template_is_refused(client_a):
    other = openpyxl.Workbook()
    other.active["A1"] = "hello"
    response = upload(client_a, other)
    assert response.status_code == 422
    assert "isn't the BIANCA template" in response.json["problems"][0]["message"]


def test_a_template_of_another_group_is_refused(client_a, client):
    wb = fill(template(client_a))
    make_user(RINA, directorate="Dir B", sub_directorate="Sub B", org_group="Group B")
    sign_in(client, RINA)
    response = upload(client, wb)
    assert response.status_code == 422
    assert "made for Group Group A" in response.json["problems"][0]["message"]


def test_a_changed_group_cell_does_not_matter_only_the_template_does(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN][f"D{L.sign_row('org_group')}"] = "Group Z"
    assert upload(client_a, wb).json["org_group"] == "Group A"


def test_unknown_system_and_location_are_pointed_at(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN][f"D{L.sign_row('main_location_id')}"] = "Nowhere (XX-1)"
    wb[L.P2A].cell(8, L.P2A_COLS["application"], "Ghost (GHOST)")
    response = upload(client_a, wb)
    problems = response.json["problems"]
    assert {(p["sheet"], p["cell"]) for p in problems if p["cell"]} >= {
        (L.SIGN, f"D{L.sign_row('main_location_id')}"),
        (L.P2A, "E8"),
    }


def test_a_value_outside_the_list_is_refused(client_a):
    wb = fill(template(client_a))
    wb[L.P1].cell(L.P1_FIRST_ROW, L.P1_SUGGESTED_COL, "5 hours")
    response = upload(client_a, wb)
    assert response.status_code == 422
    assert any("suggested_mtd" in p["message"] for p in response.json["problems"])


def test_data_on_a_row_without_a_function_name_is_flagged(client_a):
    wb = fill(template(client_a))
    wb[L.P3].cell(L.ONE_ROW_FIRST + 1, 3, 7)
    response = upload(client_a, wb)
    assert any("no function name" in p["message"] for p in response.json["problems"])


def test_no_file_and_bad_files(client_a):
    assert client_a.post("/api/bianca/imports", data={}, content_type=MIME).status_code == 422
    junk = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(b"not excel"), "x.xlsx")},
        content_type=MIME,
    )
    assert junk.status_code == 422


def test_an_upload_replaces_the_content_of_a_draft(client_a):
    draft = client_a.post("/api/bianca/assessments", json={"functions": [{"name": "Old"}]}).json
    wb = fill(template(client_a))
    response = upload(client_a, wb, f"/api/bianca/assessments/{draft['id']}/import")
    assert response.status_code == 200, response.json
    assert [f["name"] for f in response.json["functions"]] == ["Payments"]
    assert response.json["id"] == draft["id"] and response.json["input_method"] == "excel"


def test_submit_needs_a_complete_bia(client_a):
    draft = client_a.post("/api/bianca/assessments", json={}).json
    response = client_a.post(f"/api/bianca/assessments/{draft['id']}/submit")
    assert response.status_code == 422


def test_submit_sends_a_complete_bia_to_approval(client_a):
    bia = upload(client_a, fill(template(client_a))).json
    signer = make_user(RINA, **GROUP)
    client_a.put(
        f"/api/bianca/assessments/{bia['id']}",
        json={
            "signoff_users": {role: signer.id for role in c.APPROVER_ROLES},
        },
    )
    response = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert response.status_code == 200, response.json
    assert (response.json["status"], response.json["pending_role"]) == ("in_approval", "group_head")
    row = db.session.get(BiancaAssessment, bia["id"])
    assert [(s.role, s.status) for s in row.signoffs] == [
        ("bcm_coordinator", "approved"),
        ("group_head", "pending"),
        ("head_of", "pending"),
        ("bcm_head", "pending"),
    ]
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 409
    assert client_a.put(f"/api/bianca/assessments/{bia['id']}", json={}).status_code == 409
