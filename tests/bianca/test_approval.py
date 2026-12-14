"""BIANCA Approval: inbox, approve step by step to final, return for changes, history."""

from io import BytesIO

from app.extensions import db
from app.models import BiancaAssessment
from app.models.bianca import constants as c
from tests.bianca import test_import as workbook
from tests.conftest import ALAN, RINA, make_user, sign_in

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
    workbook.attach_org_structure(client, bia["id"])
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
    assert [row["id"] for row in coming] == [bia["id"]]
    assert coming[0]["step"] == "group_head"
    assert coming[0]["steps_before_mine"] == 1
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
        for w in client_a.get(f"/api/bianca/assessments/{bia['id']}").json["problems"]
    )
    bad = client_a.post(url, data={"file": (io.BytesIO(b"hello"), "org.pdf")})
    assert bad.status_code == 422
    pdf = b"%PDF-1.4 org chart"
    body = client_a.post(url, data={"file": (io.BytesIO(pdf), "C:\\\\x\\\\Org Chart.pdf")}).json
    assert body["org_structure"]["filename"] == "Org Chart.pdf"
    assert body["org_structure"]["content_type"] == "application/pdf"
    assert not any("organisation structure" in w for w in body["problems"])
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
    body = client_a.post(url, data={"file": (io.BytesIO(png), "org.png")}).json
    assert body["org_structure"]["filename"] == "org.png"  # replaced, one kept
    got = client_a.get(url)
    assert got.status_code == 200 and got.data == png
    assert got.headers["X-Content-Type-Options"] == "nosniff"
    assert client_a.delete(url).json["org_structure"] is None
    assert client_a.get(url).status_code == 404


def test_coordinator_and_alternate_are_two_people_read_from_the_directory(client_a):
    rina = make_user({"email": "rina@example.co.id", "name": "Rina"}, **GROUP, employee_id="N-9")
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    same = client_a.put(url, json={"bcm_coordinator_id": rina.id, "bcm_alternate_id": rina.id})
    assert same.status_code == 422
    assert "another person" in same.json["details"]["bcm_alternate_id"]
    # Picked: the directory's values replace what is sent; the additional phones stay open.
    body = client_a.put(
        url,
        json={
            "bcm_coordinator_id": rina.id,
            "bcm_alternate_id": None,
            "bcm_coordinator_nik": "typed",
            "bcm_coordinator_phone": None,
            "bcm_alternate_phone_2": "0815-0000",
        },
    ).json
    assert body["bcm_coordinator_nik"] == "N-9"
    assert body["bcm_alternate_phone_2"] == "0815-0000"
    assert any("BCM Coordinator phone is required" in p for p in body["problems"])
    body = client_a.put(url, json={"bcm_coordinator_phone_2": "0813-1111"}).json
    assert not any("BCM Coordinator phone is required" in p for p in body["problems"])


def test_only_a_bcm_admin_picks_another_group(client_a):
    other = {"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"}
    make_user({"email": "b@example.co.id", "name": "B"}, **other)  # Group B is in the organisation
    lookups = client_a.get("/api/bianca/lookups").json
    assert lookups["can_pick_group"] is False
    # A BCM User makes and keeps the BIA of their own Group.
    response = client_a.post("/api/bianca/assessments", json=other)
    assert response.status_code == 422
    assert "your own Group" in response.json["details"]["org_group"]
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    assert client_a.put(url, json=other).status_code == 422
    assert client_a.put(url, json=GROUP).status_code == 200  # its own Group: fine
    template = client_a.get("/api/bianca/imports/template", query_string=other)
    assert template.status_code == 422
    # A BCM Admin picks any Group.
    sign_in(client_a, ALAN, roles=("bcm_admin",))
    assert client_a.get("/api/bianca/lookups").json["can_pick_group"] is True
    response = client_a.post("/api/bianca/assessments", json=other)
    assert response.status_code == 201, response.json
    assert response.json["org_group"] == "Group B"


def _function_input(fn: dict) -> dict:
    """A function of the detail, as the API takes it back."""
    from app.schemas.bianca.assessment import DependencyIn, FunctionIn, ItDependencyIn

    out = {key: value for key, value in fn.items() if key in FunctionIn.model_fields}
    out["it_dependencies"] = [
        {k: v for k, v in row.items() if k in ItDependencyIn.model_fields}
        for row in fn["it_dependencies"]
    ]
    out["dependencies"] = [
        {k: v for k, v in row.items() if k in DependencyIn.model_fields}
        for row in fn["dependencies"]
    ]
    return out


def test_upstreams_and_downstreams_are_two_lists_justified_one_by_one(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    lookups = client_a.get("/api/bianca/lookups").json
    fn = _function_input(client_a.get(url).json["functions"][0])
    fn["planned_capacity"] = "100%"
    full = {"sla": "1 day", "outsourced": "No", "material": "No"}
    low = next(v for v in lookups["upstream_capacity"] if v not in ("100%", "NA"))
    # Two upstreams and one downstream: the second row has no downstream, and that's fine.
    fn["dependencies"] = [
        {
            **{f"up_{k}": v for k, v in full.items()},
            "up_name": "Ops",
            "up_capacity": "100%",
            "up_mtd": lookups["dependency_mtd"][0],
            "down_name": "NA",
        },
        {
            **{f"up_{k}": v for k, v in full.items()},
            "up_name": "Vendor",
            "up_capacity": low,
            "up_mtd": lookups["dependency_mtd"][0],
        },
    ]
    body = client_a.put(url, json={"functions": [fn], "justification_dependency": None}).json
    part2b = [p for p in body["problems"] if "Part 2b" in p]
    assert part2b == [
        f"Function 1 ({fn['name']}) > Part 2b > Upstream 2 > Justification is required: "
        "planned capacity is less than the business function's."
    ]
    preview = client_a.post("/api/bianca/calculate", json={"functions": [fn]}).json
    assert preview["functions"][0]["dependencies"][1]["up"]
    assert preview["functions"][0]["dependencies"][0]["up"] == []
    fn["dependencies"][1]["up_justification"] = "The vendor's DR covers what we need."
    body = client_a.put(url, json={"functions": [fn]}).json
    assert not [p for p in body["problems"] if "Part 2b" in p]
    saved = client_a.get(url).json["functions"][0]["dependencies"][1]
    assert saved["up_justification"] == "The vendor's DR covers what we need."


def test_a_bia_exports_to_the_workbook_and_reads_back_the_same(client_a):
    import io

    import openpyxl

    from app.services.bianca import layout as L

    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}"
    updated = client_a.put(
        url, json={"main_location_mode": "work_from_home", "alt_location_mode": "hyspace"}
    )
    assert updated.status_code == 200, updated.json
    original = updated.json
    response = client_a.get(f"{url}/export")
    assert response.status_code == 200, response.json
    assert response.headers["Content-Disposition"].endswith(".xlsx")
    book = openpyxl.load_workbook(io.BytesIO(response.data))
    assert book[L.P1][f"C{L.p1_row(0)}"].value == original["functions"][0]["name"]
    # Uploaded back into the BIA: nothing to fix, the same functions.
    preview = client_a.post(
        f"{url}/import/preview", data={"file": (io.BytesIO(response.data), "bia.xlsx")}
    ).json
    assert preview["can_import"] is True, preview["problems"]
    again = client_a.post(
        f"{url}/import", data={"file": (io.BytesIO(response.data), "bia.xlsx")}
    ).json
    keys = ("name", "loss", "suggested_mtd", "expected_mtd", "planned_capacity", "total_staff")
    for before, after in zip(original["functions"], again["functions"], strict=True):
        assert {k: before[k] for k in keys} == {k: after[k] for k in keys}
        assert len(before["it_dependencies"]) == len(after["it_dependencies"])
    assert again["group_description"] == original["group_description"]
    assert again["main_location_mode"] == "work_from_home"
    assert again["alt_location_mode"] == "hyspace"
    assert again["alt_location"] == original["alt_location"]


def test_some_functions_are_exported_alone(client_a):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    url = f"/api/bianca/assessments/{bia['id']}/export"
    assert client_a.get(f"{url}?functions=9").status_code == 422
    assert client_a.get(f"{url}?functions=x").status_code == 422
    response = client_a.get(f"{url}?functions=1")
    assert response.status_code == 200


def test_bcm_board_nudge_reassign_and_approve_on_behalf(client_a):
    import io

    bia = submitted(client_a)
    # Regular bcm_user cannot access the BCM board.
    assert client_a.get("/api/bianca/approvals/board").status_code == 403

    # Promote ALAN (the BIA creator/coordinator) to bcm_admin: ALAN sees the board
    # but cannot reassign/approve on behalf of their own BIA.
    sign_in(client_a, ALAN, roles=("bcm_admin",))
    board = client_a.get("/api/bianca/approvals/board").json
    row = next(item for item in board["items"] if item["id"] == bia["id"])
    assert row["can_act"] is False
    assert row["step"] == "group_head"
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia['id']}/reassign",
            json={
                "user_id": make_user({"email": "other@example.co.id", "name": "Other"}, **GROUP).id,
                "reason": "Leave",
            },
        ).status_code
        == 403
    )

    # Another BCM admin (not creator/coordinator/alternate) can act on the board.
    bcm = {"email": "bcm.board@example.co.id", "name": "Budi BCM"}
    deputy = {"email": "deputy@example.co.id", "name": "Dina Deputy"}
    deputy_id = make_user(deputy, **GROUP).id
    sign_in(client_a, bcm, roles=("bcm_admin",))

    board = client_a.get("/api/bianca/approvals/board").json
    row = next(item for item in board["items"] if item["id"] == bia["id"])
    assert row["can_act"] is True

    # Nudge once succeeds, second time same day returns 409; bulk nudge skips it.
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/nudge").status_code == 200
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/nudge").status_code == 409
    bulk = client_a.post("/api/bianca/approvals/nudge", json={"assessment_ids": [bia["id"]]}).json
    assert len(bulk["skipped"]) == 1

    # Reassign current step to deputy resets reminder count and moves step to deputy.
    res = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": deputy_id, "reason": "Group Head is on leave."},
    )
    assert res.status_code == 200, res.json
    reassigned = next(s for s in res.json["signoffs"] if s["role"] == "group_head")
    assert reassigned["user_id"] == deputy_id

    # Approve on behalf with PDF evidence advances to head_of.
    res = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/approve-on-behalf",
        data={
            "reason": "Approved via signed memo.",
            "file": (io.BytesIO(b"%PDF-1.4\n% evidence\n"), "memo.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 200, res.json
    assert res.json["pending_role"] == "head_of"
    step = next(s for s in res.json["signoffs"] if s["role"] == "group_head")
    assert step["status"] == "approved"
    assert step["on_behalf_by"] == "Budi BCM"


def test_gap_list_follows_bia_rules_and_groups_by_tab(client_a):
    bia = submitted(client_a)
    detail = client_a.get(f"/api/bianca/monitoring/assessments/{bia['id']}").json
    assert set(detail["gaps"].keys()) == {"details", "impact", "dependencies", "recovery"}
    # Also exposed in the standard assessment detail endpoint.
    std_detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert std_detail["gaps"] == detail["gaps"]


def test_bianca_approval_excel_exports(client_a):
    bia = submitted(client_a)
    # Maker's history export contains submitted event.
    hist_xlsx = client_a.get("/api/bianca/approvals/history.xlsx")
    assert hist_xlsx.status_code == 200
    assert hist_xlsx.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    # Group Head's inbox export contains the waiting BIA.
    sign_in(client_a, GH)
    inbox_xlsx = client_a.get("/api/bianca/approvals/inbox.xlsx")
    assert inbox_xlsx.status_code == 200

    # BCM Admin's board export succeeds with Assess since / Assess days headers.
    bcm = {"email": "bcm.export@example.co.id", "name": "BCM Export"}
    make_user(bcm, roles=("bcm_admin",), **GROUP)
    sign_in(client_a, bcm, roles=("bcm_admin",))
    board_xlsx = client_a.get("/api/bianca/approvals/board.xlsx")
    assert board_xlsx.status_code == 200

    from io import BytesIO

    import openpyxl

    wb = openpyxl.load_workbook(BytesIO(board_xlsx.data))
    ws = wb.active
    headers = [ws.cell(5, col).value for col in range(1, ws.max_column + 1)]
    assert "Assess since" in headers
    assert "Assess days" in headers
    assert ws.max_row >= 6
    assert any(ws.cell(r, 2).value == bia["ref_no"] for r in range(6, ws.max_row + 1))


def test_administrator_board_unrestricted_actions_and_step_assign(client_a):
    import io

    bia = submitted(client_a)
    deputy = {"email": "admin.deputy@example.co.id", "name": "Admin Deputy"}
    deputy_id = make_user(deputy, roles=("bcm_user",), **GROUP).id
    deputy2 = {"email": "admin.deputy2@example.co.id", "name": "Admin Deputy 2"}
    deputy2_id = make_user(deputy2, roles=("bcm_user",), **GROUP).id

    # Non-administrator participant (bcm_admin) gets can_act=False and no steps array on BCM board.
    sign_in(client_a, ALAN, roles=("bcm_admin",))
    bcm_board = client_a.get("/api/bianca/approvals/board").json
    bcm_row = next(item for item in bcm_board["items"] if item["id"] == bia["id"])
    assert bcm_row["can_act"] is False
    assert "steps" not in bcm_row

    # Administrator who created/participates in this BIA ALSO gets can_act=False and 403 on
    # reassign / approve-on-behalf (SoD applies to Administrators on their own BIAs too).
    sign_in(client_a, ALAN, roles=("administrator",))
    own_board = client_a.get("/api/bianca/approvals/board")
    assert own_board.status_code == 200
    own_row = next(item for item in own_board.json["items"] if item["id"] == bia["id"])
    assert own_row["can_act"] is False
    assert any(s["role"] == "head_of" for s in own_row["steps"])
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia['id']}/reassign",
            json={"user_id": deputy_id, "reason": "Self BIA reassign"},
        ).status_code
        == 403
    )
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia['id']}/approve-on-behalf",
            data={
                "reason": "Self BIA on behalf",
                "file": (io.BytesIO(b"%PDF-1.4\n% self memo\n"), "self-memo.pdf"),
            },
            content_type="multipart/form-data",
        ).status_code
        == 403
    )

    # A non-participant Administrator sees all steps & can_act=True, and can assign/reassign any
    # pending step or approve on behalf on someone else's BIA.
    sign_in(client_a, RINA, roles=("administrator",))
    board_res = client_a.get("/api/bianca/approvals/board")
    assert board_res.status_code == 200
    row = next(item for item in board_res.json["items"] if item["id"] == bia["id"])
    assert row["can_act"] is True
    assert any(s["role"] == "head_of" for s in row["steps"])
    assert client_a.get("/api/bianca/approvals/board.xlsx").status_code == 200

    # Administrator assigns/reassigns a later step (head_of) directly
    assign_later = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": deputy_id, "reason": "Assign Head Of step", "role": "head_of"},
    )
    assert assign_later.status_code == 200, assign_later.json
    later_step = next(s for s in assign_later.json["signoffs"] if s["role"] == "head_of")
    assert later_step["user_id"] == deputy_id
    assert later_step["status"] == "pending"

    # Reassigning the current step to a non-participant succeeds and approve-on-behalf advances it.
    reassign_curr = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": deputy2_id, "reason": "Admin step move"},
    )
    assert reassign_curr.status_code == 200, reassign_curr.json

    on_behalf = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/approve-on-behalf",
        data={
            "reason": "Admin approved on behalf with memo.",
            "file": (io.BytesIO(b"%PDF-1.4\n% admin memo\n"), "admin-memo.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert on_behalf.status_code == 200, on_behalf.json
    assert on_behalf.json["pending_role"] == "head_of"
    step = next(s for s in on_behalf.json["signoffs"] if s["role"] == "group_head")
    assert step["status"] == "approved"
    assert step["on_behalf_by"] == RINA["name"]


def test_email_action_approve_reject_and_token_invalidation(app, client_a, outbox, monkeypatch):
    import re
    from urllib.parse import unquote

    from app.services.bianca import approval as bianca_approval

    def latest_email_tokens(recipient: str | None = None):
        msg = next(
            (m for m in reversed(outbox) if recipient is None or recipient in (m["To"] or "")),
            None,
        )
        assert msg is not None
        html = msg.get_body(("html",)).get_content()
        tokens = [
            unquote(m) for m in re.findall(r"/bianca/email-action\?token=([A-Za-z0-9._=-]+)", html)
        ]
        export_tokens = [
            unquote(m)
            for m in re.findall(
                r"/api/bianca/approvals/email-action/export\?token=([A-Za-z0-9._=-]+)",
                html,
            )
        ]
        assert len(tokens) == 2, html
        assert len(export_tokens) == 1, html
        return msg["To"], html, tokens[0], tokens[1], export_tokens[0]

    bia = submitted(client_a)
    email_to, email_html, approve_tok, reject_tok, export_tok = latest_email_tokens()
    assert GH["email"] in email_to
    assert "Approve BIA" in email_html
    assert "Return for Revision" in email_html
    assert "Download Excel" in email_html

    # Anonymous browser client (never signed in)
    anon = app.test_client()

    # Export token downloads the BIA Excel workbook without login or consuming the action token,
    # and cannot be used to inspect or execute approve/reject.
    from openpyxl import load_workbook

    xlsx = anon.get(f"/api/bianca/approvals/email-action/export?token={export_tok}")
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.content_type
    wb = load_workbook(BytesIO(xlsx.data))
    assert wb.sheetnames
    assert anon.get(f"/api/bianca/approvals/email-action?token={export_tok}").status_code == 400
    assert (
        anon.post(
            "/api/bianca/approvals/email-action",
            json={"token": export_tok, "action": "approve"},
        ).status_code
        == 400
    )

    # Approve/reject token can also download Excel from the confirmation page.
    xlsx_from_preview = anon.get(f"/api/bianca/approvals/email-action/export?token={approve_tok}")
    assert xlsx_from_preview.status_code == 200

    # GET inspects without mutating state (safe against mail link scanners)
    preview = anon.get(f"/api/bianca/approvals/email-action?token={approve_tok}")
    assert preview.status_code == 200, preview.json
    assert preview.json["intent"] == "approve"
    assert preview.json["signer"]["email"] == GH["email"]
    assert preview.json["assessment"]["ref_no"] == bia["ref_no"]
    assert db.session.get(BiancaAssessment, bia["id"]).status == "in_approval"
    assert db.session.get(BiancaAssessment, bia["id"]).pending_role == "group_head"

    # Bad signature is rejected cleanly
    assert anon.get("/api/bianca/approvals/email-action?token=tampered-token").status_code == 400

    # Confirm Approve advances to head_of and invalidates old token (single-use)
    confirmed = anon.post(
        "/api/bianca/approvals/email-action",
        json={"token": approve_tok, "action": "approve", "note": "Looks complete."},
    )
    assert confirmed.status_code == 200, confirmed.json
    assert confirmed.json["action"] == "approve"
    assert confirmed.json["pending_role"] == "head_of"
    assert confirmed.json["next_signer_name"] == HO["name"]

    # Replay (same approve, reject, or export link from the same email) is rejected
    assert anon.get(f"/api/bianca/approvals/email-action?token={approve_tok}").status_code == 409
    assert (
        anon.get(f"/api/bianca/approvals/email-action/export?token={export_tok}").status_code == 409
    )
    replay = anon.post(
        "/api/bianca/approvals/email-action",
        json={"token": reject_tok, "action": "reject", "note": "Late"},
    )
    assert replay.status_code == 409

    # Verify next signer (Head Of) received a fresh email with tokens
    ho_to, _, ho_approve_tok, ho_reject_tok, _ = latest_email_tokens()
    assert HO["email"] in ho_to

    # Manual reminder (nudge) sends new email WITHOUT breaking HO's earlier token
    sign_in(client_a, RINA, roles=("bcm_admin",))
    nudge = client_a.post(f"/api/bianca/assessments/{bia['id']}/nudge")
    assert nudge.status_code == 200
    assert anon.get(f"/api/bianca/approvals/email-action?token={ho_approve_tok}").status_code == 200

    # Reassigning head_of immediately invalidates HO's token and emails replacement
    deputy = make_user({"email": "ho.deputy@example.co.id", "name": "Dian Deputy"}, **GROUP)
    reassigned = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": deputy.id, "reason": "HO on leave"},
    )
    assert reassigned.status_code == 200
    assert anon.get(f"/api/bianca/approvals/email-action?token={ho_approve_tok}").status_code == 409

    dep_to, _, dep_approve_tok, dep_reject_tok, _ = latest_email_tokens(deputy.email)
    assert deputy.email in dep_to

    # Return for changes requires reason; with reason returns BIA to coordinator and logs event
    missing_reason = anon.post(
        "/api/bianca/approvals/email-action",
        json={"token": dep_reject_tok, "action": "reject", "note": "   "},
    )
    assert missing_reason.status_code == 422

    returned = anon.post(
        "/api/bianca/approvals/email-action",
        json={"token": dep_reject_tok, "action": "reject", "note": "Update part 2b MTD"},
    )
    assert returned.status_code == 200, returned.json
    assert returned.json["action"] == "reject"
    assert returned.json["status"] == "draft"
    refreshed = db.session.get(BiancaAssessment, bia["id"])
    assert refreshed.in_revision is True
    assert "[via email]" in refreshed.events[-1].note
    dep_after = anon.get(f"/api/bianca/approvals/email-action?token={dep_approve_tok}")
    assert dep_after.status_code == 409

    # Expired token (> 7 days) returns 410
    sign_in(client_a, ALAN)
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 200
    _, _, fresh_tok, _, _ = latest_email_tokens()
    monkeypatch.setattr(bianca_approval, "EMAIL_ACTION_TTL_SECONDS", -1)
    expired = anon.get(f"/api/bianca/approvals/email-action?token={fresh_tok}")
    assert expired.status_code == 410
    assert expired.json["error"] == "expired"


def test_a_participant_never_approves_or_rejects_their_own_bia(client_a):
    from app.models import BiancaSignoff
    from app.services.auth import users

    bia = submitted(client_a)
    alan = users.get_by_username(ALAN["email"])
    assert alan is not None
    step = db.session.scalar(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"],
            BiancaSignoff.role == "group_head",
        )
    )
    assert step is not None
    step.user_id = alan.id
    db.session.commit()

    sign_in(client_a, ALAN)
    detail = client_a.get(f"/api/bianca/assessments/{bia['id']}").json
    assert detail["can_decide"] is False
    inbox_items = client_a.get("/api/bianca/approvals/inbox").json["items"]
    upcoming_items = client_a.get("/api/bianca/approvals/upcoming").json["items"]
    assert all(row["id"] != bia["id"] for row in inbox_items)
    assert all(row["id"] != bia["id"] for row in upcoming_items)
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 403
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia['id']}/reject",
            json={"note": "Self return"},
        ).status_code
        == 403
    )

    sign_in(client_a, RINA, roles=("bcm_admin",))
    refused = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/approve-on-behalf",
        data={"reason": "On behalf", "file": (BytesIO(b"%PDF-1.4\n"), "memo.pdf")},
        content_type="multipart/form-data",
    )
    assert refused.status_code == 409
    assert "Reassign the step" in refused.json["message"]


def test_participant_cannot_be_assigned_as_signer_on_draft_or_submit(client_a, outbox):
    from app.services.auth import users

    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    workbook.attach_org_structure(client_a, bia["id"])
    alan = users.get_by_username(ALAN["email"])
    assert alan is not None
    gh = make_user(GH, **GROUP)
    ho = make_user(HO, **GROUP)
    bh = make_user(BH, **GROUP)
    coord = make_user({"email": "coord.sod@example.co.id", "name": "Coord SoD"}, **GROUP)
    alt = make_user({"email": "alt.sod@example.co.id", "name": "Alt SoD"}, **GROUP)
    url = f"/api/bianca/assessments/{bia['id']}"

    assert (
        client_a.put(
            url,
            json={
                "bcm_coordinator_id": coord.id,
                "bcm_alternate_id": alt.id,
            },
        ).status_code
        == 200
    )

    for bad_uid in (alan.id, coord.id):
        res = client_a.put(url, json={"signoff_users": {"group_head": bad_uid}})
        assert res.status_code == 422
        assert "cannot be assigned as a signer" in res.json["details"]["signoff_users.group_head"]

    # An alternate is allowed to be assigned as a sign-off approver.
    alt_signer = client_a.put(url, json={"signoff_users": {"group_head": alt.id}})
    assert alt_signer.status_code == 200

    # Valid signers saved first; turning one of them into the coordinator later still blocks submit.
    valid_signers = {"group_head": gh.id, "head_of": ho.id, "bcm_head": bh.id}
    assert client_a.put(url, json={"signoff_users": valid_signers}).status_code == 200
    updated = client_a.put(url, json={"bcm_coordinator_id": gh.id})
    assert updated.status_code == 200
    assert any("cannot be assigned as a signer" in p for p in updated.json["approval_problems"])

    before_mail = len(outbox)
    blocked_submit = client_a.post(f"{url}/submit")
    assert blocked_submit.status_code == 422
    assert "cannot be assigned as a signer" in blocked_submit.json["details"]["bia"]
    assert len(outbox) == before_mail

    # Restoring a non-signer coordinator lets submission proceed cleanly.
    assert client_a.put(url, json={"bcm_coordinator_id": coord.id}).status_code == 200
    submitted_res = client_a.post(f"{url}/submit")
    assert submitted_res.status_code == 200, submitted_res.json

    # Participant creator (even with administrator role) cannot reassign their own BIA,
    # and even a non-participant administrator cannot reassign a step to a participant.
    sign_in(client_a, ALAN, roles=("administrator",))
    own_reassign = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": coord.id, "reason": "Self BIA reassign"},
    )
    assert own_reassign.status_code == 403

    sign_in(client_a, RINA, roles=("administrator",))
    to_participant = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": coord.id, "reason": "Assign participant"},
    )
    assert to_participant.status_code == 422

    # If a pending step still holds a participant (e.g. legacy row), nudging omits 403 action links.
    from app.models import BiancaSignoff

    outbox.clear()
    curr = db.session.scalar(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"], BiancaSignoff.role == "group_head"
        )
    )
    assert curr is not None
    curr.user_id = coord.id
    db.session.commit()
    nudged = client_a.post(f"{url}/nudge")
    assert nudged.status_code == 200, nudged.json
    assert outbox
    html = outbox[-1].get_body(("html",)).get_content()
    assert "/bianca/email-action?token=" not in html


def test_concurrent_approval_and_reassignment_race_is_refused(client_a, monkeypatch):
    from app.models import BiancaSignoff
    from app.services.bianca import approval as bianca_approval

    bia = submitted(client_a)
    stand_in_person = {"email": "standin@example.co.id", "name": "Stand In"}
    stand_in = make_user(stand_in_person, **GROUP)
    real_check = bianca_approval._check

    def raced_reassignment(assessment, user):
        step = real_check(assessment, user)
        with db.engine.connect() as conn:
            conn.execute(
                db.update(BiancaSignoff)
                .where(BiancaSignoff.id == step.id)
                .values(user_id=stand_in.id)
            )
            conn.commit()
        return step

    monkeypatch.setattr(bianca_approval, "_check", raced_reassignment)
    sign_in(client_a, GH)
    refused = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/approve",
        json={"note": "Concurrent"},
    )
    assert refused.status_code == 409

    row = db.session.scalar(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"],
            BiancaSignoff.role == "group_head",
        )
    )
    assert row is not None
    assert (row.user_id, row.status) == (stand_in.id, "pending")

    monkeypatch.undo()
    # Second request racing after the step was already decided is refused too.
    real_check_2 = bianca_approval._check

    def raced_already_approved(assessment, user):
        step = real_check_2(assessment, user)
        with db.engine.connect() as conn:
            conn.execute(
                db.update(BiancaSignoff)
                .where(BiancaSignoff.id == step.id)
                .values(status="approved")
            )
            conn.commit()
        return step

    monkeypatch.setattr(bianca_approval, "_check", raced_already_approved)
    sign_in(client_a, stand_in_person)
    second = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reject",
        json={"note": "Too late"},
    )
    assert second.status_code == 409
    db.session.expire_all()
    row_after = db.session.scalar(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"],
            BiancaSignoff.role == "group_head",
        )
    )
    assert row_after is not None
    assert row_after.status == "approved"


def test_board_config_steps_self_on_behalf_block_and_history_events(client_a, outbox):
    import io

    bia = submitted(client_a)
    # Day-0 nudge does not artificially promote Board `level` from ok to reminder,
    # and Board response includes full config `steps` list.
    bcm = {"email": "bcm.board2@example.co.id", "name": "Budi BCM 2"}
    bcm_user = make_user(bcm, roles=("bcm_admin",), **GROUP)
    deputy = {"email": "deputy2@example.co.id", "name": "Dina Deputy 2"}
    deputy_user = make_user(deputy, roles=("bcm_user",), **GROUP)
    sign_in(client_a, bcm, roles=("bcm_admin",))

    nudge_res = client_a.post(f"/api/bianca/assessments/{bia['id']}/nudge")
    assert nudge_res.status_code == 200
    assert nudge_res.json["email_sent"] is True

    board = client_a.get("/api/bianca/approvals/board?step=nonexistent_step").json
    assert board["total"] == 0
    assert [s["code"] for s in board["steps"]]

    board_all = client_a.get(f"/api/bianca/approvals/board?q={bia['ref_no']}").json
    assert board_all["items"][0]["level"] == "ok"

    # Reassign current step to bcm_user: non-admin BCM user cannot approve on behalf of themselves.
    re = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": bcm_user.id, "reason": "Transfer"},
    )
    assert re.status_code == 200
    assert re.json["email_sent"] is True

    self_ob = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/approve-on-behalf",
        data={
            "reason": "Self",
            "file": (io.BytesIO(b"%PDF-1.4\n"), "self.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert self_ob.status_code == 409

    # Approve step 1 -> advances to head_of; admin cannot reassign already-passed group_head step.
    app1 = client_a.post(f"/api/bianca/assessments/{bia['id']}/approve", json={"note": "Step 1 OK"})
    assert app1.status_code == 200
    assert app1.json["pending_role"] == "head_of"
    assert app1.json["email_sent"] is True

    # Non-participant administrator cannot reassign already-passed group_head step.
    sign_in(client_a, RINA, roles=("administrator",))
    past_re = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reassign",
        json={"user_id": deputy_user.id, "reason": "Too late", "role": "group_head"},
    )
    assert past_re.status_code == 409

    # History includes reassigned for both actor and target.
    sign_in(client_a, bcm, roles=("bcm_admin",))
    hist = client_a.get("/api/bianca/approvals/history").json["items"]
    assert any(row["action"] == "reassigned" for row in hist)
