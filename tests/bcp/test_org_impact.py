"""BCP > Manage: an organization change makes the running BCPs below it Invalid (D39, D50); a BCP
whose Group's latest final BIA has no business critical function is "No longer required"."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import BcpPlan, BcpSignoff
from app.services.bcp import config as bcp_config
from app.services.bcp import plans
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, make_user, sign_in

API = "/api/masterdata/organization"
NET = ("Bank", "Ops", "Net")
PAY = ("Bank", "Ops", "Pay")
OTHER = ("Bank", "Retail", "Cards")


def unit(path):
    return {"directorate": path[0], "sub_directorate": path[1], "org_group": path[2]}


@pytest.fixture
def admin(client):
    bcp_config.seed()
    db.session.commit()
    for n, path in enumerate((NET, PAY, OTHER)):
        make_user({"email": f"u{n}@example.co.id", "name": f"User {n}"}, **unit(path))
    sign_in(client, ALAN, roles=("administrator",))
    return client


def plan_at(path, status, ref_no):
    row = BcpPlan(ref_no=ref_no, name=path[2], status=status, **unit(path))
    if status == "in_approval":
        row.pending_step = "rtf_lead"
        row.signoffs.append(
            BcpSignoff(
                seq=1,
                step_code="rtf_lead",
                step_group="prepared",
                title="Disiapkan oleh: Ketua RTF",
                signer_mode="plan_role",
                required=True,
                status="pending",
            )
        )
    db.session.add(row)
    db.session.commit()
    return row.id


def test_structure_change_invalidates_running_bcps_below(admin):
    draft = plan_at(NET, "draft", "BCP-2026-0001")
    waiting = plan_at(PAY, "in_approval", "BCP-2026-0002")
    final = plan_at(PAY, "final", "BCP-2026-0003")
    elsewhere = plan_at(OTHER, "draft", "BCP-2026-0004")
    body = {
        "previous": {"directorate": "Bank", "sub_directorate": "Ops", "org_group": ""},
        "current": {"directorate": "Bank", "sub_directorate": "Operations", "org_group": ""},
        "reference": "SK-12/2026",
    }
    assert admin.post(f"{API}/changes", json=body).status_code == 201
    rows = {i: db.session.get(BcpPlan, i) for i in (draft, waiting, final, elsewhere)}
    assert rows[draft].status == "invalid" and rows[waiting].status == "invalid"
    assert rows[final].status == "final" and rows[elsewhere].status == "draft"
    reason = rows[draft].invalid_reason
    assert "Bank / Ops" in reason and "renamed" in reason and "SK-12/2026" in reason
    assert rows[waiting].pending_step is None
    assert [s.status for s in rows[waiting].signoffs] == ["closed"]
    assert rows[draft].events[-1].action == "invalidated"


def test_invalid_bcp_is_read_only_and_group_waits_again(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, group=NET)
    plan = plans.create(bia.id, user)
    plan.status, plan.invalid_reason = "invalid", "Bank / Ops renamed"
    db.session.commit()
    body = client.get(f"/api/bcp/plans/{plan.id}").json
    assert body["invalid_reason"] == "Bank / Ops renamed"
    saved = client.put(
        f"/api/bcp/plans/{plan.id}/summary", json={"revision": body["revision"], "name": "X"}
    )
    assert saved.status_code == 403
    assert [item["bia_id"] for item in plans.eligible(user)] == [bia.id]


def test_no_longer_required_when_the_latest_bia_has_no_critical_function(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    first = make_final_bia(user, group=NET, finalised_at=datetime(2026, 1, 5))
    plan = plans.create(first.id, user)
    assert plans.no_longer_required(plan) is None
    make_final_bia(
        user,
        group=NET,
        ref_no="BIA-2026-0009",
        finalised_at=datetime(2026, 11, 25),
        functions=(("Laporan", "1 day", ()),),
    )
    found = plans.no_longer_required(plan)
    assert found is not None and found["bia_ref_no"] == "BIA-2026-0009"
    body = client.get(f"/api/bcp/plans/{plan.id}").json
    assert body["no_longer_required"]["bia_ref_no"] == "BIA-2026-0009"
    listed = client.get("/api/bcp/plans").json["items"][0]
    assert listed["no_longer_required"] is True


def test_manage_list_shows_in_approval_and_invalid(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    ids = []
    for n, (path, status) in enumerate(
        ((NET, "in_approval"), (PAY, "invalid"), (OTHER, "cancelled"))
    ):
        bia = make_final_bia(user, group=path, ref_no=f"BIA-2026-000{n + 1}")
        plan = plans.create(bia.id, user)
        plan.status = status
        db.session.commit()
        ids.append(plan.id)
    items = client.get("/api/bcp/plans").json["items"]
    assert {item["id"]: item["status"] for item in items} == {
        ids[0]: "in_approval",
        ids[1]: "invalid",
    }
    statuses = {item["id"]: item["next_step"] for item in items}
    assert statuses[ids[0]] == "Waiting for approval"


def test_invalidation_reads_the_latest_plan_and_signoffs(app):
    """A Submit committed after the hook's transaction first read the BCP must still be closed."""
    from datetime import date
    from types import SimpleNamespace

    from app.services.bcp import org_impact

    plan_id = plan_at(NET, "draft", "BCP-2026-0001")
    plan = db.session.get(BcpPlan, plan_id)
    assert plan.signoffs == [] and plan.pending_step is None  # loaded, as the hook's snapshot
    db.session.execute(
        db.text(
            "INSERT INTO bcp_signoffs (plan_id, seq, step_code, step_group, title, signer_mode,"
            " required, status) VALUES (:id, 1, 'rtf_lead', 'prepared', 'Ketua RTF',"
            " 'plan_role', 1, 'pending')"
        ),
        {"id": plan_id},
    )
    db.session.execute(
        db.text(
            "UPDATE bcp_plans SET status = 'in_approval', pending_step = 'rtf_lead' WHERE id = :id"
        ),
        {"id": plan_id},
    )
    change = SimpleNamespace(
        id=None,
        kind="rename",
        prev_directorate="Bank",
        prev_sub_directorate="Ops",
        prev_org_group="",
        effective_date=date(2026, 11, 28),
        reference=None,
        recorded_by_id=None,
    )
    org_impact.structure_changed(change)
    db.session.commit()
    db.session.expire_all()
    plan = db.session.get(BcpPlan, plan_id)
    assert plan.status == "invalid" and plan.pending_step is None
    assert [s.status for s in plan.signoffs] == ["closed"]


def test_step_code_columns_fit_the_configuration_codes():
    # schemas/bcp/config.Code allows 40 characters.
    assert BcpSignoff.__table__.c.step_code.type.length == 40
    assert BcpPlan.__table__.c.pending_step.type.length == 40


def test_invalidation_bumps_the_revision_and_saving_says_why(client):
    bcp_config.seed()
    db.session.commit()
    for n, path in enumerate((NET,)):
        make_user({"email": f"u{n}@example.co.id", "name": f"User {n}"}, **unit(path))
    user = sign_in(client, ALAN, roles=("bcm_user",))
    plan = plans.create(make_final_bia(user, group=NET).id, user)
    body = client.get(f"/api/bcp/plans/{plan.id}").json
    from app.services.bianca import org_changes

    org_changes.record(("Bank", "Ops", ""), ("Bank", "Operations", ""), actor=user)
    db.session.commit()
    after = client.get(f"/api/bcp/plans/{plan.id}").json
    assert after["status"] == "invalid" and after["revision"] == body["revision"] + 1
    saved = client.put(
        f"/api/bcp/plans/{plan.id}/summary", json={"revision": body["revision"], "name": "X"}
    )
    assert saved.status_code == 403 and "invalid" in saved.json["message"]
    submitted = client.post(f"/api/bcp/plans/{plan.id}/submit", json={"revision": 1})
    assert "invalid" in submitted.json["message"]


def test_a_directorate_change_invalidates_every_running_bcp_under_it(admin):
    draft = plan_at(NET, "draft", "BCP-2026-0001")
    waiting = plan_at(OTHER, "in_approval", "BCP-2026-0002")
    final = plan_at(PAY, "final", "BCP-2026-0003")
    body = {
        "previous": {"directorate": "Bank", "sub_directorate": "", "org_group": ""},
        "current": {"directorate": "Bank Niaga", "sub_directorate": "", "org_group": ""},
    }
    assert admin.post(f"{API}/changes", json=body).status_code == 201
    statuses = [db.session.get(BcpPlan, i).status for i in (draft, waiting, final)]
    assert statuses == ["invalid", "invalid", "final"]
