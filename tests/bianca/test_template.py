import io

import openpyxl
import pytest

from app.extensions import db
from app.models import Application, RaLocation
from app.services.bianca import layout as L
from tests.conftest import ALAN, make_user, sign_in

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}


@pytest.fixture
def client_a(app, client):
    db.session.add_all(
        [
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            Application(application_code="GONE", application_name="Gone", is_active=False),
            RaLocation(
                name="Graha CIMB", code="HO-0001", kind="head_office", address="Jl. Sudirman"
            ),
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


def test_the_template_is_the_bia_workbook_and_marks_itself(client_a):
    wb, response = book(client_a)
    assert set(L.NEEDED_SHEETS) <= set(wb.sheetnames)
    assert "Appendix" in wb.sheetnames and "MST Frecuency" in wb.sheetnames
    meta = {wb[L.META].cell(i, 1).value: wb[L.META].cell(i, 2).value for i in range(1, 7)}
    assert meta["template"] == L.TEMPLATE_ID and meta["version"] == "2.4"
    assert meta["group"] == "Group A"
    assert "Group-A" in response.headers["Content-Disposition"]
    assert wb[L.META].sheet_state == "hidden"


def test_the_group_is_filled_in_and_the_lists_come_from_the_database(client_a):
    wb, _ = book(client_a)
    sign = wb[L.SIGN]
    assert (sign["D7"].value, sign["D8"].value, sign["G8"].value) == ("Dir A", "Sub A", "Group A")
    offices = [wb[L.OFFICES].cell(r, 3).value for r in range(4, 9)]
    assert offices == [
        "Graha CIMB (HO-0001)",
        "Work From Home",
        "Hyspace",
        "Hyspace: Graha CIMB (HO-0001)",
        None,
    ]
    assert wb[L.OFFICES]["D5"].value == "Not applicable"
    assert wb[L.OFFICES]["D6"].value == "Site not specified"
    assert wb[L.OFFICES]["D7"].value == "Jl. Sudirman"
    apps = [wb[L.APPS].cell(r, 2).value for r in range(6, 9)]
    assert apps == ["NA", "Omni (OMNI)", None]  # the inactive one is left out
    expected = [wb[L.MTD_TIME].cell(r, 4).value for r in range(4, 20)]
    assert expected[0] == "1 hour" and "NA" not in expected
    category = wb[L.CATEGORY]
    assert (category["B3"].value, category["C3"].value) == ("1 hour", "Business Critical")
    assert [wb[L.GROUPS].cell(r, 1).value for r in range(2, 5)] == ["NA", "Group A", None]
    assert wb[L.RA][L.RA_COMPLETED_CELL].value is None  # the sample's "Yes" is cleared


def test_the_lookups_follow_the_lists(client_a):
    wb, _ = book(client_a)
    for address in ("G10", "G15"):
        assert "'MST_Office Location'!$C$4:$D$7" in wb[L.SIGN][address].value
    assert "'App. Systems'!$B$6:$F$7" in wb[L.P2A]["H10"].value
    assert "'BIA Category'!$B$3:$C$17" in wb[L.P2A]["F10"].value
    assert wb[L.P1]["D70"].value == "=SUM(D10:D69)"
    for sheet, ref in ((L.P3, "E34"), (L.P4, "C32"), ("Appendix", "F31")):
        assert "BF_Criticality_25" in wb[sheet][ref].value
        assert "BF_Criticality_26" not in wb[sheet][ref].value


def test_the_drop_downs_of_the_workbook_are_kept(client_a):
    """openpyxl drops Excel 2010 data validations: check the file's XML itself."""
    import re
    import zipfile

    response = client_a.get("/api/bianca/imports/template")
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = archive.namelist()
        xml = "".join(
            archive.read(n).decode() for n in names if n.startswith("xl/worksheets/sheet")
        )
    sources = set(re.findall(r"<xm:f>(.*?)</xm:f>", xml))
    assert "'App. Systems'!$B$6:$B$7" in sources
    assert "'MST_Office Location'!$C$4:$C$7" in sources
    assert "'MST_MTD Time'!$D$4:$D$18" in sources and "'MST_MTD Time'!$E$4:$E$20" in sources
    assert not any("sharepoint" in source.lower() for source in sources)
    assert not any("externalLink" in n for n in names)
    assert '<formula1>"Yes,No"</formula1>' in xml  # added for the Sign Off questions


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
    response = client_a.get("/api/bianca/imports/template")
    wb = openpyxl.load_workbook(io.BytesIO(response.data))
    wb[L.SIGN]["G12"] = "Graha CIMB (HO-0001)"
    wb[L.P1]["C10"] = "Payments"
    wb[L.P1]["D10"], wb[L.P1]["D12"] = 100, 50
    wb[L.P2A]["E10"] = "4 hours"
    wb[L.P2A]["G10"] = "Omni (OMNI)"
    for i, ref in enumerate(L.RA_GRADE_CELLS.values()):
        wb[L.RA][ref] = i + 1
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
        timeout=180,
    )
    out = openpyxl.load_workbook(tmp_path / "out" / "t.xlsx", data_only=True)
    assert out[L.P1]["D70"].value == 150
    assert out[L.RA]["E16"].value == 15
    assert out[L.SIGN]["G10"].value == "Jl. Sudirman"
    assert out[L.P2A]["C10"].value == "Payments"
    assert out[L.P2A]["F10"].value == "Business Critical"
    assert (str(out[L.P2A]["H10"].value), out[L.P2A]["I10"].value) == ("6", "LDB")
