"""BIA: organization changes flag running BIAs Need Update on rename/move, or Cancel when closed.
Cancelled BIAs stay read-only for reference; Need Update BIAs stay active for review/update."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import AuditEvent, BiancaAssessment, BiancaSignoff
from app.services.bianca import approval, monitoring
from tests.conftest import ALAN, RINA, make_user, sign_in

API = "/api/masterdata/organization"
NET = ("Bank", "Ops", "Net")
PAY = ("Bank", "Ops", "Pay")
OTHER = ("Bank", "Retail", "Cards")


def unit(path):
    return {"directorate": path[0], "sub_directorate": path[1], "org_group": path[2]}


def bia_at(path, status, ref_no, owner, signer=None):
    row = BiancaAssessment(ref_no=ref_no, status=status, created_by_id=owner.id, **unit(path))
    if status == "in_approval":
        row.pending_role = "group_head"
        row.submitted_at = datetime(2026, 12, 1, 9)
        row.signoffs.append(BiancaSignoff(role="bcm_coordinator", status="approved"))
        row.signoffs.append(
            BiancaSignoff(
                role="group_head",
                status="pending",
                user_id=signer.id if signer else None,
                pending_since=datetime(2026, 12, 1, 9),
            )
        )
    if status == "final":
        row.finalised_at = datetime(2026, 11, 1, 9)
    db.session.add(row)
    db.session.commit()
    return row.id


@pytest.fixture
def admin(client):
    owner = sign_in(client, ALAN, roles=("administrator",))
    parents = (("Bank", "", ""), ("Bank", "Ops", ""), ("Bank", "Retail", ""))
    for path in (*parents, NET, PAY, OTHER):
        assert client.post(API, json=unit(path)).status_code == 201
    return client, owner


def test_a_rename_flags_running_bias_below_it_as_need_update(admin):
    client, owner = admin
    signer = make_user(RINA)
    draft = bia_at(NET, "draft", "BIA-2026-0001", owner)
    waiting = bia_at(PAY, "in_approval", "BIA-2026-0002", owner, signer)
    final = bia_at(PAY, "final", "BIA-2026-0003", owner)
    elsewhere = bia_at(OTHER, "draft", "BIA-2026-0004", owner)
    assert [row["id"] for row in approval.inbox(signer)] == [waiting]

    body = {
        "previous": {"directorate": "Bank", "sub_directorate": "Ops", "org_group": ""},
        "current": {"directorate": "Bank", "sub_directorate": "Operations", "org_group": ""},
        "effective_date": "2026-12-05",
        "reference": "SK-12/2026",
    }
    assert client.post(f"{API}/changes", json=body).status_code == 201

    rows = {i: db.session.get(BiancaAssessment, i) for i in (draft, waiting, final, elsewhere)}
    assert rows[draft].status == "draft" and rows[waiting].status == "in_approval"
    assert rows[final].status == "final" and rows[elsewhere].status == "draft"
    assert rows[draft].needs_update is True and rows[waiting].needs_update is True
    assert rows[final].needs_update is True and rows[elsewhere].needs_update is False
    # The BIA keeps the path it was made with.
    assert rows[draft].sub_directorate == "Ops"
    reason = rows[draft].needs_update_reason
    assert reason == "Organization change: Bank / Ops renamed on 05 Dec 2026 (SK-12/2026)"
    assert rows[waiting].pending_role == "group_head"
    assert [step.status for step in rows[waiting].signoffs] == ["approved", "pending"]
    assert rows[waiting].events[-1].action == "need_update"
    assert rows[waiting].events[-1].note == reason
    assert [row["id"] for row in approval.inbox(signer)] == [waiting]
    audited = db.session.scalars(
        db.select(AuditEvent.target_id).where(AuditEvent.event == "bianca.need_update_flagged")
    ).all()
    assert sorted(audited) == sorted([draft, waiting, final])


def test_closing_a_group_cancels_its_bia_and_a_new_unit_changes_nothing(admin):
    client, owner = admin
    draft = bia_at(NET, "draft", "BIA-2026-0001", owner)
    other = bia_at(PAY, "draft", "BIA-2026-0002", owner)
    new_unit = {"current": unit(("Bank", "Ops", "New"))}
    assert client.post(f"{API}/changes", json=new_unit).status_code == 201
    assert db.session.get(BiancaAssessment, draft).status == "draft"

    assert client.post(f"{API}/changes", json={"previous": unit(NET)}).status_code == 201
    assert db.session.get(BiancaAssessment, draft).status == "cancelled"
    assert "Bank / Ops / Net closed" in db.session.get(BiancaAssessment, draft).invalid_reason
    assert db.session.get(BiancaAssessment, other).status == "draft"


def test_a_cancelled_bia_is_read_only_and_listed_with_its_reason(admin):
    client, owner = admin
    draft = bia_at(NET, "draft", "BIA-2026-0001", owner)
    assert client.post(f"{API}/changes", json={"previous": unit(NET)}).status_code == 201

    saved = client.put(f"/api/bianca/assessments/{draft}", json=unit(NET))
    assert saved.status_code == 409
    assert "cancelled" in saved.json["message"].lower()
    assert client.post(f"/api/bianca/assessments/{draft}/submit").status_code in (403, 409)

    listed = client.get("/api/bianca/assessments", query_string={"status": "cancelled"}).json
    row = next(item for item in listed["items"] if item["id"] == draft)
    assert row["status"] == "cancelled"
    assert row["invalid_reason"].startswith("Organization change: Bank / Ops / Net closed")
    assert row["next_tone"] == "neutral"
    assert client.get(f"/api/bianca/assessments/{draft}").json["status"] == "cancelled"
    events = client.get(f"/api/bianca/assessments/{draft}").json["events"]
    assert events[-1]["label"] == "Cancelled after an organization change"

    # Manage lists drafts; cancelled assessments are excluded from active drafts.
    other = bia_at(PAY, "draft", "BIA-2026-0002", owner)
    manage = {"status": "draft", "scope": "manage"}
    drafts = client.get("/api/bianca/assessments", query_string=manage).json["items"]
    assert [item["id"] for item in drafts] == [other]


def test_monitoring_shows_a_cancelled_bia_apart_from_the_running_ones():
    bia = BiancaAssessment(status="cancelled")
    assert monitoring._status_ui(bia) == "cancelled"
    assert monitoring._std_status(bia, None) == ("final", "Final", "cancelled", "Cancelled")
    item = {"status_group": "final", "status_detail": "cancelled", "raw_status": "cancelled"}
    group = {"group": {"directorate": "", "sub_directorate": "", "name": "", "code": ""}}

    def shown(state):
        return monitoring._assessment_matches(item, group, monitoring.Filters(state=state))

    assert shown("cancelled") and not shown("open") and not shown("draft_group")
    assert not shown("in_signoff")


def test_rename_or_move_flags_final_bia_as_need_update_and_update_workflow_completes(admin):
    from datetime import date

    from app.services.bianca import assessments

    client, _admin = admin
    group_owner = make_user(
        {"email": "net-owner@example.co.id", "name": "Net Owner"},
        roles=("bcm_user", "bia_user"),
        **unit(NET),
    )
    final_id = bia_at(NET, "final", "BIA-2026-0010", group_owner)

    # Rename Net -> Network Core with require_bia_update (default True).
    body = {
        "previous": unit(NET),
        "current": unit(("Bank", "Ops", "Network Core")),
        "effective_date": "2026-12-06",
        "reference": "SK-19/2026",
    }
    res = client.post(f"{API}/changes", json=body)
    assert res.status_code == 201, res.json

    final_row = db.session.get(BiancaAssessment, final_id)
    assert final_row.status == "final"
    assert final_row.needs_update is True
    assert final_row.needs_update_reason == (
        "Organization change: Bank / Ops / Net renamed on 06 Dec 2026 (SK-19/2026)"
    )

    # Overview and filtered assessments list reflect Need Update cleanly.
    ov = client.get("/api/bianca/monitoring/overview").json
    assert ov["cards"]["need_update"] == 1
    filtered = client.get(
        "/api/bianca/monitoring/assessments", query_string={"state": "need_update"}
    ).json
    assert [it["id"] for it in filtered["items"]] == [final_id]

    # Even if HR already moved a Group member to the new path, they can see & start update.
    new_member = {"email": "net-new@example.co.id", "name": "Net New Member"}
    make_user(
        new_member,
        roles=("bcm_user", "bia_user"),
        **unit(("Bank", "Ops", "Network Core")),
    )
    sign_in(client, new_member, roles=("bcm_user", "bia_user"))
    detail = client.get(f"/api/bianca/monitoring/assessments/{final_id}").json
    assert detail["status_detail"] == "need_update"
    assert detail["status_detail_label"] == "Need Update"
    assert detail["needs_update"] is True
    assert detail["can_start_update"] is True

    started = client.post(f"/api/bianca/assessments/{final_id}/start-update")
    assert started.status_code == 201, started.json
    draft = started.json
    assert draft["ref_no"] == "BIA-2026-0010-R1"
    assert draft["assessment_reason"] == "org_change"
    assert draft["org_group"] == "Network Core"
    assert draft["renewal_of"]["id"] == final_id

    # next_ref_no still generates sequential 2026 numbers cleanly despite -R1 present.
    assert assessments.next_ref_no(date(2026, 12, 11)) == "BIA-2026-0011"

    # While -R1 is open, the old Final BIA stays active and points to update_draft.
    still_need = client.get(f"/api/bianca/monitoring/assessments/{final_id}").json
    assert still_need["status"] == "approved"
    assert still_need["needs_update"] is True
    assert still_need["update_draft"]["id"] == draft["id"]
    assert still_need["can_start_update"] is False

    # Completing approval on -R1 automatically clears needs_update on the source Final BIA.
    approver = make_user(
        {"email": "approver-upd@example.co.id", "name": "Approver Upd"},
        roles=("bcm_user",),
        **unit(("Bank", "Ops", "Network Core")),
    )
    draft_row = db.session.get(BiancaAssessment, draft["id"])
    draft_row.status = "in_approval"
    draft_row.pending_role = "bcm_head"
    draft_row.signoffs.append(BiancaSignoff(role="bcm_head", status="pending", user_id=approver.id))
    db.session.commit()
    approval.approve(draft_row, approver, "Approved org update")
    db.session.commit()

    db.session.refresh(final_row)
    assert draft_row.status == "final"
    assert final_row.needs_update is False


def test_require_bia_update_false_and_closed_do_not_flag_need_update(admin):
    client, owner = admin
    final_net = bia_at(NET, "final", "BIA-2026-0021", owner)
    final_pay = bia_at(PAY, "final", "BIA-2026-0022", owner)

    # Minor rename with require_bia_update=False leaves needs_update False.
    res = client.post(
        f"{API}/changes",
        json={
            "previous": unit(NET),
            "current": unit(("Bank", "Ops", "Net Fix")),
            "require_bia_update": False,
        },
    )
    assert res.status_code == 201
    assert db.session.get(BiancaAssessment, final_net).needs_update is False

    # Closing a unit does NOT mark its Final BIA as Need Update (remains Expired).
    assert client.post(f"{API}/changes", json={"previous": unit(PAY)}).status_code == 201
    assert db.session.get(BiancaAssessment, final_pay).needs_update is False


def test_manual_need_update_flag_and_clear_by_bcm_admin(admin):
    client, owner = admin
    final_id = bia_at(NET, "final", "BIA-2026-0030", owner)

    regular = {"email": "reg-user@example.co.id", "name": "Regular User"}
    make_user(regular, roles=("bcm_user",), **unit(NET))
    sign_in(client, regular, roles=("bcm_user",))
    denied = client.post(
        f"/api/bianca/monitoring/assessments/{final_id}/need-update",
        json={"needs_update": True, "reason": "Test"},
    )
    assert denied.status_code == 403

    sign_in(client, RINA, roles=("bcm_admin",))
    flagged = client.post(
        f"/api/bianca/monitoring/assessments/{final_id}/need-update",
        json={"needs_update": True, "reason": "Coordinator & approver rotated"},
    )
    assert flagged.status_code == 200
    assert flagged.json["needs_update"] is True
    assert flagged.json["needs_update_reason"] == "Coordinator & approver rotated"

    cleared = client.post(
        f"/api/bianca/monitoring/assessments/{final_id}/need-update",
        json={"needs_update": False},
    )
    assert cleared.status_code == 200
    assert cleared.json["needs_update"] is False


def test_assessment_detail_includes_organization_unit_and_changes(admin):
    client, owner = admin
    signer = make_user(RINA, roles=("bcm_user", "bia_user"), **unit(NET))
    waiting = bia_at(NET, "in_approval", "BIA-2026-0040", owner, signer)

    before = client.get(f"/api/bianca/assessments/{waiting}").json
    assert before["organization_unit"]["exists"] is True
    assert before["organization_unit"]["path_changed"] is False
    initial_count = len(before["org_changes"])
    assert initial_count >= 1
    assert all(ev["kind"] == "new" for ev in before["org_changes"])

    # Rename parent Sub directorate Ops -> Operations while BIA is in_approval.
    res = client.post(
        f"{API}/changes",
        json={
            "previous": {"directorate": "Bank", "sub_directorate": "Ops", "org_group": ""},
            "current": {"directorate": "Bank", "sub_directorate": "Operations", "org_group": ""},
            "effective_date": "2026-12-08",
            "reference": "SK-APPROVAL-01",
        },
    )
    assert res.status_code == 201, res.json

    # Assessment detail (used by Approval and Manage) exposes org_changes + live unit state.
    after_rename = client.get(f"/api/bianca/assessments/{waiting}").json
    assert after_rename["status"] == "in_approval"
    assert after_rename["needs_update"] is True
    assert len(after_rename["org_changes"]) == initial_count + 1
    assert any(
        ev["kind"] == "rename" and ev["reference"] == "SK-APPROVAL-01"
        for ev in after_rename["org_changes"]
    )

    # A new in_approval BIA for the renamed unit also carries prior history in its detail payload.
    renewed_waiting = bia_at(
        ("Bank", "Operations", "Net"), "in_approval", "BIA-2026-0041", owner, signer
    )
    detail = client.get(f"/api/bianca/assessments/{renewed_waiting}").json
    assert detail["status"] == "in_approval"
    assert detail["organization_unit"]["exists"] is True
    assert detail["organization_unit"]["sub_directorate"] == "Operations"
    renamed = next(ev for ev in detail["org_changes"] if ev["reference"] == "SK-APPROVAL-01")
    assert renamed["previous"]["sub_directorate"] == "Ops"
    assert renamed["current"]["sub_directorate"] == "Operations"
