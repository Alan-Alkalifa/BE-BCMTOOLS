"""More than four IT systems and upstreams / downstreams a function (MoM 7 Dec): the web takes
up to 50; the workbook keeps four rows a function in Part 2a / Pt2b and the rest in its "More"
sheets, which Upload Excel reads back."""

import io

import openpyxl

from app.models.bianca import constants as c
from app.services.bianca import layout as L
from tests.bianca.test_import import client_a, fill, template, upload  # noqa: F401 (fixture)


def _six_systems(wb):
    """Function 1 with four systems in Part 2a and two more in the "More" sheet."""
    p2a = wb[L.P2A]
    p2a["O12"], p2a["P12"], p2a["Q12"], p2a["R12"] = "Legacy 2", "4", "1", "No"
    p2a["S12"], p2a["U12"] = 1, "Partial Dependency"
    p2a["O13"], p2a["P13"], p2a["Q13"], p2a["R13"] = "Legacy 3", "4", "1", "No"
    p2a["S13"], p2a["U13"] = 1, "Partial Dependency"
    more = wb[L.P2A_MORE]
    more["A4"], more["C4"], more["G4"], more["H4"], more["I4"] = (
        1, "Omni (OMNI)", "Yes", 3, "Minimal Dependency",
    )  # fmt: skip
    more["A5"], more["D5"], more["E5"], more["F5"], more["G5"], more["H5"], more["I5"] = (
        "1", "Legacy 5", "8", "2", "No", 2, "Full Dependency",
    )  # fmt: skip
    return wb


def test_the_blank_template_has_the_more_sheets_and_opens_where_it_did(client_a):  # noqa: F811
    wb = template(client_a)
    names = wb.sheetnames
    assert names[-3:] == [L.P2A_MORE, L.P2B_MORE, L.META]
    assert wb.active.title not in (L.P2A_MORE, L.P2B_MORE)
    assert [cell.value for cell in wb[L.P2A_MORE][L.MORE_HEADER_ROW]] == list(L.P2A_MORE_HEADERS)
    assert [cell.value for cell in wb[L.P2B_MORE][L.MORE_HEADER_ROW]] == list(L.P2B_MORE_HEADERS)


def test_systems_past_the_fourth_go_through_the_more_sheet_and_back(client_a):  # noqa: F811
    response = upload(client_a, _six_systems(fill(template(client_a))))
    assert response.status_code == 201, response.json
    bia = client_a.get(f"/api/bianca/assessments/{response.json['id']}").json
    systems = bia["functions"][0]["it_dependencies"]
    assert len(systems) == 6
    assert [s.get("application_name") for s in systems][-2:] == ["Omni", "Legacy 5"]

    exported = client_a.get(f"/api/bianca/assessments/{bia['id']}/export")
    assert exported.status_code == 200
    book = openpyxl.load_workbook(io.BytesIO(exported.data))
    more = book[L.P2A_MORE]
    first = L.MORE_FIRST_ROW
    assert [more[f"A{first}"].value, more[f"B{first}"].value, more[f"C{first}"].value] == [
        "1", "Payments", "Omni (OMNI)",
    ]  # fmt: skip
    assert more[f"D{first + 1}"].value == "Legacy 5"
    assert more[f"A{first + 2}"].value is None

    again = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(exported.data), "bia.xlsx")},
        content_type="multipart/form-data",
    )
    assert again.status_code == 201, again.json
    copy = client_a.get(f"/api/bianca/assessments/{again.json['id']}").json
    assert len(copy["functions"][0]["it_dependencies"]) == 6


def test_a_more_row_for_a_function_that_isnt_there_is_told(client_a):  # noqa: F811
    wb = fill(template(client_a))
    wb[L.P2A_MORE]["A4"], wb[L.P2A_MORE]["D4"] = 7, "Legacy 9"
    response = upload(client_a, wb)
    assert response.status_code == 422
    problems = response.json["problems"]
    assert any(
        p["sheet"] == L.P2A_MORE and p["cell"] == "A4" and "Function 7" in p["message"]
        for p in problems
    )


def test_the_web_takes_up_to_fifty_a_function(client_a):  # noqa: F811
    bia = upload(client_a, fill(template(client_a))).json
    fn = client_a.get(f"/api/bianca/assessments/{bia['id']}").json["functions"][0]
    other = {"is_other": True, "rto": "4", "rpo": "1", "workaround": "No"}
    fn["it_dependencies"] = [
        {**other, "application_name": f"Legacy {n}"} for n in range(c.MAX_IT_SYSTEMS)
    ]
    fn["dependencies"] = [{"up_name": f"Party {n}"} for n in range(6)]
    body = {key: fn[key] for key in ("name", "it_dependencies", "dependencies")}
    saved = client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [body]})
    assert saved.status_code == 200, saved.json
    got = saved.json["functions"][0]
    assert len(got["it_dependencies"]) == c.MAX_IT_SYSTEMS and len(got["dependencies"]) == 6

    body["it_dependencies"].append({**other, "application_name": "One too many"})
    refused = client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [body]})
    assert refused.status_code == 422
