"""The SCCA Excel template and export built from the configuration version (PRD "SCCA Excel
template and export from SCCA configuration", 10 Dec 2026): lists, questions, formula,
standards and steps of the version, protection, the Versions tab download, and the upload
rules D1 / D2."""

import io
import random

import openpyxl
import pytest

from app.extensions import db
from app.models import AuditEvent, SccaAssessment
from app.services.reports.formula_engine import Workbook
from app.services.reports.xlsx_template import XlsxTemplate
from app.services.scca import imports, reports
from app.services.scca.calculator import calculate
from app.services.scca.formula import active_version, load_config, version_by_code
from app.services.scca.reports import layout
from tests.conftest import ALAN, sign_in
from tests.scca.test_scca_config import BASE, publish, start_draft, steps_payload
from tests.scca.test_scca_import import PREVIEW, edit, post
from tests.scca.test_scca_reports import RATING_ROWS, create_sample, finalise


def book_of(data: bytes):
    return openpyxl.load_workbook(io.BytesIO(data))


def lists_column(book, name: str) -> list:
    sheet = book[layout.LISTS]
    header = [cell.value for cell in sheet[1]]
    column = header.index(name) + 1
    values = []
    for row in range(2, sheet.max_row + 1):
        value = sheet.cell(row, column).value
        if value is None:
            break
        values.append(value)
    return values


def validation_of(sheet, ref: str) -> str | None:
    for item in sheet.data_validations.dataValidation:
        if ref in item.sqref:
            return item.formula1
    return None


def check_parity(version, rounds: int = 150, seed: int = 7) -> None:
    """Ratings typed into the template give the scores, levels and category of the API
    calculator for that version (the engine evaluates the workbook's own formulas)."""
    template = XlsxTemplate(imports.build_template(version))
    config = load_config(version)
    labels = {q.code: {o.rating: o.label for o in q.options} for q in version.questions}
    rng = random.Random(seed)  # noqa: S311 (test data)
    for _ in range(rounds):
        ratings = {code: rng.choice(sorted(options)) for code, options in labels.items()}
        values = dict(template.values)
        for code, rating in ratings.items():
            values[("SCC_Rating", f"E{RATING_ROWS[code]}")] = labels[code][rating]
        book = Workbook(values, template.formulas, template.names)
        result = calculate(config, ratings)
        assert book.value("Computation", "C20") == pytest.approx(
            float(result.confidentiality_score), abs=1e-4
        )
        assert book.value("Computation", "C21") == pytest.approx(
            float(result.integrity_score), abs=1e-4
        )
        assert book.value("Computation", "D24") == pytest.approx(float(result.cia_score), abs=1e-4)
        assert book.value("Computation", "J24") == f"{result.cia_level}-CIA"
        assert book.value("Computation", "D37") == pytest.approx(
            float(result.poloss_score), abs=1e-4
        )
        assert book.value("Computation", "G36") == f"{result.poloss_level}-PoLoss"
        assert book.value("Computation", "B43") == result.category


def change_formula(client) -> None:
    """A draft whose weights, trigger sets, thresholds and matrix differ from V4.2."""
    draft = client.get(f"{BASE}/V4.3").json
    weights = [dict(w) for w in draft["weights"] if not w["scope"].startswith("I")]
    weights = [w for w in weights if not (w["scope"] == "C:TYPE0")]
    for code, weight in zip(("C1", "C2", "C3", "C4", "C5"), (0.3, 0.3, 0.2, 0.1, 0.1), strict=True):
        weights.append({"scope": "C:TYPE0", "key": code, "weight": weight})
    for code in ("I1", "I2", "I3", "I4", "I5"):
        weights.append({"scope": "I:TYPE0", "key": code, "weight": 0.2})
        weights.append({"scope": "I:I2=5", "key": code, "weight": 0.6 if code == "I2" else 0.1})
    thresholds = [dict(t) for t in draft["thresholds"]]
    for t in thresholds:
        if t["kind"] == "CIA" and t["level"] == 4:
            t["min_score"] = 0.65
    matrix = [dict(m) for m in draft["matrix"]]
    for m in matrix:
        if (m["cia_level"], m["poloss_level"]) == (3, 3):
            m["category"] = "Very Important"
    response = client.put(
        f"{BASE}/V4.3/formula",
        json={"weights": weights, "thresholds": thresholds, "matrix": matrix},
    )
    assert response.status_code == 200, response.json


# --- the template of the active version ------------------------------------------------------


def test_the_template_carries_the_version_and_is_protected(signed_in):
    version = active_version()
    book = book_of(imports.version_template(version))
    assert book[layout.LISTS].sheet_state == "veryHidden"
    assert book[layout.META].sheet_state == "veryHidden"
    assert book.sheetnames[-3:] == [layout.LISTS, layout.META, layout.CONFIGURATION]
    assert book.security.lockStructure
    meta = layout.read_meta(book)
    assert (meta["version"], meta["status"], meta["kind"]) == ("V4.2", "active", "template")
    assert meta["config_hash"]

    rating = book["SCC_Rating"]
    assert rating.protection.sheet
    assert rating["E12"].protection.locked is False  # rating
    assert rating["F12"].protection.locked is False  # justification
    assert rating["C12"].protection.locked is True  # the question
    assert book["A3 Interdependency"]["B9"].protection.locked is False
    assert book["SCC_Result"]["O35"].protection.locked is True  # CIMBN standard
    assert book["SCC_Result"]["P21"].protection.locked is False  # IT committed RTO

    # Drop-downs come from the version's lists on the Lists sheet.
    assert validation_of(rating, "E12").startswith(f"{layout.LISTS}!")
    assert lists_column(book, "rating_C1") == [
        "<Please select>",
        "5.Critical",
        "3.Medium",
        "1.Insignificant",
    ]
    assert lists_column(book, "deployment_model") == ["On Premises", "SaaS", "PaaS", "IaaS"]
    assert validation_of(book["SCC_Result"], "N29").startswith(f"{layout.LISTS}!")

    # Every versioned setting is listed; live ones are not.
    texts = [c.value for row in book[layout.CONFIGURATION].iter_rows() for c in row if c.value]
    assert "Choice lists" in texts and "Recovery standards (CIMBN)" in texts
    assert "C:C1=5" in texts and "Renewal period (months)" in texts


def test_a_published_template_is_built_once_and_reused(signed_in, app, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "SCCA_TEMPLATE_CACHE", str(tmp_path))
    version = active_version()
    first = imports.version_template(version)
    cached = list(tmp_path.iterdir())
    assert len(cached) == 1 and cached[0].name.startswith("V4.2-")
    assert imports.version_template(version) == first

    # A draft is built on every download, never cached.
    start_draft(signed_in)
    imports.version_template(version_by_code("V4.3"))
    assert len(list(tmp_path.iterdir())) == 1


def test_template_scores_match_the_calculator_for_v4_2(signed_in):
    check_parity(active_version())


# --- a draft -----------------------------------------------------------------------------------


def test_a_changed_formula_follows_into_the_template(signed_in):
    start_draft(signed_in)
    change_formula(signed_in)
    draft = version_by_code("V4.3")
    check_parity(draft)

    book = book_of(imports.build_template(draft))
    assert book["Formula"]["D4"].value == pytest.approx(0.3)  # C1 in C:TYPE0
    assert book["Formula"]["E27"].value == pytest.approx(0.65)  # CIA level 4
    assert book["Formula"]["F46"].value == "Very Important"  # 3-PoLoss, 3-CIA
    # The new I2 trigger set is scored: I2 (row 21) rated at the top switches the weights.
    assert book["Computation"]["C21"].value.startswith("=IF(SCC_Rating!$M$21=")
    assert "4-CIA\n( 65 - 80 % )" == book["SCC_Result"]["H34"].value


def test_the_draft_template_shows_its_lists_questions_and_steps(signed_in):
    draft = start_draft(signed_in)
    items = [dict(item) for item in draft["lists"]["deployment_model"]]
    items.append({"code": "Hybrid", "label": "Hybrid cloud", "report_text": "Hybrid", "attrs": {}})
    items.insert(0, items.pop(2))  # PaaS first
    assert (
        signed_in.put(f"{BASE}/V4.3/lists/deployment_model", json={"items": items}).status_code
        == 200
    )
    questions = [
        {key: q[key] for key in ("code", "component", "label", "question", "options")}
        for q in draft["questions"]
    ]
    questions[0]["question"] = "Seberapa rahasia data nasabah yang diproses?"
    questions[0]["options"][0]["guidance"] = "Data nasabah sangat rahasia."
    assert signed_in.put(f"{BASE}/V4.3/questions", json={"questions": questions}).status_code == 200
    steps = steps_payload(draft, it_support_pic={"title": "Assessed by IT Support Lead"})
    assert signed_in.put(f"{BASE}/V4.3/steps", json={"steps": steps}).status_code == 200

    response = signed_in.get(f"{BASE}/V4.3/template.xlsx")
    assert response.status_code == 200
    assert "SCCA_Template_V4.3_DRAFT_" in response.headers["Content-Disposition"]
    book = book_of(response.data)
    assert lists_column(book, "deployment_model") == [
        "PaaS",
        "On Premises",
        "SaaS",
        "IaaS",
        "Hybrid",
    ]
    assert book["SCC_Rating"]["C12"].value.startswith("Seberapa rahasia")
    guide_column = layout.GUIDE_COLUMNS[draft["questions"][0]["options"][0]["rating"]]
    assert book["SCC_Rating"][f"{guide_column}12"].value == "Data nasabah sangat rahasia."
    assert book["SCC_Result"]["G39"].value == "Assessed by IT Support Lead"  # box 2
    assert layout.read_meta(book)["status"] == "draft"
    assert book["SCCA details"]["A2"].value == "DRAFT – not for upload"
    assert book["SCC_Rating"].sheet_properties.tabColor.rgb == "FFC00000"

    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="scca.config_template_downloaded")
    ).one()
    assert event.detail == {"version": "V4.3", "status": "draft"}

    # D1: a draft's template is never uploaded.
    refused = post(signed_in, PREVIEW, response.data)
    assert refused.status_code == 422
    assert "draft V4.3" in refused.json["details"]["file"]


def test_every_version_can_be_downloaded_but_only_with_config_view(signed_in, client):
    sign_in(client, ALAN, roles=["bcm_admin"])
    response = client.get(f"{BASE}/V4.2/template.xlsx")
    assert response.status_code == 200
    assert "SCCA_Template_V4.2_" in response.headers["Content-Disposition"]
    assert "DRAFT" not in response.headers["Content-Disposition"]
    sign_in(client, ALAN, roles=["bcm_user"])
    assert client.get(f"{BASE}/V4.2/template.xlsx").status_code == 403
    assert client.get(f"{BASE}/V9.9/template.xlsx").status_code in (403, 404)


# --- the export and the upload rules ---------------------------------------------------------


def test_an_export_keeps_the_version_of_its_scca(signed_in):
    assessment_id = create_sample(signed_in)
    start_draft(signed_in)
    change_formula(signed_in)
    publish(signed_in, "V4.3")
    sign_in(signed_in, ALAN)
    finalise(assessment_id)
    data = reports.build_excel(db.session.get(SccaAssessment, assessment_id))
    book = book_of(data)
    meta = layout.read_meta(book)
    assert (meta["version"], meta["kind"]) == ("V4.2", "export")
    assert book["Formula"]["D4"].value == pytest.approx(0.2)  # V4.2's weight, not V4.3's

    # The template for a new SCCA is V4.3 at once.
    template = book_of(signed_in.get("/api/scca/imports/template").data)
    assert layout.read_meta(template)["version"] == "V4.3"
    # D2: another version's workbook is refused, naming both.
    refused = post(signed_in, PREVIEW, data)
    assert refused.status_code == 422
    assert "V4.2" in refused.json["details"]["file"] and "V4.3" in refused.json["details"]["file"]


def test_a_workbook_without_meta_is_refused_on_upload_but_read_by_migration(signed_in):
    version = active_version()
    data = edit(imports.build_template(version), drop=(layout.META,))
    refused = post(signed_in, PREVIEW, data)
    assert refused.status_code == 422
    assert "made before" in refused.json["details"]["file"]
    parsed = imports.read_workbook(data, version)
    assert parsed.meta is None and parsed.layout_ok
