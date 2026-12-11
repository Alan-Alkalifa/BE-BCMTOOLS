"""BIA: an organization change makes the running BIAs at and below the unit Invalid (D19); a
final BIA keeps its validity. An invalid BIA is read-only, out of approval, and still listed."""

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


def test_a_rename_makes_the_running_bias_below_it_invalid(admin):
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
    assert rows[draft].status == "invalid" and rows[waiting].status == "invalid"
    assert rows[final].status == "final" and rows[elsewhere].status == "draft"
    # The BIA keeps the path it was made with.
    assert rows[draft].sub_directorate == "Ops"
    reason = rows[draft].invalid_reason
    assert reason == "Organization change: Bank / Ops renamed on 05 Dec 2026 (SK-12/2026)"
    assert rows[waiting].pending_role is None
    assert [step.status for step in rows[waiting].signoffs] == ["approved", "closed"]
    assert rows[waiting].events[-1].action == "invalidated"
    assert rows[waiting].events[-1].note == reason
    assert approval.inbox(signer) == []
    audited = db.session.scalars(
        db.select(AuditEvent.target_id).where(AuditEvent.event == "bianca.invalidated")
    ).all()
    assert sorted(audited) == sorted([draft, waiting])


def test_closing_a_group_makes_its_bia_invalid_and_a_new_unit_changes_nothing(admin):
    client, owner = admin
    draft = bia_at(NET, "draft", "BIA-2026-0001", owner)
    other = bia_at(PAY, "draft", "BIA-2026-0002", owner)
    new_unit = {"current": unit(("Bank", "Ops", "New"))}
    assert client.post(f"{API}/changes", json=new_unit).status_code == 201
    assert db.session.get(BiancaAssessment, draft).status == "draft"

    assert client.post(f"{API}/changes", json={"previous": unit(NET)}).status_code == 201
    assert db.session.get(BiancaAssessment, draft).status == "invalid"
    assert "Bank / Ops / Net closed" in db.session.get(BiancaAssessment, draft).invalid_reason
    assert db.session.get(BiancaAssessment, other).status == "draft"


def test_an_invalid_bia_is_read_only_and_listed_with_its_reason(admin):
    client, owner = admin
    draft = bia_at(NET, "draft", "BIA-2026-0001", owner)
    assert client.post(f"{API}/changes", json={"previous": unit(NET)}).status_code == 201

    saved = client.put(f"/api/bianca/assessments/{draft}", json=unit(NET))
    assert saved.status_code == 409
    assert "invalid after an organization change" in saved.json["message"]
    assert client.post(f"/api/bianca/assessments/{draft}/submit").status_code in (403, 409)

    listed = client.get("/api/bianca/assessments", query_string={"status": "invalid"}).json
    row = next(item for item in listed["items"] if item["id"] == draft)
    assert row["status"] == "invalid"
    assert row["invalid_reason"].startswith("Organization change: Bank / Ops / Net closed")
    assert row["next_tone"] == "error"
    assert client.get(f"/api/bianca/assessments/{draft}").json["status"] == "invalid"
    events = client.get(f"/api/bianca/assessments/{draft}").json["events"]
    assert events[-1]["label"] == "Invalid after an organization change"

    # Manage: the drafts with the invalid ones; an older frontend (no `include`) the drafts only.
    other = bia_at(PAY, "draft", "BIA-2026-0002", owner)
    manage = {"status": "draft", "scope": "manage"}
    both = client.get("/api/bianca/assessments", query_string={**manage, "include": "invalid"})
    assert {item["id"] for item in both.json["items"]} == {draft, other}
    drafts = client.get("/api/bianca/assessments", query_string=manage).json["items"]
    assert [item["id"] for item in drafts] == [other]


def test_monitoring_shows_an_invalid_bia_apart_from_the_running_ones():
    bia = BiancaAssessment(status="invalid")
    assert monitoring._status_ui(bia) == "invalid"
    assert monitoring._std_status(bia, None) == ("invalid", "Invalid", "invalid", "Invalid")
    item = {"status_group": "invalid", "status_detail": "invalid", "raw_status": "invalid"}
    group = {"group": {"directorate": "", "sub_directorate": "", "name": "", "code": ""}}

    def shown(state):
        return monitoring._assessment_matches(item, group, monitoring.Filters(state=state))

    assert shown("invalid") and not shown("open") and not shown("draft_group")
    assert not shown("final_group") and not shown("in_signoff")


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
    after_invalid = client.get(f"/api/bianca/assessments/{waiting}").json
    assert after_invalid["status"] == "invalid"
    assert len(after_invalid["org_changes"]) == initial_count + 1
    assert any(
        ev["kind"] == "rename" and ev["reference"] == "SK-APPROVAL-01"
        for ev in after_invalid["org_changes"]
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
