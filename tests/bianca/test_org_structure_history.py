"""Every organisation structure a BIA had is kept, for audit (MoM 9 Dec): replacing or removing
it keeps the file, its history says who did what and when, each version downloads, and the
Audit Trail and the PDF report list them."""

import io

from pypdf import PdfReader

from app.extensions import db
from app.models import AuditEvent, BiancaAttachment
from tests.bianca import test_import as workbook

client_a = workbook.client_a
PDF = b"%PDF-1.4 first"
PNG = b"\x89PNG\r\n\x1a\n" + b"second"


def _post(client, url, data, name):
    response = client.post(url, data={"file": (io.BytesIO(data), name)})
    assert response.status_code == 200, response.json
    return response.json


def test_replaced_and_removed_files_stay_with_their_history(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}/org-structure"
    _post(client_a, url, PDF, "Org 2025.pdf")
    body = _post(client_a, url, PNG, "Org 2026.png")

    assert body["org_structure"]["filename"] == "Org 2026.png"
    newest, first = body["org_structure_versions"]
    assert (newest["version"], newest["filename"], newest["current"]) == (2, "Org 2026.png", True)
    assert (first["version"], first["filename"], first["current"]) == (1, "Org 2025.pdf", False)
    assert first["superseded"] == "replaced" and first["superseded_by"] and first["superseded_at"]
    assert client_a.get(first["url"]).data == PDF
    assert client_a.get(url).data == PNG  # the current one, as before

    # Removed: no current one (the BIA asks for it again), both files kept.
    removed = client_a.delete(url).json
    assert removed["org_structure"] is None
    assert [v["superseded"] for v in removed["org_structure_versions"]] == ["removed", "replaced"]
    assert client_a.get(url).status_code == 404
    assert client_a.get(removed["org_structure_versions"][0]["url"]).data == PNG
    assert db.session.scalar(db.select(db.func.count()).select_from(BiancaAttachment)) == 2
    problems = client_a.get(f"/api/bianca/assessments/{bia['id']}").json["problems"]
    assert any("organisation structure" in p.lower() for p in problems)

    # The Audit Trail has each step, with the file it was about.
    events = db.session.scalars(
        db.select(AuditEvent)
        .where(AuditEvent.event.in_(("bianca.attached", "bianca.detached")))
        .order_by(AuditEvent.id)
    ).all()
    assert [(e.event, e.detail.get("filename"), e.detail.get("replaced")) for e in events] == [
        ("bianca.attached", "Org 2025.pdf", None),
        ("bianca.attached", "Org 2026.png", "Org 2025.pdf"),
        ("bianca.detached", "Org 2026.png", None),
    ]

    # Another BIA's file isn't reachable through this one.
    assert client_a.get(f"{url}/999999").status_code == 404


def test_the_report_lists_every_version(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}/org-structure"
    _post(client_a, url, PDF, "Org 2025.pdf")
    _post(client_a, url, PNG, "Org 2026.png")
    report = client_a.get(f"/api/bianca/assessments/{bia['id']}/report.pdf")
    assert report.status_code == 200
    text = " ".join(page.extract_text() for page in PdfReader(io.BytesIO(report.data)).pages)
    assert "Organisation structure history" in text
    assert "Org 2025.pdf" in text and "Replaced by" in text and "Current" in text
