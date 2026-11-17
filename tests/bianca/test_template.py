import io

import openpyxl
import pytest

from app.extensions import db
from app.models import Application, RaLocation
from app.models.bianca import constants as c
from app.services.bianca import layout as L
from tests.conftest import ALAN, make_user, sign_in

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}


@pytest.fixture
def client_a(app, client):
    db.session.add_all(
        [
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            Application(application_code="GONE", application_name="Gone", is_active=False),
            RaLocation(name="Graha CIMB", code="HO-0001", kind="head_office"),
        ]
    )
    db.session.commit()
    make_user(ALAN, **GROUP)
    sign_in(client, ALAN)
    return client


def book(client):
    response = client.get("/api/bianca/imports/template")
    assert response.status_code == 200
    assert response.mimetype.endswith("spreadsheetml.sheet")
    return openpyxl.load_workbook(io.BytesIO(response.data)), response


def test_template_has_the_sheets_and_marks_itself(client_a):
    wb, response = book(client_a)
    assert set(L.NEEDED_SHEETS) <= set(wb.sheetnames)
    meta = {wb[L.META].cell(i, 1).value: wb[L.META].cell(i, 2).value for i in range(1, 7)}
    assert meta["template"] == L.TEMPLATE_ID and meta["group"] == "Group A"
    assert "Group-A" in response.headers["Content-Disposition"]
    assert wb[L.META].sheet_state == "hidden" and wb[L.LISTS].sheet_state == "hidden"


def test_the_group_is_filled_in_and_the_masters_come_from_the_database(client_a):
    wb, _ = book(client_a)
    sign = wb[L.SIGN]
    assert sign[f"D{L.sign_row('org_group')}"].value == "Group A"
    lists = wb[L.LISTS]
    systems = [lists.cell(r, 1).value for r in range(2, 8) if lists.cell(r, 1).value]
    assert systems == ["NA", "Others", "Omni (OMNI)"]  # the inactive one is left out
    assert lists["E2"].value == "Graha CIMB (HO-0001)"


def test_the_formulas_are_the_workbooks(client_a):
    wb, _ = book(client_a)
    assert wb[L.RA][f"D{L.RA_TOTAL_ROW}"].value == "=SUM(D5:D9)"
    assert wb[L.P1]["C39"].value == "=SUM(C9:C38)"
    assert wb[L.P1]["J39"].value == "=SUM(J9:J38)"
    assert "VLOOKUP" in wb[L.P2A]["D8"].value and "'BIA Category'!" in wb[L.P2A]["D8"].value
    assert wb[L.P2A]["B8"].value == "=IF('Part 1 Impact'!B9=\"\",\"\",'Part 1 Impact'!B9)"
    assert "VLOOKUP" in wb[L.P2A]["F8"].value


def test_a_function_has_room_in_every_part(client_a):
    wb, _ = book(client_a)
    assert wb[L.P1].cell(L.P1_FIRST_ROW, 1).value == 1
    assert wb[L.P1].cell(L.P1_LAST_ROW, 1).value == c.MAX_FUNCTIONS
    last = L.block_row(c.MAX_FUNCTIONS - 1, c.IT_SLOTS - 1)
    assert wb[L.P2A].cell(last, 5).border.left.style == "thin"
    assert wb[L.P3].cell(L.ONE_ROW_FIRST + 29, 2).value.startswith("=IF(")
    headers = [wb[L.P4].cell(L.ONE_ROW_FIRST - 1, k).value for k in (3, 4, 5, 6)]
    assert headers == [label for _, label in L.P4_FIELDS]


def test_dropdowns_exist_for_the_choice_columns(client_a):
    wb, _ = book(client_a)
    sources = {v.formula1 for v in wb[L.P2A].data_validations.dataValidation}
    assert "=Lists!$A$2:$A$4" in sources  # NA, Others and the one active application
    assert any(v.type == "list" for v in wb[L.SIGN].data_validations.dataValidation)


def test_the_template_needs_a_group(client, app):
    make_user(ALAN)
    sign_in(client, ALAN)
    assert client.get("/api/bianca/imports/template").status_code == 422


def test_formulas_calculate_in_libreoffice(client_a, tmp_path):
    import shutil
    import subprocess  # noqa: S404

    soffice = shutil.which("soffice")
    if soffice is None:
        pytest.skip("LibreOffice is not installed")
    wb, _ = book(client_a)
    sheet = wb[L.P1]
    sheet.cell(L.P1_FIRST_ROW, 2, "Payments")
    sheet.cell(L.P1_FIRST_ROW, 3, 100)
    sheet.cell(L.P1_FIRST_ROW + 1, 3, 50)
    wb[L.P2A].cell(8, 3, "4 hours")
    wb[L.P2A].cell(8, 5, "Omni (OMNI)")
    for i in range(len(c.STAFF_GRADES)):
        wb[L.RA].cell(L.RA_FIRST_ROW + i, 4, i + 1)
    path = tmp_path / "t.xlsx"
    wb.save(path)
    subprocess.run(  # noqa: S603
        [
            soffice,
            "--headless",
            "--convert-to",
            "xlsx:Calc MS Excel 2007 XML",
            "--outdir",
            str(tmp_path / "out"),
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    out = openpyxl.load_workbook(tmp_path / "out" / "t.xlsx", data_only=True)
    assert out[L.P1]["C39"].value == 150
    assert out[L.RA][f"D{L.RA_TOTAL_ROW}"].value == 15
    assert out[L.P2A]["B8"].value == "Payments"
    assert out[L.P2A]["D8"].value == "Business Critical"
    assert (out[L.P2A]["F8"].value, out[L.P2A]["G8"].value) == ("6", "LDB")
