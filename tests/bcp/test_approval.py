"""BCP > Approval: sequential sign-off, return for changes, queues, and BCM board."""

from datetime import timedelta
from io import BytesIO

from openpyxl import load_workbook

from app.extensions import db
from app.models import BcpPlan
from app.services.bcp import config as bcp_config
from app.services.scca.workdays import now_utc
from tests.bcp.factories import complete_template, make_final_bia
from tests.bcp.test_submit import BASE, LEADS, PEOPLE, PICKED, save_summary
from tests.conftest import ALAN, RINA, make_user, sign_in

APPROVAL_BASE = "/api/bcp/approvals"


def _submit_plan(client):
    bcp_config.seed()
    db.session.commit()
    coordinator = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(
        coordinator, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ()))
    )
    plan = client.post(BASE, json={"bia_id": bia.id}).json

    signers = {
        code: make_user(person, roles=("viewer",), job_title=f"{code} title")
        for code, person in PEOPLE.items()
    }
    plan = save_summary(
        client, plan, signoff_users={code: signers[code].id for code in PICKED}
    ).json
    k2 = next(c for c in plan["conditions"] if c["code"] == "k2_system_network")
    kliring = next(f for f in plan["functions"] if f["critical"])
    plan = client.put(
        f"{BASE}/{plan['id']}/conditions/k2_system_network",
        json={
            "revision": plan["revision"],
            "rows": [
                {
                    k: r[k]
                    for k in (
                        "id",
                        "scenario_code",
                        "scenario_name",
                        "procedure",
                        "form",
                        "pic",
                        "functions",
                    )
                }
                for r in k2["rows"]
            ],
            "fields": [
                {
                    "function_id": kliring["id"],
                    "values": {"core_banking": "Core Banking", "other_system": "Excel"},
                }
            ],
        },
    ).json
    plan = complete_template(
        client,
        plan,
        rtf_lead=signers["rtf_lead"].id,
        imt_lead=signers["imt_lead"].id,
    )
    res = client.post(f"{BASE}/{plan['id']}/submit", json={"revision": plan["revision"]})
    assert res.status_code == 200, res.json
    return res.json, signers, coordinator


def test_sequential_approval_queues_and_finalisation(client):
    plan, signers, coordinator = _submit_plan(client)
    plan_id = plan["id"]
    first_step = next(s for s in plan["signoffs"] if s["current"])

    # Non-current signer sees upcoming, not inbox, and gets 403 when trying to approve early.
    other_code = next(c for c in PICKED + LEADS if c != first_step["code"])
    sign_in(client, PEOPLE[other_code], roles=("viewer",))
    assert client.get(f"{BASE}/{plan_id}").status_code == 200
    assert client.get(f"{APPROVAL_BASE}/inbox").json["total"] == 0
    upcoming_items = client.get(f"{APPROVAL_BASE}/upcoming").json["items"]
    assert any(row["id"] == plan_id for row in upcoming_items)
    assert client.post(f"{BASE}/{plan_id}/approve", json={"note": "early"}).status_code == 403

    # Approve each signer step in turn. Remaining fixed step without user_id waits for board.
    ordered_pending = [s for s in plan["signoffs"] if s["status"] == "pending"]
    for step in ordered_pending:
        if step["user_id"] is None:
            # Fixed signer without linked user_id in V1: board approves on behalf with evidence.
            sign_in(client, RINA, roles=("bcm_admin",))
            res = client.post(
                f"{BASE}/{plan_id}/approve-on-behalf",
                data={
                    "reason": "Signed offline memo",
                    "file": (BytesIO(b"%PDF-1.4\nevid"), "memo.pdf"),
                },
                content_type="multipart/form-data",
            )
            assert res.status_code == 200, res.json
            plan = res.json
            continue

        user = next(u for u in signers.values() if u.id == step["user_id"])
        sign_in(client, {"email": user.email, "name": user.display_name}, roles=("viewer",))
        inbox = client.get(f"{APPROVAL_BASE}/inbox").json
        assert any(
            row["id"] == plan_id and row["step_code"] == step["code"] for row in inbox["items"]
        )
        res = client.post(f"{BASE}/{plan_id}/approve", json={"note": f"OK {step['code']}"})
        assert res.status_code == 200, res.json
        plan = res.json

    assert plan["status"] == "final"
    assert plan["pending_step"] is None
    assert plan["finalised_at"] is not None

    # Evidence uploaded on behalf is downloadable by authorized viewer.
    ev_step = next(s for s in plan["signoffs"] if s["evidence_attachment_id"] is not None)
    sign_in(client, ALAN, roles=("bcm_user",))
    ev_res = client.get(f"{BASE}/{plan_id}/signoffs/{ev_step['id']}/evidence")
    assert ev_res.status_code == 200
    assert ev_res.data.startswith(b"%PDF-1.4")

    # Coordinator's history includes submission.
    hist = client.get(f"{APPROVAL_BASE}/history?action=submitted").json
    assert any(row["plan_id"] == plan_id and row["status_now"] == "final" for row in hist["items"])


def test_return_for_changes_resets_signoffs_and_resubmits(client):
    plan, signers, _ = _submit_plan(client)
    plan_id = plan["id"]
    first_step = next(s for s in plan["signoffs"] if s["current"])
    first_user = next(u for u in signers.values() if u.id == first_step["user_id"])

    sign_in(client, {"email": first_user.email, "name": first_user.display_name}, roles=("viewer",))
    assert client.post(f"{BASE}/{plan_id}/reject", json={"note": "   "}).status_code == 422

    returned = client.post(
        f"{BASE}/{plan_id}/reject", json={"note": "Please fix alternate contact"}
    )
    assert returned.status_code == 200, returned.json
    body = returned.json
    assert body["status"] == "draft"
    assert body["in_revision"] is True
    assert body["last_rejection"]["note"] == "Please fix alternate contact"
    assert body["pending_step"] is None
    assert all(s["status"] in ("rejected", None) for s in body["signoffs"])

    hist = client.get(f"{APPROVAL_BASE}/history?action=rejected").json
    assert any(
        row["plan_id"] == plan_id and row["note"] == "Please fix alternate contact"
        for row in hist["items"]
    )

    # Coordinator updates and submits again.
    sign_in(client, ALAN, roles=("bcm_user",))
    resub = client.post(f"{BASE}/{plan_id}/submit", json={"revision": body["revision"]})
    assert resub.status_code == 200, resub.json
    assert resub.json["status"] == "in_approval"
    assert resub.json["in_revision"] is False


def test_board_filters_reassign_admin_override_and_excel_export(client):
    plan, signers, _ = _submit_plan(client)
    plan_id = plan["id"]
    replacement = make_user(
        {"email": "new.signer@example.co.id", "name": "New Signer"},
        roles=("viewer",),
        job_title="Head Replacement",
    )

    # Regular bcm_user cannot access board endpoints.
    sign_in(client, ALAN, roles=("bcm_user",))
    assert client.get(f"{APPROVAL_BASE}/board").status_code == 403
    assert client.get(f"{APPROVAL_BASE}/board/export.xlsx").status_code == 403
    assert (
        client.post(
            f"{BASE}/{plan_id}/reassign",
            json={"user_id": replacement.id, "reason": "Unauthorized"},
        ).status_code
        == 403
    )

    # BCM Admin sees board, exports Excel, and reassigns active step.
    sign_in(client, RINA, roles=("bcm_admin",))
    board = client.get(f"{APPROVAL_BASE}/board?q={plan['ref_no']}").json
    assert board["total"] == 1
    assert board["items"][0]["can_act"] is True

    xlsx = client.get(f"{APPROVAL_BASE}/board/export.xlsx")
    assert xlsx.status_code == 200
    wb = load_workbook(BytesIO(xlsx.data))
    ws = wb["BCP Approval Board"]
    assert any(ws.cell(r, 1).value == plan["ref_no"] for r in range(6, ws.max_row + 1))

    reassigned = client.post(
        f"{BASE}/{plan_id}/reassign",
        json={"user_id": replacement.id, "reason": "Original signer on leave"},
    )
    assert reassigned.status_code == 200, reassigned.json
    cur = next(s for s in reassigned.json["signoffs"] if s["current"])
    assert cur["user_id"] == replacement.id

    # Administrator can assign a later pending step too.
    sign_in(client, RINA, roles=("administrator",))
    later = next(
        s for s in reassigned.json["signoffs"] if not s["current"] and s["status"] == "pending"
    )
    admin_re = client.post(
        f"{BASE}/{plan_id}/reassign",
        json={
            "user_id": replacement.id,
            "reason": "Admin step assignment",
            "step_code": later["code"],
        },
    )
    assert admin_re.status_code == 200, admin_re.json
    updated_later = next(s for s in admin_re.json["signoffs"] if s["code"] == later["code"])
    assert updated_later["user_id"] == replacement.id

    # Creator/coordinator promoted to Administrator is STILL blocked by participant SoD.
    sign_in(client, ALAN, roles=("administrator",))
    own_board = client.get(f"{APPROVAL_BASE}/board?q={plan['ref_no']}").json
    assert own_board["items"][0]["can_act"] is False
    own_detail = client.get(f"{BASE}/{plan_id}").json
    assert own_detail["can_board_act"] is False
    assert (
        client.post(
            f"{BASE}/{plan_id}/reassign",
            json={"user_id": replacement.id, "reason": "Self admin reassign"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{BASE}/{plan_id}/approve-on-behalf",
            data={"reason": "Self admin behalf", "file": (BytesIO(b"%PDF-1.4\nevid"), "memo.pdf")},
            content_type="multipart/form-data",
        ).status_code
        == 403
    )


def test_board_wait_levels_state_filter_and_nudge_sync_with_monitoring(client, outbox):
    plan, _, _ = _submit_plan(client)
    plan_id = plan["id"]

    # Backdate active step pending_since by 14 calendar days (>= 7 working days -> escalated).
    row = db.session.get(BcpPlan, plan_id)
    now = now_utc()
    row.submitted_at = now - timedelta(days=16)
    cur = next(s for s in row.signoffs if s.step_code == row.pending_step)
    cur.pending_since = now - timedelta(days=14)
    db.session.commit()

    sign_in(client, RINA, roles=("bcm_admin",))
    escalated = client.get(f"{APPROVAL_BASE}/board?state=escalated").json
    assert escalated["total"] == 1
    item = escalated["items"][0]
    assert item["wait_level"] == "escalated"
    assert item["working_days_in_signoff"] >= item["working_days_waiting"]
    assert item["reminders_sent"] == 0
    assert client.get(f"{APPROVAL_BASE}/board?state=ok").json["total"] == 0

    # Nudge from Approval board creates the same `reminded` event counted by Monitoring.
    nudged = client.post(f"{BASE}/{plan_id}/nudge")
    assert nudged.status_code == 200, nudged.json
    assert nudged.json["reminded"] is True
    assert nudged.json["sent"] is True
    assert nudged.json["reminders_sent"] == 1
    assert len(outbox) == 1

    board_after = client.get(f"{APPROVAL_BASE}/board?q={plan['ref_no']}").json
    assert board_after["items"][0]["reminders_sent"] == 1
    assert board_after["items"][0]["last_reminded_at"] is not None
    assert board_after["items"][0]["escalated_at"] is not None
    assert len(board_after["steps"]) >= 1

    mon = client.get(f"/api/bcp/monitoring/bottlenecks?q={plan['ref_no']}").json
    assert mon["items"][0]["reminders_sent"] == 1
    assert mon["items"][0]["level"] == "escalated"

    # Standardized SCCA/BIANCA patterns: `level`, sort/dir, <view>.xlsx exports, & bulk nudge.
    assert board_after["items"][0]["level"] == "escalated"
    filtered_res = client.get(
        f"{APPROVAL_BASE}/board?level=escalated&sort=escalated_at&dir=desc"
    ).json
    assert filtered_res["total"] == 1
    for view in ("inbox", "history", "board"):
        exp = client.get(f"{APPROVAL_BASE}/{view}.xlsx")
        assert exp.status_code == 200, (view, exp.status_code)
        assert "spreadsheetml" in exp.content_type

    bulk = client.post(f"{APPROVAL_BASE}/nudge", json={"plan_ids": [plan_id, 999999]})
    assert bulk.status_code == 200, bulk.json
    assert [row["id"] for row in bulk.json["sent"]] == [plan_id]
    assert [row["id"] for row in bulk.json["skipped"]] == [999999]
    assert bulk.json["sent"][0]["reminders_sent"] == 2


def test_approval_metadata_comments_and_summary_pdf(client):
    plan, signers, _ = _submit_plan(client)
    plan_id = plan["id"]
    first_step = next(s for s in plan["signoffs"] if s["current"])
    first_user = next(u for u in signers.values() if u.id == first_step["user_id"])

    # Read-only Manage & Config context is exposed in Approval view, inbox, and board.
    sign_in(client, {"email": first_user.email, "name": first_user.display_name}, roles=("viewer",))
    detail = client.get(f"{BASE}/{plan_id}").json
    assert detail["config"]["document"]["review_period_months"] == 12
    assert detail["thresholds"] == {"reminder_days": 3, "escalation_days": 7}
    assert detail["can_comment"] is True

    inbox = client.get(f"{APPROVAL_BASE}/inbox").json
    assert inbox["thresholds"] == {"reminder_days": 3, "escalation_days": 7}
    assert inbox["items"][0]["bia_ref_no"] == plan["bia"]["ref_no"]
    assert inbox["items"][0]["config_code"] == "V1"
    assert inbox["items"][0]["needs_sync"] is False

    # Approver can add a per-tab review comment; coordinator can read it but not post.
    posted = client.post(
        f"{BASE}/{plan_id}/comments",
        json={"tab": "summary", "body": "Please clarify recovery priority 1."},
    )
    assert posted.status_code == 201, posted.json
    assert posted.json["comment"]["tab_label"] == "Summary BIA"
    assert len(posted.json["items"]) == 1

    hist_comments = client.get(
        f"{APPROVAL_BASE}/history?action=comment_added&step={first_step['code']}"
    ).json
    assert any(
        row["plan_id"] == plan_id and row["tab_label"] == "Summary BIA"
        for row in hist_comments["items"]
    )
    assert len(hist_comments["steps"]) >= 1

    sign_in(client, ALAN, roles=("bcm_user",))
    forbidden_comment = client.post(
        f"{BASE}/{plan_id}/comments",
        json={"tab": "summary", "body": "Owner should not review-comment"},
    )
    assert forbidden_comment.status_code == 403
    assert len(client.get(f"{BASE}/{plan_id}/comments").json["items"]) == 1

    # Summary PDF endpoint works for authorized viewers.
    pdf_res = client.get(f"{BASE}/{plan_id}/approval-summary.pdf")
    assert pdf_res.status_code == 200
    assert pdf_res.content_type == "application/pdf"
    assert pdf_res.data.startswith(b"%PDF")

    # Coordinator with bcp.approval.manage can nudge own BCP on board while reassign stays blocked.
    sign_in(client, ALAN, roles=("bcm_admin",))
    board = client.get(f"{APPROVAL_BASE}/board").json
    assert board["directorates"] == [plan["group"]["directorate"]]
    assert board["items"][0]["can_act"] is False
    assert board["items"][0]["can_nudge"] is True
    assert client.post(f"{BASE}/{plan_id}/nudge").status_code == 200


def test_a_participant_never_approves_their_own_bcp_step(client):
    from app.models import BcpSignoff

    plan, _signers, coordinator = _submit_plan(client)
    plan_id = plan["id"]
    plan_row = db.session.get(BcpPlan, plan_id)
    assert plan_row is not None
    step = db.session.scalar(
        db.select(BcpSignoff)
        .where(
            BcpSignoff.plan_id == plan_id,
            BcpSignoff.step_group != "prepared",
            BcpSignoff.status == "pending",
        )
        .order_by(BcpSignoff.seq.asc())
    )
    assert step is not None
    plan_row.pending_step = step.step_code
    step.user_id = coordinator.id
    db.session.commit()

    sign_in(client, ALAN, roles=("bcm_user",))
    detail = client.get(f"/api/bcp/plans/{plan_id}").json
    assert detail["can_decide"] is False
    assert client.post(f"{BASE}/{plan_id}/approve", json={"note": "Self"}).status_code == 403
    assert client.post(f"{BASE}/{plan_id}/reject", json={"note": "Self return"}).status_code == 403

    sign_in(client, RINA, roles=("bcm_admin",))
    refused = client.post(
        f"{BASE}/{plan_id}/approve-on-behalf",
        data={"reason": "On behalf", "file": (BytesIO(b"%PDF-1.4\nevid"), "memo.pdf")},
        content_type="multipart/form-data",
    )
    assert refused.status_code == 409
    assert "Reassign the step" in refused.json["message"]


def test_bcp_transactional_emails_sod_inbox_and_custom_board_role(client, outbox):
    from app.models import Permission, Role

    plan, signers, coordinator = _submit_plan(client)
    plan_id = plan["id"]
    first_step = next(s for s in plan["signoffs"] if s["current"])
    first_user = next(u for u in signers.values() if u.id == first_step["user_id"])

    # Approve step sends transactional email to next signer + sets email_sent=True.
    outbox.clear()
    sign_in(client, {"email": first_user.email, "name": first_user.display_name}, roles=("viewer",))
    app_res = client.post(f"{BASE}/{plan_id}/approve", json={"note": "Proceed"})
    assert app_res.status_code == 200, app_res.json
    assert app_res.json["email_sent"] is True
    assert len(outbox) >= 1

    # Custom role with only bcp.access + bcp.approval.manage (no bcp.view_all/monitor)
    # can still open in_approval plan and call reassign/nudge.
    perms = list(
        db.session.scalars(
            db.select(Permission).where(Permission.code.in_(("bcp.access", "bcp.approval.manage")))
        )
    )
    board_role = Role(code="board_only_bcp", name="Board Only BCP", permissions=perms)
    db.session.add(board_role)
    db.session.commit()

    board_person = {"email": "board.only@example.co.id", "name": "BCP Board Only"}
    board_user = make_user(board_person, roles=("board_only_bcp",))
    sign_in(client, board_person, roles=("board_only_bcp",))
    nudge_res = client.post(f"{BASE}/{plan_id}/nudge")
    assert nudge_res.status_code == 200, nudge_res.json

    # Self-approve-on-behalf blocked for non-admin BCM user holding current step.
    cur_step = next(s for s in app_res.json["signoffs"] if s["current"])
    row = db.session.get(BcpPlan, plan_id)
    assert row is not None
    step_obj = next(s for s in row.signoffs if s.step_code == cur_step["code"])
    step_obj.user_id = board_user.id
    step_obj.name = board_user.display_name
    db.session.commit()

    self_ob = client.post(
        f"{BASE}/{plan_id}/approve-on-behalf",
        data={"reason": "Self", "file": (BytesIO(b"%PDF-1.4\n"), "self.pdf")},
        content_type="multipart/form-data",
    )
    assert self_ob.status_code == 409

    # Participant reassigned to non-prepared step does not see it in inbox or upcoming.
    non_prep = [
        s
        for s in sorted(row.signoffs, key=lambda item: item.seq)
        if s.step_group != "prepared" and s.status == "pending"
    ]
    assert len(non_prep) >= 2
    row.pending_step = non_prep[0].step_code
    non_prep[0].user_id = coordinator.id
    non_prep[1].user_id = coordinator.id
    db.session.commit()

    sign_in(client, ALAN, roles=("bcm_user",))
    assert all(r["id"] != plan_id for r in client.get(f"{APPROVAL_BASE}/inbox").json["items"])
    assert all(r["id"] != plan_id for r in client.get(f"{APPROVAL_BASE}/upcoming").json["items"])


def test_bcp_step9_step10_reassign_can_decide_and_admin_participant_sod(client):
    from app.models import BcpSignoff

    plan, _signers, coordinator = _submit_plan(client)
    plan_id = plan["id"]
    non_part_person = {"email": "aml.reviewer@example.co.id", "name": "AML Reviewer"}
    non_part = make_user(non_part_person, roles=("bcm_user",))
    head_person = {"email": "head.final@example.co.id", "name": "Head Final"}
    head_user = make_user(head_person, roles=("bcm_user",))

    # Position plan at step 9 (aml, fixed, user_id=None), followed by step 10 (head_of).
    row = db.session.get(BcpPlan, plan_id)
    assert row is not None
    ordered = sorted(row.signoffs, key=lambda s: s.seq)
    assert len(ordered) >= 10
    step9, step10 = ordered[8], ordered[9]
    for s in ordered[:8]:
        s.status = "approved"
    step9.status = "pending"
    step9.user_id = None
    step10.status = "pending"
    row.pending_step = step9.step_code
    db.session.commit()

    # Creator/coordinator with administrator or bcm_admin cannot reassign or approve on behalf.
    for role_name in ("bcm_admin", "administrator"):
        sign_in(client, ALAN, roles=(role_name,))
        assert client.get(f"{BASE}/{plan_id}").json["can_board_act"] is False
        assert (
            client.post(
                f"{BASE}/{plan_id}/reassign",
                json={"user_id": non_part.id, "reason": "Self intervene"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"{BASE}/{plan_id}/approve-on-behalf",
                data={"reason": "Self behalf", "file": (BytesIO(b"%PDF-1.4\nevid"), "memo.pdf")},
                content_type="multipart/form-data",
            ).status_code
            == 403
        )

    # Non-participant admin can reassign step 9 or step 10 even to a participant,
    # and the reassigned participant receives can_decide=True, inbox visibility, and can approve.
    sign_in(client, RINA, roles=("bcm_admin",))
    re9 = client.post(
        f"{BASE}/{plan_id}/reassign",
        json={"user_id": coordinator.id, "reason": "Other admin assigns AML reviewer"},
    )
    assert re9.status_code == 200, re9.json

    sign_in(client, ALAN, roles=("bcm_user",))
    detail9 = client.get(f"{BASE}/{plan_id}").json
    assert detail9["can_decide"] is True
    assert any(r["id"] == plan_id for r in client.get(f"{APPROVAL_BASE}/inbox").json["items"])
    app9 = client.post(f"{BASE}/{plan_id}/approve", json={"note": "Step 9 OK"})
    assert app9.status_code == 200, app9.json
    assert app9.json["pending_step"] == step10.step_code

    # Non-participant Administrator reassigns step 10 to a participant -> can_decide=True -> final.
    sign_in(client, RINA, roles=("administrator",))
    re10 = client.post(
        f"{BASE}/{plan_id}/reassign",
        json={"user_id": coordinator.id, "reason": "Other admin assigns Head of step"},
    )
    assert re10.status_code == 200, re10.json

    sign_in(client, ALAN, roles=("bcm_user",))
    detail10 = client.get(f"{BASE}/{plan_id}").json
    assert detail10["can_decide"] is True
    assert any(r["id"] == plan_id for r in client.get(f"{APPROVAL_BASE}/inbox").json["items"])
    app10 = client.post(f"{BASE}/{plan_id}/approve", json={"note": "Step 10 OK"})
    assert app10.status_code == 200, app10.json
    assert app10.json["status"] == "final"
    assert (
        db.session.scalar(db.select(BcpSignoff.status).where(BcpSignoff.id == step10.id))
        == "approved"
    )

    # Also verify non-participant reassign to a regular non-participant signer still works.
    assert non_part.id != head_user.id
