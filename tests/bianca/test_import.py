import io

import openpyxl
import pytest

from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation
from app.models.bianca import constants as c
from app.services.bianca import completeness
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
    """Every required cell of the BIA workbook, for one function."""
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
        "bcm_alternate_nik": 456,  # typed as a number
        "bcm_alternate_phone": "0813",
        "bcm_alternate_email": "sari@example.co.id",
        "ra_considers_bc": "Yes",
        "ra_tools": "RA tool",
        "ra_controls_included": "Yes",
    }
    for name, value in values.items():
        sign[L.SIGN_CELLS[name][0]] = value
    for i, ref in enumerate(L.RA_GRADE_CELLS.values()):
        wb[L.RA][ref] = i + 1
    wb[L.RA][L.RA_COMPLETED_CELL] = "Yes"
    wb[L.RA][L.RA_OTHERS_NOTE_CELL] = "Others: Contractors"
    wb[L.P1]["B73"] = "Hourly revenue x hours"
    wb[L.P2A]["B132"] = "Legacy system, accepted by management"

    p1, r = wb[L.P1], L.p1_row(0)
    p1[f"C{r}"] = "Payments"
    for i, column in enumerate(L.P1_LOSS_COLS):
        p1[f"{column}{r}"] = (i + 1) * 1_000_000
    for column in L.P1_SCORE_COLS:
        p1[f"{column}{r}"] = 1
        p1[f"{column}{r + 1}"] = 2
    p1[f"U{r}"] = " 1 day"  # the workbook's list has a space before some values

    p2a = wb[L.P2A]
    p2a["E10"] = "1 day"
    p2a["G10"], p2a["J10"], p2a["K10"], p2a["M10"] = (
        "Omni (OMNI)", "Yes", 2, "Minimal Dependency",
    )  # fmt: skip
    p2a["O11"], p2a["P11"], p2a["Q11"] = "Legacy", "30 hrs", "LST"
    p2a["R11"], p2a["S11"], p2a["U11"] = "Yes", 1, "Partial Dependency"

    p2b = wb[L.P2B]
    p2b["D9"] = 0.5  # a percentage cell
    p2b["F9"], p2b["L9"] = "NA", "NA"

    p3 = {
        "total_staff": 10, "staff_required": 5, "recovery_level": "50%",
        "prioritization_strategy": "x", "outstanding_strategy": "y",
        "alt_site_strategy": "Hyspace", "seats_current": 10, "seats_required": 5,
        "res_pc": 5, "res_phone": 5, "res_fax": 0, "res_copier": 1,
        "vital_record": "Contracts", "vital_record_location": "Safe",
    }  # fmt: skip
    for key, value in p3.items():
        wb[L.P3][f"{L.P3_COLS[key]}{L.P3_FIRST_ROW}"] = value
    p4 = {"description": "d", "frequency": "Daily", "critical_timings": "09:00",
          "critical_activity": "a"}  # fmt: skip
    for key, value in p4.items():
        wb[L.P4][f"{L.P4_COLS[key]}{L.P4_FIRST_ROW}"] = value
    return wb


def upload(client, wb, url="/api/bianca/imports", name="whatever.xlsx"):
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return client.post(url, data={"file": (buffer, name)}, content_type=MIME)


def attach_org_structure(client, bia_id):
    """Submit needs the Group's organisation structure, attached on the web."""
    url = f"/api/bianca/assessments/{bia_id}/org-structure"
    response = client.post(url, data={"file": (io.BytesIO(b"%PDF-1.4 org"), "org.pdf")})
    assert response.status_code == 200, response.json


def test_a_complete_template_makes_a_draft_whatever_the_file_is_called(client_a):
    response = upload(client_a, fill(template(client_a)), name="my copy (3).xlsx")
    assert response.status_code == 201, response.json["problems"]
    body = response.json
    assert body["status"] == "draft" and body["input_method"] == "excel"
    assert body["import_result"]["can_import"] is True
    # All but the organisation structure, attached on the web (Submit needs it).
    assert body["problems"] == [
        "RA Questionnaire > The Group's organisation structure is required."
    ]
    assert (body["org_group"], body["main_location"]["code"]) == ("Group A", "HO-0001")
    assert body["total_staff"] == 15 and body["loss_totals"][0] == 1_000_000
    assert body["staff_others_note"] == "Contractors"
    fn = body["functions"][0]
    assert (fn["name"], fn["category"]) == ("Payments", "Important")
    omni, legacy = fn["it_dependencies"]
    assert (omni["rto"], omni["daat_hours"]) == ("6", 16.0)  # RTO from the database: 24 - 6 - 2
    assert (legacy["is_other"], legacy["daat_hours"]) == (True, -7.0)
    assert any("negative" in w for w in legacy["daat_warnings"])


@pytest.mark.parametrize("hyspace_site", [None, "Menara (HO-0002)"])
def test_import_keeps_special_locations_without_requiring_floors(client_a, hyspace_site):
    wb = fill(template(client_a))
    sign = wb[L.SIGN]
    sign["G12"], sign["G13"] = "Work From Home", None
    sign["G17"] = f"Hyspace: {hyspace_site}" if hyspace_site else "Hyspace"
    sign["G18"] = None
    response = upload(client_a, wb)
    assert response.status_code == 201, response.json
    result = response.json
    assert result["problems"] == [completeness.ORG_STRUCTURE_MISSING]
    assert result["main_location_mode"] == "work_from_home" and result["main_location"] is None
    assert result["alt_location_mode"] == "hyspace"
    assert (result["alt_location"] or {}).get("code") == ("HO-0002" if hyspace_site else None)


def test_work_from_home_discards_old_building_and_floor_on_web(client_a):
    draft = upload(client_a, fill(template(client_a))).json
    endpoint = f"/api/bianca/assessments/{draft['id']}"
    response = client_a.put(endpoint, json={"main_location_mode": "work_from_home"})
    assert response.status_code == 200, response.json
    assert response.json["main_location"] is None and response.json["main_floor"] is None
    assert response.json["problems"] == [completeness.ORG_STRUCTURE_MISSING]
    back = client_a.put(endpoint, json={"main_location_mode": None})
    assert any("Main location floor is required" in issue for issue in back.json["problems"])


def test_an_empty_cell_stops_the_upload_and_says_what(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN]["G23"] = None
    wb[L.P4]["D8"] = None
    response = upload(client_a, wb)
    assert response.status_code == 422
    messages = [p["message"] for p in response.json["problems"]]
    assert any("BCM Coordinator email" in m for m in messages)
    assert any("Function 1 (Payments) > Function description" in m for m in messages)
    assert db.session.scalar(db.select(db.func.count(BiancaAssessment.id))) == 0


def test_an_impact_that_goes_down_over_time_stops_the_upload(client_a):
    # A longer disruption never loses less, nor scores lower, than a shorter one (MoM 3 Dec).
    wb = fill(template(client_a))
    p1, r = wb[L.P1], L.p1_row(0)
    p1[f"E{r}"] = 500_000  # Day 1 below the 1,000,000 of 4 hours
    p1[f"M{r}"] = 3  # regulatory score 3 at 4 hours, then 1
    p1[f"N{r + 1}"] = 1  # customer score 2 at 4 hours, then 1 on Day 1
    response = upload(client_a, wb)
    assert response.status_code == 422
    messages = [p["message"] for p in response.json["problems"]]
    assert (
        "Function 1 (Payments) > Part 1 > Cumulative loss: Day 1 (IDR 500,000) is less than"
        " 4 hours (IDR 1,000,000): it can't go down over time." in messages
    )
    assert any("Regulatory score: Day 1 (1) is less than 4 hours (3)" in m for m in messages)
    assert any("Customer score: Day 1 (1) is less than 4 hours (2)" in m for m in messages)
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
    assert "isn't the BIA workbook" in response.json["problems"][0]["message"]


def test_a_template_for_a_picked_group_makes_a_bia_of_that_group(client_a):
    make_user(RINA, directorate="Dir B", sub_directorate="Sub B", org_group="Group B")
    sign_in(client_a, ALAN, roles=("bcm_admin",))  # only a BCM Admin picks another Group
    response = client_a.get(
        "/api/bianca/imports/template",
        query_string={"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"},
    )
    assert response.status_code == 200
    assert "Group-B" in response.headers["Content-Disposition"]
    made = upload(client_a, fill(openpyxl.load_workbook(io.BytesIO(response.data))))
    assert made.status_code == 201, made.json
    assert (made.json["directorate"], made.json["org_group"]) == ("Dir B", "Group B")


def test_a_template_for_a_group_not_in_the_list_is_refused(client_a):
    bad = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Ghost"}
    assert client_a.get("/api/bianca/imports/template", query_string=bad).status_code == 422
    wb = fill(template(client_a))
    wb[L.META]["B5"] = "Ghost"
    response = upload(client_a, wb)
    assert response.status_code == 422
    assert "aren't in the organisation list" in response.json["problems"][0]["message"]


def test_a_template_of_another_group_cannot_replace_a_draft(client_a):
    make_user(RINA, directorate="Dir B", sub_directorate="Sub B", org_group="Group B")
    draft = client_a.post("/api/bianca/assessments", json={}).json
    sign_in(client_a, ALAN, roles=("bcm_admin",))
    other = client_a.get(
        "/api/bianca/imports/template",
        query_string={"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"},
    )
    sign_in(client_a, ALAN)
    # A BCM User can't make a BIA of another Group from it either.
    made = upload(client_a, fill(openpyxl.load_workbook(io.BytesIO(other.data))))
    assert made.status_code == 422
    assert any("your own Group" in p["message"] for p in made.json["problems"])
    url = f"/api/bianca/assessments/{draft['id']}/import"
    for path in (url, url + "/preview"):
        wb = fill(openpyxl.load_workbook(io.BytesIO(other.data)))
        response = upload(client_a, wb, path)
        assert "not for this BIA's Group" in response.json["problems"][0]["message"]
    assert upload(client_a, fill(template(client_a)), url).status_code == 200


def test_a_changed_group_cell_does_not_matter_only_the_template_does(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN]["G8"] = "Group Z"
    assert upload(client_a, wb).json["org_group"] == "Group A"


def test_a_coordinator_in_the_user_directory_is_linked(client_a):
    sari = make_user(
        {"email": "sari@example.co.id", "name": "Sari Dewi"}, **GROUP, employee_id="456"
    )
    made = upload(client_a, fill(template(client_a))).json
    assert made["bcm_alternate_user"]["id"] == sari.id
    assert made["bcm_alternate"] == "Sari Dewi"  # the directory's name, not the typed "Sari"
    assert made["bcm_coordinator_user"] is None  # budi@ isn't a user: kept as typed
    assert made["bcm_coordinator"] == "Budi"


def test_unknown_system_and_location_are_pointed_at(client_a):
    wb = fill(template(client_a))
    wb[L.SIGN]["G12"] = "Nowhere (XX-1)"
    wb[L.P2A]["G10"] = "Ghost (GHOST)"
    response = upload(client_a, wb)
    problems = response.json["problems"]
    assert {(p["sheet"], p["cell"]) for p in problems if p["cell"]} >= {
        (L.SIGN, "G12"),
        (L.P2A, "G10"),
    }


def test_a_value_outside_the_list_is_refused(client_a):
    wb = fill(template(client_a))
    wb[L.P1]["U10"] = "5 hours"
    response = upload(client_a, wb)
    assert response.status_code == 422
    assert any("suggested_mtd" in p["message"] for p in response.json["problems"])


def test_data_on_a_row_without_a_function_name_is_flagged(client_a):
    wb = fill(template(client_a))
    wb[L.P3]["G11"] = 7
    response = upload(client_a, wb)
    problems = response.json["problems"]
    assert any("Function 2 has data but no name" in p["message"] for p in problems)
    assert any((p["sheet"], p["cell"]) == (L.P3, "G11") for p in problems)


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
    assert response.status_code == 422  # the organisation structure isn't attached yet
    assert "organisation structure" in response.json["details"]["bia"]
    attach_org_structure(client_a, bia["id"])
    response = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert response.status_code == 200, response.json
    assert (response.json["status"], response.json["pending_role"]) == ("in_approval", "group_head")
    assert response.json["bcp_required"] is None  # Payments is Important: no BCP follows
    row = db.session.get(BiancaAssessment, bia["id"])
    assert [(s.role, s.status) for s in row.signoffs] == [
        ("bcm_coordinator", "approved"),
        ("group_head", "pending"),
        ("head_of", "pending"),
        ("bcm_head", "pending"),
    ]
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 409
    assert client_a.put(f"/api/bianca/assessments/{bia['id']}", json={}).status_code == 409


def test_submit_says_a_bcp_follows_when_a_function_is_business_critical(client_a):
    """MoM 14 Dec: the form thanks the coordinator and says the Group must fill in a BCP once the
    BIA is final, when a function is in BCP > Manage's required categories."""
    bia = upload(client_a, fill(template(client_a))).json
    signer = make_user(RINA, **GROUP)
    client_a.put(
        f"/api/bianca/assessments/{bia['id']}",
        json={"signoff_users": {role: signer.id for role in c.APPROVER_ROLES}},
    )
    attach_org_structure(client_a, bia["id"])
    row = db.session.get(BiancaAssessment, bia["id"])
    row.functions[0].category = "Business Critical"
    db.session.commit()
    response = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert response.status_code == 200, response.json
    assert response.json["bcp_required"] == {
        "categories": ["Business Critical"],
        "functions": 1,
        "names": ["Payments"],
    }


def test_a_copy_of_the_workbook_without_the_bianca_sheet_takes_the_sign_off_group(client_a):
    """The BIA workbook filled the old way (not downloaded from BIANCA) is read too."""
    wb = fill(template(client_a))
    del wb[L.META]
    made = upload(client_a, wb)
    assert made.status_code == 201, made.json
    assert made.json["org_group"] == "Group A"
    wb = fill(template(client_a))
    del wb[L.META]
    wb[L.SIGN]["G8"] = "Nobody's group"
    refused = upload(client_a, wb)
    assert refused.status_code == 422
    assert "Sign Off Page (D7, D8, G8)" in refused.json["problems"][0]["message"]


def test_an_older_bianca_template_is_refused(client_a):
    wb = fill(template(client_a))
    wb[L.META]["B2"] = "1.0"
    response = upload(client_a, wb)
    assert response.status_code == 422
    assert "older BIA template" in response.json["problems"][0]["message"]
