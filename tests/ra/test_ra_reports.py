"""RA downloads: the official workbook filled with the assessment (.xlsx) and the PDF.

The API serves them for approved assessments only; the layout tests build them straight from the
service, so they can also check an assessment still in sign-off and a draft branch RA."""

import io
import warnings
import zipfile
from types import SimpleNamespace

import openpyxl
import pytest
from pypdf import PdfReader

from app.extensions import db
from app.models.ra import RaAssessment
from app.services.ra import reports
from app.services.ra.reports import excel
from app.services.reports.formula_engine import ExcelError, Workbook
from app.services.reports.xlsx_template import XlsxTemplate
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import SAMPLE, SEED, sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location
from tests.ra.test_ra_branch import branch_inputs, create_branch
from tests.ra.test_ra_signoff import BUDI, DEWI, act, as_user, assign, ho_signers

LOCATIONS = "/api/ra/locations"
SHORT_NAMES = {hazard["code"]: hazard["short_name"] for hazard in SEED["hazards"]}
CONTACTS = [
    {"kind": "floor_warden", "name": f"Warden {n}", "phone": f"0812-{n}", "group_name": f"G{n}",
     "floor": str(n)}
    for n in range(1, 8)
] + [
    {"kind": "hospital", "name": "RS Premier Bintaro", "phone": "(021) 2762 5500",
     "address": "Jl. MH Thamrin No. 1"},
    {"kind": "hospital", "name": "RS Pondok Indah", "phone": "(021) 765 7525",
     "address": "Jl. Metro Duta Kav. UE"},
    {"kind": "police", "name": "Polsek Pondok Aren", "phone": "(021) 7486 4111",
     "address": "Jl. Ceger Raya"},
    {"kind": "other", "name": "PLN", "phone": "123", "address": "Bintaro"},
]  # fmt: skip


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def load(content: bytes, data_only: bool = True):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return openpyxl.load_workbook(io.BytesIO(content), data_only=data_only)


def render(assessment_id: int, fmt: str):
    """The report as the API would send it, built at any status (the API only sends approved)."""
    assessment = db.session.get(RaAssessment, assessment_id)
    build, mimetype = {
        "xlsx": (reports.build_excel, excel.MIME_TYPE),
        "pdf": (reports.build_pdf, reports.pdf.MIME_TYPE),
    }[fmt]
    filename = reports.report_filename(reports.build_report_data(assessment), fmt)
    return SimpleNamespace(data=build(assessment), mimetype=mimetype, filename=filename)


@pytest.fixture
def griya(ra):
    """The Griya Niaga 2 sample with its profile, extra occupants (more rows than the
    template has) and the first two sign-offs approved."""
    location = create_location(ra)
    url = f"{LOCATIONS}/{location['id']}"
    occupants = SAMPLE["occupants"] + [
        {"unit_name": f"Unit {n}", "employee_count": 1, "floor": "9"} for n in range(6)
    ]
    for part, key, rows in (
        ("contacts", "contacts", CONTACTS),
        ("occupants", "occupants", occupants),
        ("recovery-team", "members", SAMPLE["recovery_team"]),
        ("call-tree", "entries", SAMPLE["call_tree"]),
    ):
        assert ra.put(f"{url}/{part}", json={key: rows}).status_code == 200
    assessment = create(ra, location_id=location["id"])
    saved = ra.put(
        f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": sample_ratings_body()}
    ).json
    assign(ra, saved, ho_signers())
    act(ra, saved, "submit")
    assert act(ra, saved, "approve", comment="Checked.").status_code == 200
    as_user(ra, RINA)
    assert act(ra, saved, "approve").status_code == 200
    as_user(ra, ALAN)
    return ra, ra.get(f"{ASSESSMENTS}/{assessment['id']}").json, occupants


# --- the formula engine on both templates ----------------------------------------------------


@pytest.mark.parametrize("kind", ["head_office", "branch"])
def test_engine_reproduces_the_template(kind):
    """Evaluated over the template's own inputs, every formula gives the value Excel saved
    (apart from the cells that read another file in the original, now this workbook)."""
    template = XlsxTemplate(excel._clean_template(kind))
    results = Workbook(template.values, template.formulas).evaluate_all()
    original = load((excel.TEMPLATES / excel.TEMPLATE_FILES[kind]).read_bytes())
    mismatches = []
    for (sheet, ref), value in results.items():
        if sheet == "RA Summary" and ref[0] in "KL":
            continue
        expected = original[sheet][ref].value
        got = str(value) if isinstance(value, ExcelError) else value
        if got in ("", None) and expected in ("", None, 0):
            continue
        if isinstance(got, float) and isinstance(expected, int | float):
            if got == expected:
                continue
        if got != expected:
            mismatches.append((sheet, ref, got, expected))
    assert mismatches == []


def test_template_is_cleaned_of_the_sample():
    data = excel._clean_template("head_office")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        workbook = archive.read("xl/workbook.xml").decode()
    assert not [n for n in names if "comment" in n.lower() or "person" in n.lower()]
    assert not [n for n in names if "externalLink" in n or "pivot" in n]
    assert "externalReferences" not in workbook and "pivotCaches" not in workbook
    # The logo stays; the signature pasted into the sample's sign-off box does not.
    assert sorted(n for n in names if n.startswith("xl/media/")) == [
        "xl/media/image1.jpeg",
        "xl/media/image3.png",
        "xl/media/image4.png",
    ]


# --- head office workbook --------------------------------------------------------------------


def test_head_office_workbook(griya):
    client, assessment, occupants = griya
    response = render(assessment["id"], "xlsx")
    assert response.mimetype == excel.MIME_TYPE
    assert response.filename == "RA_RA-2025-0001_Griya-CIMB-Niaga-2.xlsx"
    book = load(response.data)

    # RA HO Details opens first, each value in its PRD cell (label in B, value in C).
    assert book.sheetnames[:2] == ["RA HO Details", "LRP (front)"]
    assert book.active.title == "RA HO Details"
    details = book["RA HO Details"]
    cells = {ref: details[ref].value for ref in ("B4", "C4", "C5", "C6", "C7", "B16", "C17")}
    assert cells["B4"] == "Building ID" and cells["C4"].startswith("HO-")
    assert (cells["C5"], cells["C6"], cells["C7"]) == (
        "DKI Jakarta",
        "Jakarta Selatan",
        "Setiabudi",
    )
    assert (cells["B16"], cells["C17"]) == ("Reason for assessment", "10/03/2025")
    assert [details[f"B{row}"].value for row in range(19, 25)] == [
        "Email Location Incident Coordinator (LIC)",
        "Email Alternate Location Incident Commander (LICOM)",
        "Email Prepared by Location Incident Coordinator (LIC)",
        "Email Acknowledged by Unit Critical Business Function",
        "Email Reviewed by Alternate Location Incident Commander (LICOM)",
        "Email Acknowledged by Business Continuity Management Head",
    ]
    emails = [details[f"C{row}"].value for row in range(19, 25)]
    assert emails == [
        ALAN["email"],
        BUDI["email"],
        ALAN["email"],
        RINA["email"],
        BUDI["email"],
        DEWI["email"],
    ]
    # The wardens after the fifth, from row 28 (No. 6).
    assert [details[f"{col}27"].value for col in "BCDEF"] == [
        "No.",
        "Name",
        "Phone",
        "Group name",
        "Floor",
    ]
    assert (details["B28"].value, details["C28"].value, details["C29"].value) == (
        "6",
        "Warden 6",
        "Warden 7",
    )
    assert details["B32"].value == "10" and details["C30"].value is None

    front = book["LRP (front)"]
    assert front["F10"].value == SAMPLE["location"]["name"]
    # The LIC and LICOM signed as Prepared by and Reviewed by (Alan and Budi).
    assert front["F13"].value == "Alan Alkalifa HP: 0812-1111-2222"
    assert front["M13"].value == "Budi HP: 0813-3333-4444"
    box = front["F17"].value
    assert (
        "Prepared by Location Incident Coordinator (LIC)," in box
        and "Approved in BCM Tools" in box
        and "Comment: Checked." in box
    )
    assert "Name: Alan Alkalifa" in box
    assert "Approved in BCM Tools" not in front["K17"].value  # reviewed by: not yet
    assert front["D21"].value == "Floor Warden 1\nWarden 1"
    assert (front["F21"].value, front["F22"].value, front["F23"].value) == ("0812-1", "G1", 1)
    assert front["F41"].value.startswith("1. Warden 6 – HP 0812-6")  # wardens 6 and 7
    assert front["D45"].value == "Rumah Sakit\n1. RS Premier Bintaro\n2. RS Pondok Indah"
    assert front["D49"].value == "POLISI 1\nPolsek Pondok Aren"
    assert front["D53"].value == "DAMKAR 1"
    assert "Kontak lain: PLN (123, Bintaro)" in front["D57"].value

    rating = book["LRP(rating)"]
    results = {row["code"]: row["result"] for row in assessment["ratings"]}
    checked = 0
    for number in range(16, 54):
        no = rating[f"C{number}"].value
        if not isinstance(no, int):
            continue
        result = results[f"H{no:02d}"]
        assert rating[f"I{number}"].value == result["gross_probability"], number
        assert rating[f"N{number}"].value == result["gross_impact"], number
        assert rating[f"R{number}"].value == result["residual_probability"], number
        assert rating[f"W{number}"].value == result["residual_impact"], number
        checked += 1
    assert checked == 33
    assert rating["D18"].value == "Gempa Bumi" and rating["G18"].value == 3
    assert rating["G54"].value.startswith("High: N/A\n\nMedium: Gempa Bumi")

    # Heat maps: each hazard sits in its cell, in both matrices.
    for prefix, top in (("gross", 67), ("residual", 78)):
        for cell in assessment["summary"]["heat_maps"][prefix]:
            column = "HIJKL"[cell["impact"] - 1]
            text = rating[f"{column}{top + 5 - cell['probability']}"].value or ""
            for code in cell["hazards"]:
                assert SHORT_NAMES[code].split(",")[0] in text, (prefix, cell, code)

    report = [row for row in book["RA Report"].iter_rows(min_row=3, values_only=True) if any(row)]
    assert report[0] == ("Risk#", "Residual Risk", "Residual Value (by #ref)")
    assert [row[1] for row in report if row[0]][1:] == ["Low", "Medium", "High"]
    medium = [index for index, row in enumerate(report) if row[1] == "Medium"][0]
    high = [index for index, row in enumerate(report) if row[1] == "High"][0]
    assert any("Peretasan Sistem Komputer" in (row[2] or "") for row in report[medium:high])
    assert high == len(report) - 1  # no hazard has a High residual risk

    profile = book["LCP-Profil Pengguna Gedung"]
    last = 5 + len(occupants)
    assert profile[f"D{last}"].value == "Unit 5"
    assert profile[f"B{last + 1}"].value == "TOTAL"
    total = sum(unit["employee_count"] or 0 for unit in occupants)
    assert profile[f"E{last + 1}"].value == total
    formulas = load(response.data, data_only=False)
    assert formulas["LCP-Profil Pengguna Gedung"][f"E{last + 1}"].value == f"=SUM(E6:E{last})"
    strategy = book["Strategi Keberlanjutan Bisnis"]
    assert strategy["F8"].value == "4 hours" and strategy["G8"].value == "Ya"
    assert strategy[f"D{8 + len(occupants)}"].value is None  # the blank row before TOTAL
    assert strategy[f"E{9 + len(occupants)}"].value == total
    assert strategy.print_area == f"'Strategi Keberlanjutan Bisnis'!$A$1:$I${11 + len(occupants)}"

    team = list(book["LCP-Recovery Team Structure"].iter_rows(min_row=29, values_only=True))
    assert team[0][1:3] == (1, "Location Incident Commander")
    assert any(row[2] == "Damage Assessment Team (DAT):" for row in team)
    assert sum(1 for row in team if row[5]) == len(SAMPLE["recovery_team"])
    # A role with several people is written once, above them, as the workbook does.
    spapm = [row for row in team if row[5] in ("Hare Kharisna", "Amanalia")][:2]
    assert [row[2] for row in spapm] == ["SPAPM", None]
    security = next(row for row in team if row[5] == "(Sesuai Shift)")
    assert (security[2], security[8]) == ("Security", "-")
    tree = book["LCP-Call Tree"]
    assert tree["B23"].value.startswith("Level 1")
    assert tree["B26"].value == SAMPLE["call_tree"][0]["caller"]
    assert tree["B27"].value is None  # the same caller: one merged cell
    assert "B26:B" in " ".join(str(merged) for merged in tree.merged_cells.ranges)
    assert tree["C26"].value == SAMPLE["call_tree"][0]["contact_name"]
    contacts = [row[2] for row in tree.iter_rows(min_row=26, values_only=True) if row[2]]
    assert all(entry["contact_name"] in contacts for entry in SAMPLE["call_tree"])

    assert_well_formed(response.data)
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        core = archive.read("docProps/core.xml").decode()
        assert "BCM Tools" in core and "Bernard" not in core
        assert "xl/calcChain.xml" not in archive.namelist()


def assert_well_formed(content: bytes) -> None:
    """What Excel would repair: rows or cells out of order, or overlapping merged cells."""
    from lxml import etree
    from openpyxl.utils.cell import column_index_from_string, range_boundaries

    main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for name in archive.namelist():
            if not name.startswith("xl/worksheets/sheet"):
                continue
            root = etree.fromstring(archive.read(name))
            numbers = [int(row.get("r")) for row in root.iter(f"{main}row")]
            assert numbers == sorted(set(numbers)), name
            for row in root.iter(f"{main}row"):
                columns = [
                    column_index_from_string("".join(ch for ch in c.get("r") if ch.isalpha()))
                    for c in row.iter(f"{main}c")
                ]
                assert columns == sorted(set(columns)), (name, row.get("r"))
            cells: set[tuple[int, int]] = set()
            for merge in root.iter(f"{main}mergeCell"):
                c1, r1, c2, r2 = range_boundaries(merge.get("ref"))
                area = {(c, r) for c in range(c1, c2 + 1) for r in range(r1, r2 + 1)}
                assert not cells & area, (name, merge.get("ref"))
                cells |= area


def test_branch_workbook(ra):
    branch = create_branch(ra)
    url = f"{LOCATIONS}/{branch['id']}"
    ra.put(f"{url}/contacts", json={"contacts": CONTACTS[:2]})
    assessment = create(ra, location_id=branch["id"])
    ratings = [
        {"code": "H03", **branch_inputs(3, 2, 2, 3, 1, 2), "mitigation": "Jalur evakuasi"},
        {"code": "H28", **branch_inputs(2, 5, 1, 2, "N/A", 1), "mitigation": "Firewall"},
        {"code": "H06", **branch_inputs(3, 1, 1, 1, 1, 1), "action_plan": "Cek atap"},
        {"code": "H02", **branch_inputs("N/A", "N/A", "N/A", "N/A", "N/A", "N/A")},
    ]
    ra.put(f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": ratings})
    response = render(assessment["id"], "xlsx")
    assert response.filename == "RAB_RAB-2025-0001_KCP-Bogor-Pajajaran.xlsx"
    book = load(response.data)
    # RA Branch Details is the first sheet and the one that opens (as SCCA's details sheet).
    assert book.sheetnames[:3] == ["RA Branch Details", "LRP (front)", "LRP(rating)"]
    assert book.active.title == "RA Branch Details"
    details = book["RA Branch Details"]
    assert (details["B4"].value, details["C4"].value) == ("Branch ID", branch["code"])
    assert (details["B10"].value, details["B11"].value) == ("Region", "Area")
    assert [details[f"B{row}"].value for row in range(19, 24)] == [
        "Email BOSM",
        "Email NRSOH",
        "Email Prepared by BOSM",
        "Email Approved by Branch Manager (BM)",
        "Email Reviewed by NRSOH",
    ]
    assert details["B24"].value is None  # three steps on the Cabang form
    front = book["LRP (front)"]
    assert (front["F10"].value, front["F11"].value) == ("KCP Bogor Pajajaran", "Region Jabar")
    assert front["F16"].value.splitlines()[1] == "Prepared by BOSM,"
    assert front["G16"].value.splitlines()[1] == "Approved by Branch Manager (BM),"
    rating = book["LRP(rating)"]
    # Row of hazard n is 15 + n within the first category (no. in column D).
    assert rating["D18"].value == 3 and rating["F18"].value
    assert (rating["J18"].value, rating["O18"].value) == (3, 3)
    assert (rating["R18"].value, rating["S18"].value) == ("3,3", "Medium")
    assert (rating["R21"].value, rating["S21"].value) == ("3,1", "Medium")
    assert rating["Q21"].value == "Cek atap"
    assert rating["P17"].value is None  # the template's "Contoh:" example is not kept
    assert rating["S17"].value == "-"  # not applicable
    assert rating["S47"].value == "High" and rating["R47"].value == "5,2"  # H28
    assert rating["H54"].value == (
        "RISK SUMMARY:\n\nHigh: Hacker\n\nMedium: Gempabumi, Cuaca Ekstream\n\nLow: N/A"
    )
    # The residual heat map (probability 5-1 on rows 67-71, impact 1-5 in columns I-M).
    assert (rating["J67"].value, rating["K69"].value, rating["I69"].value) == (
        "Hacker",
        "Gempabumi",
        "Cuaca Ekstream",
    )
    assert_well_formed(response.data)
    summary = book["Summary"]
    assert summary["A2"].value == "Risk Assessment Cabang KCP Bogor Pajajaran"
    assert summary["E7"].value == "Medium"  # Gempa Bumi


def test_pdf_report(griya):
    client, assessment, _occupants = griya
    response = render(assessment["id"], "pdf")
    assert response.mimetype == "application/pdf"
    assert response.filename == "RA_RA-2025-0001_Griya-CIMB-Niaga-2.pdf"
    reader = PdfReader(io.BytesIO(response.data))
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert len(reader.pages) >= 6
    for expected in (
        "Risk Assessment (RA)/Location Risk Profile (LRP) Scorecard",
        "IN APPROVAL - not yet approved by every signer",
        "Griya CIMB Niaga 2",
        "Section D : Kuesioner Risk Assessment Location",
        "GROSS RISK ASSESSMENT MATRIX",
        "RESIDUAL RISK ASSESSMENT MATRIX",
        "Section C: Profil Unit Kerja Pengguna Gedung",
        "Section E: Call Tree",
        "Sign-off history",
        "Peretasan Sistem Komputer",
    ):
        assert expected in text, expected


def test_branch_pdf(ra):
    branch = create_branch(ra)
    assessment = create(ra, location_id=branch["id"])
    reader = PdfReader(io.BytesIO(render(assessment["id"], "pdf").data))
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "Nama Region Cabang" in text and "Region Jabar" in text
    assert "RESIDUAL RISK ASSESSMENT MATRIX" in text and "GROSS RISK ASSESSMENT MATRIX" not in text
    assert "DRAFT" in text


def test_report_access(app, griya):
    """Downloads are for approved RAs only, for anyone with ra.access."""
    ra, assessment, _occupants = griya
    url = f"{ASSESSMENTS}/{assessment['id']}/report"
    assert ra.get(f"{url}.docx").status_code == 404
    assert ra.get(f"{ASSESSMENTS}/999/report.pdf").status_code == 404
    # In sign-off (two of four approved): refused, in both formats.
    for fmt in ("pdf", "xlsx"):
        refused = ra.get(f"{url}.{fmt}")
        assert refused.status_code == 409
        assert "approved" in refused.json["message"]

    for person in (BUDI, DEWI):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    sign_in(ra, DEWI, roles=("viewer",))  # ra.access only
    for fmt, mimetype in (("xlsx", excel.MIME_TYPE), ("pdf", reports.pdf.MIME_TYPE)):
        response = ra.get(f"{url}.{fmt}")
        assert response.status_code == 200, response.data[:300]
        assert response.mimetype == mimetype
        disposition = response.headers["Content-Disposition"]
        assert f"RA_RA-2025-0001_Griya-CIMB-Niaga-2.{fmt}" in disposition
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(response.data)).pages)
    assert "not yet approved" not in text
    assert app.test_client().get(f"{url}.pdf").status_code == 401


def test_approved_ra_keeps_the_profile_of_its_final_approval(griya):
    """The PDF and Excel of an approved RA show the contacts, occupants, recovery team and call
    tree as they were at the final approval, even after the building's profile is edited.
    Back in draft, the RA shows the building's current profile again."""
    from tests.ra.test_ra_signoff import ADMIN

    ra, assessment, occupants = griya
    for person in (BUDI, DEWI):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    as_user(ra, ALAN)
    record = db.session.get(RaAssessment, assessment["id"])
    assert record.status == "approved"
    kept = record.profile_snapshot
    assert sorted(row["name"] for row in kept["contacts"]) == sorted(c["name"] for c in CONTACTS)
    assert len(kept["occupants"]) == len(occupants)
    assert len(kept["call_tree"]) == len(SAMPLE["call_tree"])

    # The building's profile changes after the approval.
    url = f"{LOCATIONS}/{assessment['location']['id']}"
    new_contacts = [
        {
            "kind": "floor_warden",
            "name": "Warden Baru",
            "phone": "0813",
            "group_name": "G",
            "floor": "1",
        }
    ]
    new_tree = [
        {
            "level": 1,
            "caller": "BCM",
            "contact_name": "Kontak Baru",
            "division": "BCM",
            "mobile": "0814",
        }
    ]
    assert ra.put(f"{url}/contacts", json={"contacts": new_contacts}).status_code == 200
    assert ra.put(f"{url}/call-tree", json={"entries": new_tree}).status_code == 200

    data = reports.build_report_data(db.session.get(RaAssessment, assessment["id"]))
    assert sorted(c.name for c in data.contacts) == sorted(row["name"] for row in CONTACTS)
    assert [e.contact_name for e in data.call_tree] == [
        row["contact_name"] for row in SAMPLE["call_tree"]
    ]
    assert len(data.occupants) == len(occupants)
    assert data.profile_as_of is not None
    text = "\n".join(
        page.extract_text()
        for page in PdfReader(io.BytesIO(render(assessment["id"], "pdf").data)).pages
    )
    assert "As at the final approval on" in text
    assert "Warden 1" in text and "Warden Baru" not in text
    tree = load(render(assessment["id"], "xlsx").data)["LCP-Call Tree"]
    names = [row[2] for row in tree.iter_rows(min_row=26, values_only=True) if row[2]]
    assert "Kontak Baru" not in names
    assert SAMPLE["call_tree"][0]["contact_name"] in names

    # Reopened: the snapshot goes; the RA shows the building's profile as it is now.
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assert act(admin, assessment, "return", comment="Building renovated.").status_code == 200
    record = db.session.get(RaAssessment, assessment["id"])
    assert record.profile_snapshot is None
    data = reports.build_report_data(record)
    assert [c.name for c in data.contacts] == ["Warden Baru"]
    assert data.profile_as_of is None
