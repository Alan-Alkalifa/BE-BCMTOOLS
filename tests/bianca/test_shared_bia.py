"""Cancelled & Shared BIA workflow with parameterized approval steps."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO

from app.extensions import db
from app.models import (
    BiancaAssessment,
    BiancaSharedLink,
    BiancaSignoff,
)
from app.services.bianca import assessments, config, shared
from tests.conftest import ALAN, RINA, make_user, sign_in

BINA = {"email": "bina@example.co.id", "name": "Bina Origin"}
TITO = {"email": "tito@example.co.id", "name": "Tito Target"}
DINA = {"email": "dina@example.co.id", "name": "Dina Head"}


def _bia(
    path: tuple[str, str, str],
    status: str,
    ref_no: str,
    owner,
    *,
    group_head=None,
    bcm_head=None,
    renewal_of_id: int | None = None,
) -> BiancaAssessment:
    row = BiancaAssessment(
        ref_no=ref_no,
        status=status,
        created_by_id=owner.id,
        bcm_coordinator_id=owner.id,
        directorate=path[0],
        sub_directorate=path[1],
        org_group=path[2],
        renewal_of_id=renewal_of_id,
    )
    if status == "in_approval":
        row.pending_role = "group_head"
        row.submitted_at = datetime(2026, 12, 1, 9)
        row.signoffs.append(
            BiancaSignoff(role="bcm_coordinator", status="approved", user_id=owner.id)
        )
        row.signoffs.append(
            BiancaSignoff(
                role="group_head",
                status="pending",
                user_id=group_head.id if group_head else None,
                name=group_head.display_name if group_head else None,
                pending_since=datetime(2026, 12, 1, 9),
            )
        )
    if status == "final":
        row.finalised_at = datetime(2026, 11, 1, 9)
        row.signoffs.append(
            BiancaSignoff(role="bcm_coordinator", status="approved", user_id=owner.id)
        )
        if group_head is not None:
            row.signoffs.append(
                BiancaSignoff(
                    role="group_head",
                    status="approved",
                    user_id=group_head.id,
                    name=group_head.display_name,
                )
            )
        if bcm_head is not None:
            row.signoffs.append(
                BiancaSignoff(
                    role="bcm_head",
                    status="approved",
                    user_id=bcm_head.id,
                    name=bcm_head.display_name,
                )
            )
    db.session.add(row)
    db.session.commit()
    return row


def _set_shared_approval(require_approval: bool, origin_steps: list[str], target_steps: list[str]):
    row = config.active_version()
    if row is None:
        config.seed()
        row = config.active_version()
    assert row is not None
    payload = dict(row.payload or {})
    payload["shared_bia_approval"] = {
        "require_approval": require_approval,
        "origin_steps": origin_steps,
        "target_steps": target_steps,
    }
    row.payload = payload
    db.session.commit()


def test_config_default_and_validation(client):
    config.seed()
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    res = client.get("/api/admin/bianca-config/versions")
    assert res.status_code == 200
    versions = res.get_json()["items"]
    assert versions
    active = versions[0]
    rule = active["payload"]["shared_bia_approval"]
    assert rule["require_approval"] is True
    assert rule["origin_steps"] == []
    assert rule["target_steps"] == ["group_head", "bcm_head"]

    # Create or reuse draft version
    draft_resp = client.post("/api/admin/bianca-config/versions")
    assert draft_resp.status_code == 201
    draft = draft_resp.get_json()

    # Rejects empty steps when require_approval=True
    bad_payload = dict(draft["payload"])
    bad_payload["shared_bia_approval"] = {
        "require_approval": True,
        "origin_steps": [],
        "target_steps": [],
    }
    r_bad = client.put(
        f"/api/admin/bianca-config/versions/{draft['id']}",
        json={
            "revision": draft["revision"],
            "name": draft["name"],
            "notes": "empty check",
            "payload": bad_payload,
        },
    )
    assert r_bad.status_code == 422

    # Accepts bcm_coordinator (Prepared by) in origin_steps
    good_payload = dict(draft["payload"])
    good_payload["shared_bia_approval"] = {
        "require_approval": True,
        "origin_steps": ["bcm_coordinator", "group_head"],
        "target_steps": ["group_head"],
    }
    r_ok = client.put(
        f"/api/admin/bianca-config/versions/{draft['id']}",
        json={
            "revision": draft["revision"],
            "name": draft["name"],
            "notes": "allow prepared by",
            "payload": good_payload,
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["payload"]["shared_bia_approval"]["origin_steps"] == [
        "bcm_coordinator",
        "group_head",
    ]

    # Replacing all default approver step codes preserves valid shared_bia_approval fallback
    replaced_payload = dict(draft["payload"])
    replaced_payload["signoff_steps"] = [
        replaced_payload["signoff_steps"][0],
        {
            "code": "custom_reviewer",
            "title": "Custom Reviewer",
            "required": True,
            "signer_mode": "chosen",
            "user_id": None,
        },
    ]
    r_replaced = client.put(
        f"/api/admin/bianca-config/versions/{draft['id']}",
        json={
            "revision": r_ok.get_json()["revision"],
            "name": draft["name"],
            "notes": "replace steps",
            "payload": replaced_payload,
        },
    )
    assert r_replaced.status_code == 200
    assert r_replaced.get_json()["payload"]["shared_bia_approval"]["target_steps"] == [
        "custom_reviewer"
    ]


def test_same_directorate_and_final_target_restriction(client):
    admin = sign_in(client, ALAN, roles=("administrator",))
    _set_shared_approval(False, [], [])

    origin_draft = _bia(("IT Directorate", "Infra", "Net Ops"), "draft", "BIA-2026-1001", admin)
    same_dir_final = _bia(
        ("IT Directorate", "Apps", "Core Banking"), "final", "BIA-2026-1002", admin
    )
    same_dir_draft = _bia(("IT Directorate", "Apps", "QA"), "draft", "BIA-2026-1003", admin)
    other_dir_final = _bia(
        ("Finance Directorate", "Accounting", "Tax"), "final", "BIA-2026-1004", admin
    )

    r_targets = client.get(f"/api/bianca/assessments/{origin_draft.id}/shared-targets")
    assert r_targets.status_code == 200
    assert [item["id"] for item in r_targets.get_json()["items"]] == [same_dir_final.id]

    # Cancel first without target
    r_cancel = client.post(
        f"/api/bianca/assessments/{origin_draft.id}/cancel",
        json={"reason": "Merged into Core Banking"},
    )
    assert r_cancel.status_code == 200
    link_data = r_cancel.get_json()
    assert link_data["status"] == "pending_decision"

    # Cross-directorate target must fail
    r_cross = client.post(
        f"/api/bianca/shared-links/{link_data['id']}/assign",
        json={"target_assessment_id": other_dir_final.id},
    )
    assert r_cross.status_code == 422

    # Non-final target must fail
    r_non_final = client.post(
        f"/api/bianca/shared-links/{link_data['id']}/assign",
        json={"target_assessment_id": same_dir_draft.id},
    )
    assert r_non_final.status_code == 422


def test_instant_activation_when_approval_disabled_and_close_only_unlink(client):
    admin = sign_in(client, ALAN, roles=("administrator",))
    _set_shared_approval(False, ["group_head"], ["bcm_head"])

    src = _bia(("IT Directorate", "Infra", "Voice Ops"), "in_approval", "BIA-2026-2001", admin)
    tgt = _bia(("IT Directorate", "Infra", "Data Center"), "final", "BIA-2026-2002", admin)

    r_cancel = client.post(
        f"/api/bianca/assessments/{src.id}/cancel",
        json={"reason": "Group consolidated", "target_assessment_id": tgt.id},
    )
    assert r_cancel.status_code == 200
    data = r_cancel.get_json()
    assert data["status"] == "active"
    assert data["target_assessment_id"] == tgt.id

    db.session.refresh(src)
    assert src.status == "cancelled"
    assert all(s.status == "closed" for s in src.signoffs if s.role == "group_head")

    # Unlink returns to queue, then Closed Only works
    r_unlink = client.post(
        f"/api/bianca/shared-links/{data['id']}/unlink",
        json={"note": "Split out again"},
    )
    assert r_unlink.status_code == 200
    assert r_unlink.get_json()["status"] == "unlinked"

    r_close = client.post(
        f"/api/bianca/shared-links/{data['id']}/close-only",
        json={"note": "Group retired"},
    )
    assert r_close.status_code == 200
    assert r_close.get_json()["status"] == "closed_only"


def test_parameterized_approval_chain_visibility_and_renewal_carryover(client):
    admin = sign_in(client, ALAN, roles=("administrator",))
    origin_user = make_user(
        BINA,
        roles=("bcm_user",),
        directorate="Operations",
        sub_directorate="Payments",
        org_group="Legacy Ops",
    )
    origin_head = make_user(RINA, roles=("bcm_user",))
    target_head = make_user(TITO, roles=("bcm_user",))
    corp_head = make_user(DINA, roles=("bcm_user",))

    _set_shared_approval(True, ["group_head"], ["group_head", "bcm_head"])

    origin_draft = _bia(
        ("Operations", "Payments", "Legacy Ops"), "draft", "BIA-2026-3001", origin_user
    )
    target_final = _bia(
        ("Operations", "Payments", "Unified Ops"),
        "final",
        "BIA-2026-3002",
        admin,
        group_head=target_head,
        bcm_head=corp_head,
    )

    # Preview shows unassigned origin step requiring picker, target steps pre-resolved
    r_prev = client.post(
        "/api/bianca/shared-links/preview",
        json={"source_assessment_id": origin_draft.id, "target_assessment_id": target_final.id},
    )
    assert r_prev.status_code == 200
    prev = r_prev.get_json()
    assert prev["require_approval"] is True
    assert [(s["side"], s["role"], s["needs_picker"]) for s in prev["steps"]] == [
        ("origin", "group_head", True),
        ("target", "group_head", False),
        ("target", "bcm_head", False),
    ]

    # Cancel & share with explicit origin signer
    r_cancel = client.post(
        f"/api/bianca/assessments/{origin_draft.id}/cancel",
        json={
            "reason": "Merged into Unified Ops",
            "target_assessment_id": target_final.id,
            "share_note": "Covered by Unified Ops BIA",
            "signers": {"origin:group_head": origin_head.id},
        },
    )
    assert r_cancel.status_code == 200
    link_id = r_cancel.get_json()["id"]
    assert r_cancel.get_json()["status"] == "pending_approval"

    # Origin user cannot see target BIA before activation
    assert not assessments.can_view(target_final, origin_user, ["bcm_user"])

    # Step 1: origin_head approves, target_head sees it in upcoming before step 1, then inbox after
    sign_in(client, RINA, roles=("bcm_user",))
    inbox_1 = client.get("/api/bianca/approvals/inbox").get_json()["items"]
    assert any(item["kind"] == "shared" and item["id"] == link_id for item in inbox_1)

    sign_in(client, TITO, roles=("bcm_user",))
    upcoming_2 = client.get("/api/bianca/approvals/upcoming").get_json()["items"]
    assert any(item["kind"] == "shared" and item["id"] == link_id for item in upcoming_2)

    sign_in(client, RINA, roles=("bcm_user",))
    res_o = client.post(
        f"/api/bianca/approvals/shared/{link_id}/approve", json={"note": "Origin ok"}
    )
    assert res_o.status_code == 200

    # Step 2: target_head approves
    sign_in(client, TITO, roles=("bcm_user",))
    res_t = client.post(
        f"/api/bianca/approvals/shared/{link_id}/approve", json={"note": "Target ok"}
    )
    assert res_t.status_code == 200

    # Step 3: corp_head approves -> activates Shared BIA, keeping Target BIA Final
    sign_in(client, DINA, roles=("bcm_user",))
    r_act = client.post(
        f"/api/bianca/approvals/shared/{link_id}/approve", json={"note": "Final ok"}
    )
    assert r_act.status_code == 200
    assert r_act.get_json()["status"] == "active"

    # Origin user now has read access to Target Final BIA!
    assert assessments.can_view(target_final, origin_user, ["bcm_user"])
    sign_in(client, BINA, roles=("bcm_user",))
    assert client.get(f"/api/bianca/monitoring/assessments/{target_final.id}").status_code == 200

    # Renewal carry-over: when a renewed Target BIA becomes final, link repoints automatically
    renewed_target = _bia(
        ("Operations", "Payments", "Unified Ops"),
        "final",
        "BIA-2026-3002-R1",
        admin,
        renewal_of_id=target_final.id,
    )
    moved = shared.repoint_on_final(target_final.id, renewed_target, admin)
    assert moved == 1
    link = db.session.get(BiancaSharedLink, link_id)
    assert link is not None
    assert link.target_assessment_id == renewed_target.id


def test_reject_returns_link_to_cancelled_queue_without_reopening_draft(client):
    admin = sign_in(client, ALAN, roles=("administrator",))
    approver = make_user(RINA, roles=("bcm_user",))
    _set_shared_approval(True, [], ["group_head"])

    src = _bia(("Retail", "Branch", "Unit A"), "draft", "BIA-2026-4001", admin)
    tgt = _bia(("Retail", "Branch", "Unit B"), "final", "BIA-2026-4002", admin, group_head=approver)

    r_cancel = client.post(
        f"/api/bianca/assessments/{src.id}/cancel",
        json={"reason": "Merged", "target_assessment_id": tgt.id},
    )
    assert r_cancel.status_code == 200
    link_id = r_cancel.get_json()["id"]

    sign_in(client, RINA, roles=("bcm_user",))
    r_rej = client.post(
        f"/api/bianca/approvals/shared/{link_id}/reject",
        json={"note": "Wrong target group"},
    )
    assert r_rej.status_code == 200
    assert r_rej.get_json()["status"] == "rejected"

    db.session.refresh(src)
    assert src.status == "cancelled"

    sign_in(client, ALAN, roles=("administrator",))
    queue = client.get("/api/bianca/monitoring/cancelled-shared?status=rejected").get_json()
    assert [row["id"] for row in queue["items"]] == [link_id]


def test_shared_bia_board_nudge_reassign_and_approve_on_behalf(client):
    admin = sign_in(client, ALAN, roles=("administrator",))
    origin_user = make_user(
        BINA,
        roles=("bcm_user",),
        directorate="Operations",
        sub_directorate="Payments",
        org_group="Legacy Ops",
    )
    origin_head = make_user(RINA, roles=("bcm_user",))
    target_head = make_user(TITO, roles=("bcm_user",))
    corp_head = make_user(DINA, roles=("bcm_user",))
    board_admin = make_user(
        {"email": "board.admin@example.co.id", "name": "Board Admin"},
        roles=("administrator",),
    )

    _set_shared_approval(True, ["group_head"], ["group_head"])

    src = _bia(("Operations", "Payments", "Legacy Ops"), "draft", "BIA-2026-5001", origin_user)
    tgt = _bia(
        ("Operations", "Payments", "Unified Ops"),
        "final",
        "BIA-2026-5002",
        admin,
        group_head=target_head,
    )

    sign_in(client, ALAN, roles=("administrator",))
    r_cancel = client.post(
        f"/api/bianca/assessments/{src.id}/cancel",
        json={
            "reason": "Merged",
            "target_assessment_id": tgt.id,
            "signers": {"origin:group_head": origin_head.id},
        },
    )
    assert r_cancel.status_code == 200
    link_id = r_cancel.get_json()["id"]

    # Submitter/canceller can nudge on board, but cannot reassign or approve on behalf (SoD).
    board_self = client.get("/api/bianca/approvals/board").get_json()
    row_self = next(
        item
        for item in board_self["items"]
        if item.get("kind") == "shared" and item["id"] == link_id
    )
    assert row_self["can_act"] is False

    # Switch to another administrator who did not submit/cancel this Shared BIA.
    sign_in(
        client,
        {"email": "board.admin@example.co.id", "name": "Board Admin"},
        roles=("administrator",),
    )

    # Board shows the shared link with steps, can_act=True, and unique side:role keys.
    board = client.get("/api/bianca/approvals/board").get_json()
    row = next(
        item for item in board["items"] if item.get("kind") == "shared" and item["id"] == link_id
    )
    assert row["can_act"] is True
    assert [s["key"] for s in row["steps"]] == ["origin:group_head", "target:group_head"]
    assert row["reminders_sent"] == 0

    # Nudge current approver (and verify once-per-day guard).
    r_nudge = client.post(f"/api/bianca/approvals/shared/{link_id}/nudge")
    assert r_nudge.status_code == 200
    r_nudge_again = client.post(f"/api/bianca/approvals/shared/{link_id}/nudge")
    assert r_nudge_again.status_code == 409

    board_after_nudge = client.get("/api/bianca/approvals/board").get_json()
    row_after = next(
        item
        for item in board_after_nudge["items"]
        if item.get("kind") == "shared" and item["id"] == link_id
    )
    assert row_after["reminders_sent"] == 1

    # Submitter/canceller is blocked from reassigning (403); non-participant admin succeeds (200).
    sign_in(client, ALAN, roles=("administrator",))
    r_forbidden = client.post(
        f"/api/bianca/approvals/shared/{link_id}/reassign",
        json={
            "user_id": corp_head.id,
            "reason": "Origin approver on leave",
            "role": "origin:group_head",
        },
    )
    assert r_forbidden.status_code == 403

    sign_in(
        client,
        {"email": "board.admin@example.co.id", "name": "Board Admin"},
        roles=("administrator",),
    )
    r_reassign = client.post(
        f"/api/bianca/approvals/shared/{link_id}/reassign",
        json={
            "user_id": corp_head.id,
            "reason": "Origin approver on leave",
            "role": "origin:group_head",
        },
    )
    assert r_reassign.status_code == 200
    assert r_reassign.get_json()["current_step"]["user_id"] == corp_head.id

    # Reassign resets current step reminder counter so bulk nudge can remind the new signer once.
    r_bulk = client.post(
        "/api/bianca/approvals/nudge",
        json={"assessment_ids": [], "shared_link_ids": [link_id]},
    )
    assert r_bulk.status_code == 200
    bulk_json = r_bulk.get_json()
    assert len(bulk_json["sent"]) + len(bulk_json["failed"]) == 1

    # Approve on behalf with PDF evidence advances to target:group_head, then activates.
    pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"
    r_ob_1 = client.post(
        f"/api/bianca/approvals/shared/{link_id}/approve-on-behalf",
        data={"reason": "Approved via memo", "file": (BytesIO(pdf), "approval.pdf")},
        content_type="multipart/form-data",
    )
    assert r_ob_1.status_code == 200
    assert r_ob_1.get_json()["status"] == "pending_approval"
    assert r_ob_1.get_json()["current_step"]["user_id"] == target_head.id

    r_ob_2 = client.post(
        f"/api/bianca/approvals/shared/{link_id}/approve-on-behalf",
        data={"reason": "Target head approved via email", "file": (BytesIO(pdf), "target.pdf")},
        content_type="multipart/form-data",
    )
    assert r_ob_2.status_code == 200
    assert r_ob_2.get_json()["status"] == "active"

    link = db.session.get(BiancaSharedLink, link_id)
    assert link is not None and link.signoffs[0].on_behalf_by_id == board_admin.id
