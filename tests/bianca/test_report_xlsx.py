"""The BIA as an Excel report to calculate with (MoM 9 Dec, report_xlsx.py), next to the
workbook export ("Excel legacy"): flat tables, real numbers, formulas whose results are in the
file, and a Summary with key figures and charts."""

import io
import re
import zipfile

import openpyxl

from app.extensions import db
from app.models import AuditEvent
from app.services.reports.formula_engine import Workbook
from tests.bianca import test_import as workbook

client_a = workbook.client_a
SHEETS = ["Summary", "Functions", "Impact", "IT Dependencies", "Non-IT Dependencies", "Lists"]


def test_the_report_has_its_tables_and_their_figures(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    response = client_a.get(f"/api/bianca/assessments/{bia['id']}/report.xlsx")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].endswith("_report.xlsx")
    book = openpyxl.load_workbook(io.BytesIO(response.data))
    assert book.sheetnames == SHEETS
    assert set(book["Functions"].tables) == {"tblFunctions"}
    assert book["Functions"]["G5"].value.startswith("=IFERROR(INDEX(Lists!")

    # The results are in the file (Protected View, previews), as Excel works them out.
    values = openpyxl.load_workbook(io.BytesIO(response.data), data_only=True)
    functions = values["Functions"]
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    fn = detail["functions"][0]
    assert functions["B5"].value == fn["name"]
    assert functions["F5"].value == fn["expected_mtd"]
    assert functions["H5"].value == fn["category"]
    assert functions["L5"].value == len(fn["it_dependencies"])
    impact = values["Impact"]
    assert impact["B5"].value == fn["name"] and impact["C5"].value == "4 hours"
    assert impact["E5"].value == 4
    summary = values["Summary"]
    assert summary["B13"].value == len(detail["functions"])
    assert summary["C5"].value == bia["ref_no"]

    # Opens in Excel without a repair: text in shared strings, charts' categories as text.
    with zipfile.ZipFile(io.BytesIO(response.data)) as package:
        assert "xl/sharedStrings.xml" in package.namelist()
        assert b't="inlineStr"' not in package.read("xl/worksheets/sheet2.xml")
        assert b"<strRef>" in package.read("xl/charts/chart1.xml")
        # No cell comment (its VML drawing), no selection of a pane that isn't there.
        assert not [name for name in package.namelist() if name.endswith(".vml")]
        lists = package.read("xl/worksheets/sheet6.xml")
        assert b"<pane" not in lists and b'pane="topRight"' not in lists
        # A conditional format never points at another sheet (Excel drops it): a name does.
        for sheet in ("sheet2", "sheet3"):
            rules = re.findall(
                rb"<formula>([^<]*)</formula>", package.read(f"xl/worksheets/{sheet}.xml")
            )
            assert rules and not [rule for rule in rules if b"!" in rule]
        assert b'<definedName name="LossAlert">Lists!$J$4' in package.read("xl/workbook.xml")

    event = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "bianca.workbook_exported")
    ).one()
    assert event.detail["format"] == "report"


def test_some_functions_only(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}/report.xlsx"
    assert client_a.get(f"{url}?functions=9").status_code == 422
    book = openpyxl.load_workbook(io.BytesIO(client_a.get(f"{url}?functions=1").data))
    assert book["Functions"]["A5"].value == 1 and book["Functions"]["A6"].value is None


def test_the_formula_engine_counts_and_looks_up():
    cells = {("S", f"A{r}"): v for r, v in enumerate(["Yes", "No", "Yes", None, "NA"], start=1)}
    cells |= {("S", f"B{r}"): v for r, v in enumerate([10, 20, 30, 40, 50], start=1)}
    book = Workbook(
        values=cells,
        formulas={
            ("T", "A1"): 'COUNTIF(S!A1:A5,"Yes")',
            ("T", "A2"): 'COUNTIFS(S!A1:A5,"<>NA",S!B1:B5,">15")',
            ("T", "A3"): 'SUMIFS(S!B1:B5,S!A1:A5,"Yes")',
            ("T", "A4"): '_xlfn.MAXIFS(S!B1:B5,S!A1:A5,"No")',
            ("T", "A5"): 'INDEX(S!B1:B5,MATCH("NA",S!A1:A5,0))',
            ("T", "A6"): "COUNTA(S!A1:A5)",
            ("T", "A7"): "MIN(S!B1:B5)",
            ("T", "A8"): 'IFERROR(MATCH("x",S!A1:A5,0),"none")',
            ("T", "A9"): "ISNUMBER(S!B1)",
        },
    )
    got = [book.value("T", f"A{r}") for r in range(1, 10)]
    assert got == [2, 3, 40, 20, 50, 4, 10, "none", True]


def test_text_that_starts_with_equals_stays_text(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    fn = detail["functions"][0]
    fn["description"] = "=Payments to clearing"
    keep = {key: fn[key] for key in ("name", "description")}
    assert (
        client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [keep]}).status_code
        == 200
    )
    data = client_a.get(f"/api/bianca/assessments/{bia['id']}/report.xlsx").data
    sheet = openpyxl.load_workbook(io.BytesIO(data))["Functions"]
    assert sheet["C5"].value == "=Payments to clearing" and sheet["C5"].data_type == "s"
