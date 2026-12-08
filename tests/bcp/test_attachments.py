"""BCP > Manage: the optional BCP appendix (Word or PDF, one per BCP)."""

import io
import zipfile

import pytest

from app.extensions import db
from app.models import BcpAttachment
from app.services.bcp import attachments
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, sign_in

BASE = "/api/bcp/plans"


def docx() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user)
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, created.json


def upload(client, plan_id, data, name):
    return client.post(
        f"{BASE}/{plan_id}/attachment",
        data={"file": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
    )


def test_attachment_upload_replace_download_remove(plan):
    client, body = plan
    first = upload(client, body["id"], docx(), "Lampiran BCP.docx")
    assert first.status_code == 200, first.json
    assert first.json["attachment"]["filename"] == "Lampiran BCP.docx"
    assert first.json["revision"] == body["revision"]
    second = upload(client, body["id"], b"%PDF-1.4 lampiran", "lampiran.pdf")
    assert second.status_code == 200
    assert second.json["attachment"]["content_type"] == "application/pdf"
    assert db.session.scalar(db.select(db.func.count(BcpAttachment.id))) == 1
    download = client.get(f"{BASE}/{body['id']}/attachment")
    assert download.status_code == 200 and download.data == b"%PDF-1.4 lampiran"
    removed = client.delete(f"{BASE}/{body['id']}/attachment")
    assert removed.status_code == 200 and removed.json["attachment"] is None
    actions = [event["action"] for event in removed.json["events"]]
    assert actions[:3] == ["attachment_removed", "attachment_added", "attachment_added"]
    assert client.get(f"{BASE}/{body['id']}/attachment").status_code == 404


def test_attachment_checks_content_and_size(plan):
    client, body = plan
    fake = upload(client, body["id"], b"just text", "lampiran.docx")
    assert fake.status_code == 422 and "Word (.docx) or PDF" in fake.json["details"]["file"]
    png = upload(client, body["id"], b"\x89PNG\r\n\x1a\nxx", "peta.png")
    assert png.status_code == 422
    big = upload(client, body["id"], b"%PDF-" + b"0" * attachments.MAX_BYTES, "big.pdf")
    assert big.status_code in (413, 422)
    if big.status_code == 422:
        assert "10 MB" in big.json["details"]["file"]


def test_attachment_needs_edit_rights(plan, client):
    client, body = plan
    sign_in(client, RINA, roles=("bcm_management",))
    assert client.get(f"{BASE}/{body['id']}").status_code == 200
    assert upload(client, body["id"], docx(), "x.docx").status_code == 403
    assert client.delete(f"{BASE}/{body['id']}/attachment").status_code == 403


def test_attachment_is_locked_after_submit(plan):
    client, body = plan
    from app.models import BcpPlan

    row = db.session.get(BcpPlan, body["id"])
    row.status = "in_approval"
    db.session.commit()
    assert upload(client, body["id"], docx(), "x.docx").status_code == 403


def test_a_body_far_over_the_limit_is_refused_before_it_is_read(plan):
    client, body = plan
    huge = upload(
        client, body["id"], b"%PDF-" + b"0" * (attachments.MAX_BYTES + 2 * 1024 * 1024), "x.pdf"
    )
    assert huge.status_code == 413
