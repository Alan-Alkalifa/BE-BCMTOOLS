"""SCCA security review (1 Dec 2026): segregation of duties, decisions that race each other,
workbook uploads that unzip too large, and the Manage export. See
docs/security/scca-review-2026-12-01/result.md."""

import io
import zipfile

import openpyxl

from app.extensions import db
from app.models import SccaAssessment, SccaFormulaVersion, SccaSignoff, User
from app.services.auth import users
from app.services.scca import access, imports
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import create_signers
from tests.scca.test_scca_approval import (  # noqa: F401
    as_signer,
    create,
    mails,
    ready,
    url,
)
from tests.scca.test_scca_config import configure_v43
from tests.scca.test_scca_workflow import PDF

OWN = "can't sign their own SCCA"


def alan() -> User:
    return users.get_by_username(ALAN["email"])


def signoff(assessment_id: int, role: str) -> SccaSignoff:
    return db.session.scalar(
        db.select(SccaSignoff).where(
            SccaSignoff.assessment_id == assessment_id, SccaSignoff.role == role
        )
    )


def submitted(client) -> dict:
    """A complete SCCA submitted by Alan, waiting on its first step."""
    draft = ready(client)
    sign_in(client, ALAN)
    response = client.post(url(draft, "submit"))
    assert response.status_code == 200, response.json
    return response.json


def as_bcm(client):
    sign_in(client, RINA, roles=["bcm_admin"])


def commit_elsewhere(statement) -> None:
    """Commit `statement` the way another gunicorn worker would: on its own connection, leaving
    this request's loaded objects as they were (stale)."""
    with db.engine.connect() as connection:
        connection.execute(statement)
        connection.commit()


def step_update(assessment, role=None, **values):
    return (
        db.update(SccaSignoff)
        .where(
            SccaSignoff.assessment_id == assessment.id,
            SccaSignoff.role == (role or assessment.pending_role),
        )
        .values(**values)
    )


def change_behind_the_request(monkeypatch, **values):
    """Change the pending step from "another worker" right after this request has loaded the
    SCCA and checked who may act (the window a race needs)."""
    real = access.is_pending_approver

    def racing(assessment, user):
        allowed = real(assessment, user)
        commit_elsewhere(step_update(assessment, **values))
        return allowed

    monkeypatch.setattr(access, "is_pending_approver", racing)


# --- segregation of duties ------------------------------------------------------------------


def test_the_assessor_cannot_pick_themselves_for_a_sign_off_step(signed_in):
    draft = create(signed_in)
    payload = [
        {**row, "user_id": alan().id} if row["role"] == "system_user_lead" else row
        for row in create_signers()
    ]
    refused = signed_in.put(url(draft), json={"signoffs": payload})
    assert refused.status_code == 422
    assert OWN in refused.json["details"]["signoffs.0.user_id"]


def test_the_contributor_cannot_sign_either(signed_in):
    draft = create(signed_in)
    contributor = draft["contributor"]["id"]
    payload = [
        {**row, "user_id": contributor} if row["role"] == "app_owner_d1" else row
        for row in create_signers()
    ]
    refused = signed_in.put(url(draft), json={"signoffs": payload})
    assert refused.status_code == 422
    assert OWN in refused.json["details"]["signoffs.6.user_id"]


def test_a_signer_cannot_become_the_contributor(signed_in):
    draft = ready(signed_in)
    signer = next(row["user_id"] for row in draft["signoffs"] if row["role"] == "bcm_reviewer")
    refused = signed_in.put(url(draft), json={"contributor_id": signer})
    assert refused.status_code == 422
    assert "Reviewed by BCM Reviewer" in refused.json["details"]["contributor_id"]


def test_submit_refuses_an_own_sign_off_already_on_record(signed_in):
    # A record from before this rule (or written around the API) still can't be submitted.
    draft = ready(signed_in)
    signoff(draft["id"], "it_support_pic").user_id = alan().id
    db.session.commit()
    refused = signed_in.post(url(draft, "submit"))
    assert refused.status_code == 422
    assert "Assessment by IT Support PIC" in refused.json["details"]["own_signoffs"]


def test_an_editor_never_approves_a_step_they_hold(signed_in, mails):  # noqa: F811
    # An SCCA already in approval with the assessor on its current step (old data).
    body = submitted(signed_in)
    signoff(body["id"], "system_user_lead").user_id = alan().id
    db.session.commit()
    sign_in(signed_in, ALAN)
    detail = signed_in.get(url(body)).json
    assert detail["permissions"]["can_decide"] is False
    refused = signed_in.post(url(body, "approve"), json={"note": "Fine by me"})
    assert refused.status_code == 403
    assert signoff(body["id"], "system_user_lead").status == "pending"


def test_bcm_cannot_approve_on_behalf_of_an_editor(signed_in, mails):  # noqa: F811
    body = submitted(signed_in)
    signoff(body["id"], "system_user_lead").user_id = alan().id
    db.session.commit()
    as_bcm(signed_in)
    refused = signed_in.post(
        url(body, "approve-on-behalf"),
        data={"reason": "By email", "file": (io.BytesIO(PDF), "email.pdf")},
        content_type="multipart/form-data",
    )
    assert refused.status_code == 409
    assert "Reassign the step" in refused.json["message"]


def test_a_default_signer_who_assesses_is_not_prefilled(signed_in):
    configure_v43(signed_in, service_level_mgmt={"signer_mode": "default"})
    as_bcm(signed_in)
    response = signed_in.put(
        "/api/admin/settings/scca/signers/service_level_mgmt", json={"user_id": alan().id}
    )
    assert response.status_code == 200, response.json
    sign_in(signed_in, ALAN)
    draft = create(signed_in)
    rows = {row["role"]: row for row in draft["signoffs"]}
    assert rows.get("service_level_mgmt", {}).get("user_id") is None


def test_a_fixed_signer_who_assesses_stops_submit(signed_in, mails):  # noqa: F811
    configure_v43(
        signed_in,
        bcm_acknowledgement={"signer_mode": "fixed", "signer_roles": ["bcm_user"]},
    )
    as_bcm(signed_in)
    response = signed_in.put(
        "/api/admin/settings/scca/signers/bcm_acknowledgement", json={"user_id": alan().id}
    )
    assert response.status_code == 200, response.json
    sign_in(signed_in, ALAN)
    draft = create(signed_in)
    others = [row for row in create_signers() if row["role"] != "bcm_acknowledgement"]
    assert signed_in.put(url(draft), json={"signoffs": others}).status_code == 200
    refused = signed_in.post(url(draft, "submit"))
    assert refused.status_code == 422
    assert "Acknowledged by BCM" in refused.json["details"]["own_fixed_signers"]


# --- decisions that race each other ------------------------------------------------------------


def test_an_approval_racing_a_reassignment_is_refused(signed_in, mails, monkeypatch):  # noqa: F811
    body = submitted(signed_in)
    stand_in = make_user({"email": "stand.in@example.co.id", "name": "Stand In"})
    as_signer(signed_in, "system_user_lead")
    change_behind_the_request(monkeypatch, user_id=stand_in.id)
    refused = signed_in.post(url(body, "approve"), json={"note": "ok"})
    assert refused.status_code == 409
    row = signoff(body["id"], "system_user_lead")
    assert (row.user_id, row.status) == (stand_in.id, "pending")


def test_a_second_decision_on_the_same_step_is_refused(signed_in, mails, monkeypatch):  # noqa: F811
    # A double click: the first request approved the step and committed in another worker.
    body = submitted(signed_in)
    as_signer(signed_in, "system_user_lead")
    change_behind_the_request(monkeypatch, status="approved")
    refused = signed_in.post(url(body, "reject"), json={"note": "Not yet"})
    assert refused.status_code == 409
    assert signoff(body["id"], "system_user_lead").status == "approved"
    assert db.session.get(SccaAssessment, body["id"]).status == "in_approval"


def test_a_reassignment_racing_an_approval_is_refused(signed_in, mails, monkeypatch):  # noqa: F811
    body = submitted(signed_in)
    stand_in = make_user({"email": "stand.in@example.co.id", "name": "Stand In"})
    as_bcm(signed_in)
    real = access.is_editor

    def approved_meanwhile(assessment, user):
        commit_elsewhere(step_update(assessment, "system_user_lead", status="approved"))
        return real(assessment, user)

    monkeypatch.setattr(access, "is_editor", approved_meanwhile)
    refused = signed_in.post(
        url(body, "reassign"), json={"user_id": stand_in.id, "reason": "Leave"}
    )
    assert refused.status_code == 409
    assert signoff(body["id"], "system_user_lead").status == "approved"


def test_a_second_submit_at_the_same_time_is_refused(signed_in, mails, monkeypatch):  # noqa: F811
    draft = ready(signed_in)
    sign_in(signed_in, ALAN)
    from app.services.scca import approval

    real = approval.submit_problems

    def submitted_meanwhile(assessment):
        problems = real(assessment)
        commit_elsewhere(
            db.update(SccaAssessment)
            .where(SccaAssessment.id == assessment.id)
            .values(status="in_approval")
        )
        return problems

    monkeypatch.setattr(approval, "submit_problems", submitted_meanwhile)
    refused = signed_in.post(url(draft, "submit"))
    assert refused.status_code == 409
    assert not [m for m in mails if "approval" in m["subject"].lower()]


# --- workbook uploads --------------------------------------------------------------------------


def unzips_large(rows: int) -> bytes:
    """A real .xlsx whose one sheet unzips to `rows` × 1000 tiny cells (about 15 KB a row)."""
    book = openpyxl.Workbook()
    base = io.BytesIO()
    book.save(base)
    source = zipfile.ZipFile(io.BytesIO(base.getvalue()))
    row = b"<row>" + b"<c><v>1</v></c>" * 1000 + b"</row>"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                head = data.split(b"<sheetData")[0]
                data = head + b"<sheetData>" + row * rows + b"</sheetData></worksheet>"
            archive.writestr(info.filename, data)
    return out.getvalue()


def test_a_workbook_that_unzips_too_large_is_refused_before_reading(signed_in, monkeypatch):
    data = unzips_large(1000)  # ~15 MB of sheet XML in a ~30 KB upload
    assert len(data) < 100 * 1024
    loaded = []
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **kw: loaded.append(1))
    refused = signed_in.post(
        "/api/scca/imports/preview",
        data={"file": (io.BytesIO(data), "SCCA.xlsx")},
        content_type="multipart/form-data",
    )
    assert refused.status_code == 422
    assert refused.json["details"]["file"] == imports.TOO_BIG_UNZIPPED
    assert loaded == []


def test_an_upload_body_over_the_limit_is_refused_unread(signed_in):
    big = b"PK" + b"\0" * (imports.MAX_BYTES + 2 * 1024 * 1024)
    refused = signed_in.post(
        "/api/scca/imports/preview",
        data={"file": (io.BytesIO(big), "SCCA.xlsx")},
        content_type="multipart/form-data",
    )
    assert refused.status_code == 413


# --- Manage export -----------------------------------------------------------------------------


def test_the_manage_export_has_every_row_not_only_the_first_page(signed_in):
    version = db.session.scalar(db.select(SccaFormulaVersion))
    me = alan()
    db.session.add_all(
        SccaAssessment(
            formula_version=version,
            created_by=me,
            updated_by=me,
            ref_no=f"SCCA-2026-{n:04d}",
            application_name=f"App {n}",
            status="draft",
        )
        for n in range(1, 106)
    )
    db.session.commit()
    response = signed_in.get("/api/scca/assessments/export.xlsx")
    assert response.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    refs = {cell.value for cell in sheet["A"] if str(cell.value or "").startswith("SCCA-2026-")}
    assert len(refs) == 105
