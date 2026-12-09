"""BIANCA Manage, as complete as SCCA's: the list (Group view, my role, next step, filters, sort),
the activity log, review comments on each tab, the PDF report and renewals."""

from datetime import timedelta

from app.extensions import db
from app.models import BiancaAssessment
from app.services.bianca import renewal
from tests.bianca import test_approval as flow
from tests.bianca import test_import as workbook
from tests.bianca.periods import made_last_year
from tests.conftest import ALAN, make_user, sign_in

client_a = workbook.client_a
GROUP = workbook.GROUP
MATE = {"email": "mate@example.co.id", "name": "Mira Group Mate"}


def _final(client):
    """A final BIA of ALAN (every step approved)."""
    bia = flow.submitted(client)
    for person in (flow.GH, flow.HO, flow.BH):
        sign_in(client, person)
        assert client.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 200
    sign_in(client, ALAN)
    return client.get(f"/api/bianca/assessments/{bia['id']}").json


def test_manage_lists_my_drafts_and_my_groups_read_only(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    rows = client_a.get("/api/bianca/assessments?status=draft&scope=manage").json["items"]
    mine = next(row for row in rows if row["id"] == bia["id"])
    assert mine["my_role"] == "owner"
    assert mine["next_step"] == "1 to fill in"  # the organisation structure
    assert mine["renewal_of"] is None and mine["due_date"] is None

    make_user(MATE, **GROUP)
    sign_in(client_a, MATE)
    rows = client_a.get("/api/bianca/assessments?status=draft&scope=manage").json["items"]
    theirs = next(row for row in rows if row["id"] == bia["id"])
    assert theirs["my_role"] == "group"
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert (detail["my_role"], detail["can_edit"]) == ("group", False)
    assert client_a.put(f"/api/bianca/assessments/{bia['id']}", json={}).status_code == 403
    # Filters and sort.
    url = "/api/bianca/assessments?status=draft&scope=manage"
    assert client_a.get(f"{url}&role=owner").json["total"] == 0
    assert client_a.get(f"{url}&role=group").json["total"] == 1
    assert client_a.get(f"{url}&input_method=web").json["total"] == 0
    assert client_a.get(f"{url}&input_method=excel").json["total"] == 1
    assert client_a.get(f"{url}&state=returned").json["total"] == 0
    assert client_a.get(f"{url}&sort=ref_no&dir=asc").status_code == 200


def test_the_activity_log_folds_saves_and_keeps_the_approval(client_a):
    created = client_a.post("/api/bianca/assessments", json={}).json
    url = f"/api/bianca/assessments/{created['id']}"
    for text in ("one", "two", "three"):
        assert client_a.put(url, json={"group_description": text}).status_code == 200
    events = client_a.get(url).json["events"]
    assert [e["action"] for e in events] == ["created"]  # saves right after creating fold in
    made_last_year(created["id"])  # one BIA a Group a period
    bia = flow.submitted(client_a)
    actions = [
        e["action"] for e in client_a.get(f"/api/bianca/assessments/{bia['id']}").json["events"]
    ]
    assert actions[0] == "uploaded" and "attached" in actions and actions[-1] == "submitted"
    labels = {
        e["action"]: e["label"]
        for e in client_a.get(f"/api/bianca/assessments/{bia['id']}").json["events"]
    }
    assert labels["attached"] == "Attached the organisation structure"


def test_every_approver_comments_on_every_tab_while_in_approval(client_a):
    bia = flow.submitted(client_a)
    url = f"/api/bianca/assessments/{bia['id']}/comments"
    # The owner reads, and can't write.
    assert client_a.get(url).json["can_comment"] is False
    assert client_a.post(url, json={"tab": "ra", "body": "x"}).status_code == 422
    # A later signer comments before their turn too.
    sign_in(client_a, flow.BH)
    assert client_a.get(url).json["can_comment"] is True
    assert client_a.post(url, json={"tab": "nope", "body": "x"}).status_code == 422
    assert client_a.post(url, json={"tab": "ra", "body": "  "}).status_code == 422
    body = client_a.post(url, json={"tab": "functions", "body": "Check Part 3 seats."}).json
    assert [(c["tab"], c["body"], c["role"]) for c in body["items"]] == [
        ("functions", "Check Part 3 seats.", "bcm_head")
    ]
    sign_in(client_a, ALAN)
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert detail["comments"][0]["author"] == flow.BH["name"]
    assert detail["events"][-1]["action"] == "commented"


def test_the_pdf_report_is_the_whole_bia(client_a):
    bia = flow.submitted(client_a)
    response = client_a.get(f"/api/bianca/assessments/{bia['id']}/report.pdf")
    assert response.status_code == 200
    assert response.data.startswith(b"%PDF")
    assert (
        response.headers["Content-Disposition"].endswith('.pdf"')
        or ".pdf" in (response.headers["Content-Disposition"])
    )


def test_the_owner_starts_the_renewal_of_a_final_bia(client_a):
    final = _final(client_a)
    made_last_year(final["id"])  # its renewal is next period's BIA
    assert final["status"] == "final" and final["can_renew"] is True
    row = db.session.get(BiancaAssessment, final["id"])
    assert final["renewal_due"] == renewal.add_months(renewal.final_date(row), 12).isoformat()
    # Someone of another Group can't.
    sign_in(client_a, {"email": "out@example.co.id", "name": "Outsider"})
    out = client_a.post(f"/api/bianca/assessments/{final['id']}/renew")
    assert out.status_code == 404  # can't even open it

    sign_in(client_a, ALAN)
    response = client_a.post(f"/api/bianca/assessments/{final['id']}/renew")
    assert response.status_code == 201, response.json
    draft = response.json
    assert draft["status"] == "draft" and draft["renewal_of"]["id"] == final["id"]
    assert draft["my_role"] == "owner" and draft["can_edit"] is True
    assert draft["org_structure"] is not None  # copied
    assert [f["name"] for f in draft["functions"]] == [f["name"] for f in final["functions"]]
    assert draft["events"][0]["action"] == "renewal_started"
    # One open BIA a Group: a second renewal is refused.
    again = client_a.post(f"/api/bianca/assessments/{final['id']}/renew")
    assert again.status_code == 422
    rows = client_a.get("/api/bianca/assessments?status=draft&scope=manage&state=renewal").json
    assert [r["id"] for r in rows["items"]] == [draft["id"]]
    assert rows["items"][0]["due_date"] == final["renewal_due"]
    assert (
        client_a.get(f"/api/bianca/assessments/{final['id']}").json["renewal"]["id"] == draft["id"]
    )


def test_bcm_admin_renews_for_the_owner_and_overdue_shows(client_a):
    final = _final(client_a)
    made_last_year(final["id"])  # its renewal is next period's BIA
    row = db.session.get(BiancaAssessment, final["id"])
    row.finalised_at = row.finalised_at - timedelta(days=400)
    db.session.commit()
    admin = sign_in(
        client_a, {"email": "bcm@example.co.id", "name": "BCM Admin"}, roles=("bcm_admin",)
    )
    result = client_a.post("/api/bianca/monitoring/renewals/generate", json={"ids": [final["id"]]})
    assert result.status_code == 200, result.json
    created = result.json["created"][0]
    draft = db.session.get(BiancaAssessment, created["id"])
    assert draft.created_by.email == ALAN["email"] and draft.created_by_id != admin.id
    sign_in(client_a, ALAN)
    rows = client_a.get("/api/bianca/assessments?status=draft&scope=manage").json["items"]
    mine = next(r for r in rows if r["id"] == created["id"])
    assert mine["next_step"].startswith("Renewal overdue by") and mine["next_tone"] == "error"


def test_a_user_of_another_group_cannot_generate_a_renewal(client_a):
    final = _final(client_a)
    sign_in(
        client_a,
        {"email": "other@example.co.id", "name": "Other Group"},
        roles=("bcm_user",),
    )
    result = client_a.post("/api/bianca/monitoring/renewals/generate", json={"ids": [final["id"]]})
    assert result.json["created"] == [] and result.json["refused"]


def test_assigned_bcm_coordinator_sees_and_edits_returned_bia_in_manage(client_a):
    coord = make_user(
        {"email": "coord-other@example.co.id", "name": "Assigned Coord"},
        directorate="Operations",
        sub_directorate="IT",
        org_group="Infrastructure",
    )
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    gh = make_user(flow.GH, **GROUP)
    ho = make_user(flow.HO, **GROUP)
    bh = make_user(flow.BH, **GROUP)
    sign_in(client_a, ALAN)
    assert (
        client_a.put(
            f"/api/bianca/assessments/{bia['id']}",
            json={
                "bcm_coordinator_id": coord.id,
                "signoff_users": {"group_head": gh.id, "head_of": ho.id, "bcm_head": bh.id},
            },
        ).status_code
        == 200
    )
    workbook.attach_org_structure(client_a, bia["id"])
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 200

    sign_in(client_a, flow.GH)
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia['id']}/reject",
            json={"note": "Fix coordinator details."},
        ).status_code
        == 200
    )

    sign_in(client_a, {"email": coord.email, "name": coord.display_name})
    returned = client_a.get(
        "/api/bianca/assessments?status=draft&scope=manage&state=returned&role=owner"
    ).json["items"]
    assert [row["id"] for row in returned] == [bia["id"]]
    assert returned[0]["my_role"] == "owner"
    assert (
        client_a.get("/api/bianca/assessments?status=draft&scope=manage&role=group").json["items"]
        == []
    )
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert detail["can_edit"] is True
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 200
