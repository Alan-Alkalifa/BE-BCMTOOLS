"""BIANCA Approval: inbox, approve step by step to final, return for changes, history."""

from app.extensions import db
from app.models import BiancaAssessment
from app.models.bianca import constants as c
from tests.bianca import test_import as workbook
from tests.conftest import ALAN, make_user, sign_in

client_a = workbook.client_a  # the same fixture: masters, ALAN signed in with a Group
GROUP = workbook.GROUP

GH = {"email": "gh@example.co.id", "name": "Gina Group Head"}
HO = {"email": "ho@example.co.id", "name": "Hadi Head Of"}
BH = {"email": "bh@example.co.id", "name": "Bayu BCM Head"}


def submitted(client):
    """A complete BIA of ALAN, submitted, with one signer per approval step."""
    bia = workbook.upload(client, workbook.fill(workbook.template(client))).json
    signers = dict(zip(c.APPROVER_ROLES, (GH, HO, BH), strict=True))
    ids = {role: make_user(person, **GROUP).id for role, person in signers.items()}
    response = client.put(f"/api/bianca/assessments/{bia['id']}", json={"signoff_users": ids})
    assert response.status_code == 200, response.json
    response = client.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert response.status_code == 200, response.json
    return response.json


def test_each_signer_approves_in_turn_until_final(client_a):
    bia = submitted(client_a)
    assert (bia["status"], bia["pending_role"]) == ("in_approval", "group_head")
    assert bia["can_decide"] is False  # the coordinator doesn't sign the next step

    # The second signer sees it coming, not in the inbox, and can't decide it yet.
    sign_in(client_a, HO)
    assert client_a.get("/api/bianca/approvals/inbox").json["total"] == 0
    coming = client_a.get("/api/bianca/approvals/upcoming").json["items"]
    assert [row["id"] for row in coming] == [bia["id"]] and coming[0]["step"] == "group_head"
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 403

    for person, next_role in ((GH, "head_of"), (HO, "bcm_head"), (BH, None)):
        sign_in(client_a, person)
        inbox = client_a.get("/api/bianca/approvals/inbox").json
        assert [row["id"] for row in inbox["items"]] == [bia["id"]]
        detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
        assert detail["can_decide"] is True
        response = client_a.post(
            f"/api/bianca/assessments/{bia['id']}/approve", json={"note": "OK"}
        )
        assert response.status_code == 200, response.json
        assert response.json["pending_role"] == next_role

    final = response.json
    assert final["status"] == "final" and final["finalised_at"]
    assert [s["status"] for s in final["signoffs"]] == ["approved"] * 4
    assert [e["action"] for e in final["events"]][-2:] == ["approved", "finalised"]
    history = client_a.get("/api/bianca/approvals/history").json["items"]
    assert [row["action"] for row in history] == ["approved"]
    # Decided: nothing more to approve.
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 409


def test_return_for_changes_needs_a_reason_and_goes_back_to_the_coordinator(client_a):
    bia = submitted(client_a)
    sign_in(client_a, GH)
    url = f"/api/bianca/assessments/{bia['id']}/reject"
    assert client_a.post(url, json={"note": "  "}).status_code == 422
    response = client_a.post(url, json={"note": "Clarify the backlog hours."})
    assert response.status_code == 200, response.json
    body = response.json
    assert (body["status"], body["pending_role"], body["in_revision"]) == ("draft", None, True)
    rejected = next(s for s in body["signoffs"] if s["role"] == "group_head")
    assert rejected["decision_note"] == "Clarify the backlog hours."
    assert all(s["status"] != "pending" for s in body["signoffs"])
    returned = client_a.get("/api/bianca/approvals/history?action=rejected").json["items"]
    assert returned[0]["note"] == "Clarify the backlog hours."

    # The coordinator edits it again and resubmits: the sign-off starts over.
    sign_in(client_a, ALAN)
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert detail["can_edit"] is True
    again = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").json
    assert (again["status"], again["pending_role"], again["in_revision"]) == (
        "in_approval",
        "group_head",
        False,
    )
    mine = client_a.get("/api/bianca/approvals/history?action=submitted").json["total"]
    assert mine == 2


def test_only_the_current_signer_decides(client_a):
    bia = submitted(client_a)
    sign_in(client_a, ALAN)
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 403
    row = db.session.get(BiancaAssessment, bia["id"])
    assert row.status == "in_approval"


def test_the_approval_menu_is_under_bianca(app):
    from app.services.admin import rbac

    menus = {menu[0]: menu for menu in rbac.DEFAULT_MENUS}
    assert menus["bianca.approval"][3] == "/bianca/approval"
    assert menus["bianca.approval"][4] == "bianca"


def test_the_coordinator_has_an_additional_phone_number(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    response = client_a.put(url, json={"bcm_coordinator_phone_2": "0813-1111-2222"})
    assert response.status_code == 200, response.json
    assert client_a.get(url).json["bcm_coordinator_phone_2"] == "0813-1111-2222"


def test_a_bia_can_have_more_functions_than_the_excel_template(client_a):
    from app.models.bianca import constants as consts

    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    many = [{"name": f"Function {i + 1}"} for i in range(consts.MAX_FUNCTIONS + 5)]
    response = client_a.put(url, json={"functions": many})
    assert response.status_code == 200, response.json
    assert len(response.json["functions"]) == consts.MAX_FUNCTIONS + 5


def test_the_org_structure_is_attached_replaced_downloaded_and_removed(client_a):
    import io

    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}/org-structure"
    assert any(
        "organisation structure" in w
        for w in client_a.get(f"/api/bianca/assessments/{bia['id']}").json["warnings"]
    )
    bad = client_a.post(url, data={"file": (io.BytesIO(b"hello"), "org.pdf")})
    assert bad.status_code == 422
    pdf = b"%PDF-1.4 org chart"
    body = client_a.post(url, data={"file": (io.BytesIO(pdf), "C:\\\\x\\\\Org Chart.pdf")}).json
    assert body["org_structure"]["filename"] == "Org Chart.pdf"
    assert body["org_structure"]["content_type"] == "application/pdf"
    assert not any("organisation structure" in w for w in body["warnings"])
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
    body = client_a.post(url, data={"file": (io.BytesIO(png), "org.png")}).json
    assert body["org_structure"]["filename"] == "org.png"  # replaced, one kept
    got = client_a.get(url)
    assert got.status_code == 200 and got.data == png
    assert got.headers["X-Content-Type-Options"] == "nosniff"
    assert client_a.delete(url).json["org_structure"] is None
    assert client_a.get(url).status_code == 404
