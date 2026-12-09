"""BCP > Manage: the BCP document as Word (the bank's template ver.23 filled in) and as PDF
(decided 8 Dec 2026): the Word for a final BCP only, the PDF at any time with a DRAFT mark."""

import io
import zipfile
from datetime import datetime

import pytest

from app.extensions import db
from app.models import AuditEvent, BcpPlan
from app.services.bcp import config as bcp_config
from app.services.bcp import document, document_docx
from app.services.bcp.docx_package import Docx
from tests.bcp.factories import application, complete_template, make_final_bia
from tests.conftest import ALAN, sign_in

BASE = "/api/bcp/plans"


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    sibs = application("SIBS", "SIBS Core Banking", "2-6 hrs")
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", (sibs,)),))
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, complete_template(client, created.json)


def _finalise(plan_id: int) -> None:
    row = db.session.get(BcpPlan, plan_id)
    row.status = "final"
    row.finalised_at = datetime(2026, 12, 8, 3, 0)
    db.session.commit()


def _word_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_a_draft_bcp_downloads_as_a_pdf_marked_draft(plan):
    client, body = plan
    response = client.get(f"{BASE}/{body['id']}/document.pdf")
    assert response.status_code == 200
    assert response.content_type == "application/pdf"
    assert response.data.startswith(b"%PDF")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "DRAFT.pdf" in response.headers["Content-Disposition"]
    event = db.session.scalar(db.select(AuditEvent).where(AuditEvent.event == "bcp.exported"))
    assert event is not None and event.detail["format"] == "pdf"


def test_the_word_waits_until_the_bcp_is_final(plan):
    client, body = plan
    response = client.get(f"{BASE}/{body['id']}/document.docx")
    assert response.status_code == 409
    assert "final" in response.json["message"]


def test_a_final_bcp_fills_the_banks_word_template(plan):
    client, body = plan
    _finalise(body["id"])
    response = client.get(f"{BASE}/{body['id']}/document.docx")
    assert response.status_code == 200
    assert response.content_type.startswith("application/vnd.openxmlformats")
    assert "DRAFT" not in response.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = set(archive.namelist())
        text = archive.read("word/document.xml").decode("utf-8")
        assert "word/comments.xml" not in names
        assert any(name.startswith("word/media/bcp_") for name in names)
    assert "Trade Operations" in text
    assert "Kliring" in text and "SIBS Core Banking" in text
    assert "Graha CIMB Niaga" in text and "Griya Niaga 2" in text
    assert "Direktur Unit" in text
    for placeholder in document.UNIT_PLACEHOLDERS:
        assert placeholder.replace("<", "&lt;").replace(">", "&gt;") not in text
    assert "DIBAWAH INI ADALAH CONTOH" not in text


def test_the_document_needs_the_download_permission(plan):
    client, body = plan
    sign_in(client, ALAN, roles=("viewer",))
    assert client.get(f"{BASE}/{body['id']}/document.pdf").status_code == 403


def test_the_word_writer_checks_the_template_it_fills(plan):
    """A template whose parts moved fails loudly instead of printing data in the wrong place."""
    _client, body = plan
    doc = document.build(db.session.get(BcpPlan, body["id"]))
    assert "Kliring" in _word_text(document_docx.render(doc))
    elements = Docx(document_docx.TEMPLATE.read_bytes()).children()
    assert document_docx._at(elements, 5, "BUSINESS CONTINUITY PLAN") is elements[5]
    with pytest.raises(LookupError):
        document_docx._at(elements, 5, "LAMPIRAN 1")


def test_the_file_name_names_the_bcp_and_marks_a_draft(plan):
    _client, body = plan
    doc = document.build(db.session.get(BcpPlan, body["id"]))
    assert document.filename(doc, "pdf") == f"{body['ref_no']} v1.0 Trade Operations DRAFT.pdf"
