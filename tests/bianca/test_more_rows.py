"""More than four IT systems and upstreams / downstreams a function: the web takes up to 50 (MoM
7 Dec); the export gives the function's block of Part 2a / Pt2b as many rows (MoM 8 Dec), and
Upload Excel reads a block of any length, also one grown in Excel. The "More" sheets of the
exports of 7 Dec still read back. The formulas' results are in the file (Protected View)."""

import io

import openpyxl

from app.models.bianca import constants as c
from app.schemas.bianca.assessment import FunctionIn
from app.services.bianca import layout as L
from app.services.bianca import workbook_rows
from app.services.reports.formula_engine import Workbook
from app.services.reports.xlsx_editor import XlsxPackage
from tests.bianca.periods import made_last_year
from tests.bianca.test_import import client_a, fill, template, upload  # noqa: F401 (fixture)

OTHER = {
    "is_other": True, "rto": "4", "rpo": "1", "workaround": "No", "backlog_hours": 1,
    "system_usage": "Partial Dependency",
}  # fmt: skip
CLEARING = {  # a second function, with one system and one upstream
    "it_dependencies": [{**OTHER, "application_name": "Clearing system"}],
    "dependencies": [{"up_name": "NA", "down_name": "NA"}],
}


def _names(book) -> dict[str, str]:
    return {name: defined.attr_text for name, defined in book.defined_names.items()}


def _bia_with(client, systems: int, dependencies: int) -> dict:
    """A BIA whose function 1 has `systems` IT systems and `dependencies` rows of upstreams /
    downstreams, with a second function after it."""
    bia = upload(client, fill(template(client))).json
    fn = client.get(f"/api/bianca/assessments/{bia['id']}").json["functions"][0]
    fn["it_dependencies"] = [
        {**OTHER, "application_name": f"Legacy {n}"} for n in range(1, systems + 1)
    ]
    mtd = client.get("/api/bianca/lookups").json["dependency_mtd"][0]
    full = {"capacity": "100%", "mtd": mtd, "sla": "1 day", "outsourced": "No", "material": "No"}
    up = {f"up_{key}": value for key, value in full.items()}
    down = {f"down_{key}": value for key, value in full.items()}
    fn["dependencies"] = [
        {**up, "up_name": f"Vendor {n}", **({**down, "down_name": f"Client {n}"} if n < 3 else {})}
        for n in range(1, dependencies + 1)
    ]
    body = {key: value for key, value in fn.items() if key in FunctionIn.model_fields}
    saved = client.put(
        f"/api/bianca/assessments/{bia['id']}",
        json={
            "functions": [body, {**body, "name": "Clearing", **CLEARING}],
            "justification_rto": "Legacy systems, accepted",
            "justification_dependency": "Vendors under contract",
        },
    )
    assert saved.status_code == 200, saved.json
    return saved.json


def test_the_blank_template_keeps_four_rows_a_function_and_no_more_sheets(client_a):  # noqa: F811
    wb = template(client_a)
    assert L.P2A_MORE not in wb.sheetnames and L.P2B_MORE not in wb.sheetnames
    names = _names(wb)
    assert L.blocks_from_names(L.P2A, names) == L.template_blocks(L.P2A)
    assert L.blocks_from_names(L.P2B, names) == L.template_blocks(L.P2B)


def test_a_function_with_ten_systems_gets_ten_rows_and_reads_back(client_a):  # noqa: F811
    bia = _bia_with(client_a, systems=10, dependencies=7)
    exported = client_a.get(f"/api/bianca/assessments/{bia['id']}/export")
    assert exported.status_code == 200
    book = openpyxl.load_workbook(io.BytesIO(exported.data))
    assert L.P2A_MORE not in book.sheetnames
    names = _names(book)
    # Function 1 has rows 10-19 in Part 2a and 9-15 in Pt2b; what follows moved down with it.
    assert names["MTD_2"] == "'Part 2a Identify IT Dependency'!$E$20"
    assert names["BF_Criticality_2"] == "'Part 2a Identify IT Dependency'!$F$20"
    assert names["Justification_RTO"] == "'Part 2a Identify IT Dependency'!$B$138"
    assert names["Planned_Capacity2"] == "'Pt2b Identify Non-IT Dependency'!$D$16"
    p2a, p2b = book[L.P2A], book[L.P2B]
    assert [p2a[f"O{r}"].value for r in range(10, 20)] == [f"Legacy {n}" for n in range(1, 11)]
    assert p2a["O20"].value == "Clearing system"
    # A new row is a copy of the one above: its formulas point at its own row.
    assert p2a["H15"].value.startswith('=IF(G15="","",VLOOKUP(G15,')
    assert p2a["C20"].value.startswith("=IF( Process2")
    assert p2a["B138"].value == "Legacy systems, accepted"
    assert [p2b[f"F{r}"].value for r in range(9, 16)] == [f"Vendor {n}" for n in range(1, 8)]
    assert p2b["C16"].value.startswith("=IF( Process2")
    assert p2b["B134"].value.startswith("Vendors under contract")

    # The results of the formulas are in the file, for Protected View and previews.
    values = openpyxl.load_workbook(io.BytesIO(exported.data), data_only=True)
    appendix = values["Appendix"]
    assert [appendix["D7"].value, appendix["D8"].value] == ["Payments", "Clearing"]
    assert appendix["F7"].value and appendix["G7"].value
    assert values[L.P2A]["C20"].value == "Clearing"
    assert values[L.P2B]["C16"].value == "Clearing"

    made_last_year(bia["id"])  # read back as next period's (one BIA a Group a period)
    again = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(exported.data), "bia.xlsx")},
        content_type="multipart/form-data",
    )
    assert again.status_code == 201, again.json["problems"]
    copy = client_a.get(f"/api/bianca/assessments/{again.json['id']}").json
    first, second = copy["functions"][:2]
    assert [s["application_name"] for s in first["it_dependencies"]] == [
        f"Legacy {n}" for n in range(1, 11)
    ]
    assert [d["up_name"] for d in first["dependencies"]] == [f"Vendor {n}" for n in range(1, 8)]
    assert second["name"] == "Clearing"
    assert [s["application_name"] for s in second["it_dependencies"]] == ["Clearing system"]
    assert copy["justification_rto"] == "Legacy systems, accepted"


def test_rows_added_in_excel_are_read(client_a):  # noqa: F811
    """Whoever fills the workbook inserts two rows in function 1's block, as Excel would."""
    data = client_a.get("/api/bianca/imports/template").data
    package = XlsxPackage(data)
    workbook_rows.insert_rows(package, L.P2A, L.p2a_row(0, 3), 2)
    wb = openpyxl.load_workbook(io.BytesIO(package.to_bytes()))
    wb = fill(wb)
    p2a = wb[L.P2A]
    p2a["B132"], p2a["B134"] = None, "Legacy system, accepted by management"  # moved down two
    for r, name in ((12, "Legacy 3"), (13, "Legacy 4"), (14, "Legacy 5"), (15, "Legacy 6")):
        p2a[f"O{r}"], p2a[f"P{r}"], p2a[f"Q{r}"], p2a[f"R{r}"] = name, "4", "1", "No"
        p2a[f"S{r}"], p2a[f"U{r}"] = 1, "Partial Dependency"
    response = upload(client_a, wb)
    assert response.status_code == 201, response.json["problems"]
    bia = client_a.get(f"/api/bianca/assessments/{response.json['id']}").json
    names = [s.get("application_name") for s in bia["functions"][0]["it_dependencies"]]
    assert names[-4:] == ["Legacy 3", "Legacy 4", "Legacy 5", "Legacy 6"]


def _with_more_sheet(wb):
    """An export of 7 Dec: function 1's fifth and sixth systems in the "More" sheet."""
    more = wb.create_sheet(L.P2A_MORE)
    more["A4"], more["C4"], more["G4"], more["H4"], more["I4"] = (
        1, "Omni (OMNI)", "Yes", 3, "Minimal Dependency",
    )  # fmt: skip
    more["A5"], more["D5"], more["E5"], more["F5"], more["G5"], more["H5"], more["I5"] = (
        "1", "Legacy 5", "8", "2", "No", 2, "Full Dependency",
    )  # fmt: skip
    return wb


def test_the_more_sheets_of_older_exports_still_read(client_a):  # noqa: F811
    response = upload(client_a, _with_more_sheet(fill(template(client_a))))
    assert response.status_code == 201, response.json["problems"]
    bia = client_a.get(f"/api/bianca/assessments/{response.json['id']}").json
    systems = bia["functions"][0]["it_dependencies"]
    assert [s.get("application_name") for s in systems][-2:] == ["Omni", "Legacy 5"]


def test_a_more_row_for_a_function_that_isnt_there_is_told(client_a):  # noqa: F811
    wb = fill(template(client_a))
    more = wb.create_sheet(L.P2A_MORE)
    more["A4"], more["D4"] = 7, "Legacy 9"
    response = upload(client_a, wb)
    assert response.status_code == 422
    assert any(
        p["sheet"] == L.P2A_MORE and p["cell"] == "A4" and "Function 7" in p["message"]
        for p in response.json["problems"]
    )


def test_the_web_takes_up_to_fifty_a_function(client_a):  # noqa: F811
    bia = upload(client_a, fill(template(client_a))).json
    fn = client_a.get(f"/api/bianca/assessments/{bia['id']}").json["functions"][0]
    fn["it_dependencies"] = [
        {**OTHER, "application_name": f"Legacy {n}"} for n in range(c.MAX_IT_SYSTEMS)
    ]
    fn["dependencies"] = [{"up_name": f"Party {n}"} for n in range(6)]
    body = {key: fn[key] for key in ("name", "it_dependencies", "dependencies")}
    saved = client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [body]})
    assert saved.status_code == 200, saved.json
    got = saved.json["functions"][0]
    assert len(got["it_dependencies"]) == c.MAX_IT_SYSTEMS and len(got["dependencies"]) == 6

    body["it_dependencies"].append({**OTHER, "application_name": "One too many"})
    refused = client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [body]})
    assert refused.status_code == 422


def test_the_formula_engine_knows_names_iferror_and_implicit_intersection():
    book = Workbook(
        values={("S", "B6"): "SUB-DIRECTORATE:", ("S", "C6"): "x", ("S", "A1"): "Payments"},
        formulas={
            ("T", "B6"): "'S'!B6:C6",
            ("T", "A1"): 'IF(Process1="","",Process1)',
            ("T", "A2"): 'IFERROR(VLOOKUP("z",\'S\'!A1:A1,1,FALSE),"none")',
            ("T", "A3"): "Broken",
        },
        names={(None, "PROCESS1"): "'S'!$A$1", (None, "BROKEN"): "'[1]S'!#REF!"},
    )
    assert book.value("T", "B6") == "SUB-DIRECTORATE:"
    assert book.value("T", "A1") == "Payments"
    assert book.value("T", "A2") == "none"
    assert str(book.value("T", "A3")) == "#REF!"
