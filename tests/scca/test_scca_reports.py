import io
import random
import zipfile

import openpyxl
import pytest
from pypdf import PdfReader

from app.services.reports.formula_engine import Workbook
from app.services.scca.calculator import calculate
from app.services.scca.reports.excel import load_template
from tests.scca.scca_seed import (
    SAMPLE_APPLICATION,
    SAMPLE_INTERDEPENDENCIES,
    SAMPLE_RATINGS,
    SAMPLE_RECOVERY,
    SEED,
    config_from_seed,
    create_signers,
)

CONFIG = config_from_seed()
LABELS = {o["rating"]: o["label"] for q in SEED["questions"] for o in q["options"]}
RATING_ROWS = {
    "C1": 12, "C2": 13, "C3": 14, "C4": 15, "C5": 16,
    "I1": 20, "I2": 21, "I3": 22, "I4": 23, "I5": 24,
    "A1": 28, "A2": 29, "A3": 30, "A4": 31,
    "P1": 36, "P2": 37, "P3": 38, "P4": 39,
}  # fmt: skip


def create_sample(client, **fields) -> int:
    from tests.scca.scca_seed import configure_cimbn_standard, finalise_linked
    from tests.scca.test_scca_approval import it_support_id

    finalise_linked()
    configure_cimbn_standard()

    answers = [
        {"code": code, "rating": rating, "justification": f"Because {code}"}
        for code, rating in SAMPLE_RATINGS.items()
    ]
    response = client.post(
        "/api/scca/assessments",
        json={
            **SAMPLE_APPLICATION,
            "answers": answers,
            "interdependencies": SAMPLE_INTERDEPENDENCIES,
            "contributor_id": it_support_id(),
        },
    )
    assert response.status_code == 201, response.json
    assessment_id = response.json["id"]
    response = client.put(
        f"/api/scca/assessments/{assessment_id}",
        json={
            "recovery_values": SAMPLE_RECOVERY,
            "signoffs": create_signers(),
            "justification": "Platform komunikasi terintegrasi.",
            **fields,
        },
    )
    assert response.status_code == 200, response.json
    return assessment_id


def finalise(assessment_id: int) -> None:
    """Reports are only for final assessments; skip the 9 approvals in these layout tests."""
    from app.extensions import db
    from app.models import SccaAssessment

    db.session.get(SccaAssessment, assessment_id).status = "final"
    db.session.commit()


def download(client, assessment_id: int, fmt: str):
    finalise(assessment_id)
    response = client.get(f"/api/scca/assessments/{assessment_id}/report.{fmt}")
    assert response.status_code == 200, response.data[:200]
    return response


# --- formula engine ------------------------------------------------------------------------


def test_engine_reproduces_every_cached_value_in_the_workbook():
    template = load_template()
    results = Workbook(template.values, template.formulas).evaluate_all()
    cached = openpyxl.load_workbook(io.BytesIO(template.data), data_only=True)
    assert len(results) == 162
    for (sheet, ref), value in results.items():
        expected = cached[sheet][ref].value
        if isinstance(expected, int | float) and not isinstance(expected, bool):
            assert value == pytest.approx(expected, abs=1e-12), (sheet, ref)
        else:
            assert (expected or "") == (value or ""), (sheet, ref)


def test_workbook_formulas_agree_with_the_calculator():
    """The Computation sheet and the API calculator give the same answer for any ratings."""
    template = load_template()
    rng = random.Random(42)  # noqa: S311 (test data, not security)
    allowed = {q["code"]: [o["rating"] for o in q["options"]] for q in SEED["questions"]}
    for _ in range(150):
        ratings = {code: rng.choice(options) for code, options in allowed.items()}
        values = dict(template.values)
        for code, rating in ratings.items():
            values[("SCC_Rating", f"E{RATING_ROWS[code]}")] = LABELS[rating]
        book = Workbook(values, template.formulas)
        result = calculate(CONFIG, ratings)
        assert book.value("Computation", "C20") == pytest.approx(
            float(result.confidentiality_score)
        )
        assert book.value("Computation", "D24") == pytest.approx(float(result.cia_score))
        assert book.value("Computation", "J24") == f"{result.cia_level}-CIA"
        assert book.value("Computation", "D37") == pytest.approx(float(result.poloss_score))
        assert book.value("Computation", "G36") == f"{result.poloss_level}-PoLoss"
        assert book.value("Computation", "B43") == result.category


# --- Excel export --------------------------------------------------------------------------


def test_excel_report_fills_the_workbook(signed_in):
    assessment_id = create_sample(signed_in)
    response = download(signed_in, assessment_id, "xlsx")
    assert response.mimetype == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    disposition = response.headers["Content-Disposition"]
    assert "attachment" in disposition
    assert "SCCA_SCCA-2026-0001_New-CC-Omni-Channel.xlsx" in disposition

    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = set(archive.namelist())
    assert {f"xl/charts/chart{i}.xml" for i in range(1, 6)} <= names
    assert "xl/calcChain.xml" not in names

    book = openpyxl.load_workbook(io.BytesIO(response.data), data_only=True)
    rating = book["SCC_Rating"]
    assert rating["C1"].value == "New CC Omni Channel"
    assert rating["C3"].value.date().isoformat() == "2026-09-16"
    assert rating["C7"].value == "Alan Alkalifa"
    assert rating["E12"].value == "5.Critical"
    assert rating["M12"].value == 5
    assert rating["F12"].value == "Because C1"
    assert rating["E38"].value == "2.Low"

    computation = book["Computation"]
    assert computation["C20"].value == pytest.approx(0.88)
    assert computation["D24"].value == pytest.approx(0.84)
    assert computation["J24"].value == "5-CIA"
    assert computation["D37"].value == pytest.approx(0.7)
    assert computation["G36"].value == "4-PoLoss"
    assert computation["B43"].value == "Critical"

    result = book["SCC_Result"]
    assert result["G23"].value == "Critical"
    assert result["D24"].value == "New CC Omni Channel"
    assert result["O21"].value == pytest.approx(0.995)
    assert result["P21"].value == "2 hours"
    assert result["P23"].value == 1
    assert result["N29"].value == "SaaS"
    assert result["M31"].value == "00.00-24.00"
    assert result["N37"].value == "50% - 50%"
    assert result["Q37"].value == "Warm DR"
    assert result["E42"].value == "Name: Kurniawati"
    assert result["L44"].value == "Designation: OTAA Management Office Head"
    assert result["L53"].value == "Sub Dir/ Dir: "
    assert result["H24"].value is None

    a3 = book["A3 Interdependency"]
    assert a3["B9"].value == "OCTO App (CTC, KYC Online, Livechat)"
    assert a3["D10"].value == "12 hours"
    assert a3["F9"].value == 1
    assert a3["B11"].value is None
    assert a3["B60"].value == "CIMB One (CIMBONE)"  # the linked application's code
    assert a3["B62"].value is None  # sample rows from the template are cleared
    assert "RTO 6 h" in a3["J60"].value

    # What the form has no cell for goes on the first working sheet; never the review notes.
    assert book.sheetnames.index("SCCA details") == book.sheetnames.index("SCC_Rating") - 1
    details = {row[0]: row[1] for row in book["SCCA details"].iter_rows(values_only=True) if row[0]}
    assert details["SCCA ref. no."] == "SCCA-2026-0001"
    assert details["Application code"] == "CCOMNI"
    assert details["Contributor (IT support)"] == "IT Application - Ika IT Support"
    assert "Reviewed by BCM Reviewer" in details
    lines = [row[1] for row in book["SCCA details"].iter_rows(values_only=True) if not row[0]]
    assert any(line and line.startswith("Interdependencies: CIMB One") for line in lines)


def test_excel_report_ticks_the_downgrade(signed_in):
    assessment_id = create_sample(
        signed_in,
        override_type="downgrade",
        override_category="Very Important",
        cim_ref_no="CIM-2026-001",
    )
    response = download(signed_in, assessment_id, "xlsx")
    book = openpyxl.load_workbook(io.BytesIO(response.data), data_only=True)
    assert book["MY EAS Guideline"]["B33"].value is True
    assert book["MY EAS Guideline"]["B34"].value == "Very Important"
    assert book["SCC_Result"]["H24"].value == "Very Important"
    assert book["SCC_Result"]["J25"].value == "CIM-2026-001"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        vml = archive.read("xl/drawings/vmlDrawing1.vml").decode()
        assert vml.count("<x:Checked>1</x:Checked>") == 1
        assert 'checked="Checked"' in archive.read("xl/ctrlProps/ctrlProp2.xml").decode()


def test_excel_report_of_an_incomplete_assessment(signed_in):
    response = signed_in.post(
        "/api/scca/assessments",
        json={**SAMPLE_APPLICATION, "answers": [{"code": "C1", "rating": 3}]},
    )
    assessment_id = response.json["id"]
    book = openpyxl.load_workbook(
        io.BytesIO(download(signed_in, assessment_id, "xlsx").data), data_only=True
    )
    assert book["SCC_Rating"]["E12"].value == "3.Medium"
    assert book["SCC_Rating"]["E13"].value == "<Please select>"
    assert book["Computation"]["B43"].value == "#VALUE!"


# --- PDF export ----------------------------------------------------------------------------


def test_pdf_report(signed_in):
    assessment_id = create_sample(signed_in)
    response = download(signed_in, assessment_id, "pdf")
    assert response.mimetype == "application/pdf"
    assert response.data.startswith(b"%PDF")
    assert "SCCA_SCCA-2026-0001_New-CC-Omni-Channel.pdf" in response.headers["Content-Disposition"]

    reader = PdfReader(io.BytesIO(response.data))
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "CONFIDENTIALITY RATING" in text
    assert "A3 - Keterkaitan Aplikasi" in text
    assert "System Criticality Category (SCC)" in text
    assert "5-CIA" in text and "4-PoLoss" in text
    assert "Critical" in text
    assert "Kurniawati" in text
    last = reader.pages[-1].extract_text()
    assert f"Page {len(reader.pages)} of {len(reader.pages)}" in last


def test_reports_only_for_final_assessments(signed_in):
    assessment_id = create_sample(signed_in)
    for fmt in ("pdf", "xlsx"):
        response = signed_in.get(f"/api/scca/assessments/{assessment_id}/report.{fmt}")
        assert response.status_code == 409
        assert "once all sign-off steps have approved" in response.json["message"]


def test_report_format_and_login(client, signed_in):
    assessment_id = create_sample(signed_in)
    finalise(assessment_id)
    assert signed_in.get(f"/api/scca/assessments/{assessment_id}/report.docx").status_code == 404
    assert signed_in.get("/api/scca/assessments/999/report.pdf").status_code == 404
    with signed_in.session_transaction() as session:
        session.clear()
    assert signed_in.get(f"/api/scca/assessments/{assessment_id}/report.pdf").status_code == 401
