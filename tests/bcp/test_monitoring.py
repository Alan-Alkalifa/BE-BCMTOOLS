"""BCP > Monitoring: the status groups (as BIA Monitoring), the lists and who may see them."""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import BcpEvent, BcpPlan, BcpSignoff, BiancaAssessment
from app.services.bcp import config as bcp_config
from app.services.scca.workdays import now_utc
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/bcp/monitoring"
OTHER = ("Operations, Technology, Analytics & AI", "Central Operations", "Payment Operations")


@pytest.fixture
def setup(client):
    bcp_config.seed()
    db.session.commit()
    coordinator = sign_in(client, ALAN, roles=("bcm_user",))
    return client, coordinator


def new_plan(client, coordinator, **bia) -> BcpPlan:
    made = make_final_bia(coordinator, **bia)
    response = client.post("/api/bcp/plans", json={"bia_id": made.id})
    assert response.status_code == 201, response.json
    return db.session.get(BcpPlan, response.json["id"])


def as_admin(client):
    return sign_in(client, RINA, roles=("bcm_admin",))


def rows(client, **query):
    response = client.get(f"{BASE}/register", query_string=query)
    assert response.status_code == 200, response.json
    return response.json["items"]


def test_group_waiting_for_its_first_bcp(setup):
    client, coordinator = setup
    make_final_bia(coordinator)
    # A Group without a business critical function needs no BCP.
    make_final_bia(
        coordinator, group=OTHER, ref_no="BIA-2026-0002", functions=(("Arsip", "1 day", ()),)
    )
    as_admin(client)
    items = rows(client)
    assert [(r["kind"], r["status_detail"], r["org_group"]) for r in items] == [
        ("not_started", "waiting_submission", "Trade Operations")
    ]
    cards = client.get(f"{BASE}/overview").json["cards"]
    assert cards["waiting_submission"] == 1 and cards["not_started"] == 1


def test_draft_then_approval_then_escalated(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    as_admin(client)
    assert rows(client)[0]["status_detail"] == "waiting_submission"
    assert rows(client)[0]["kind"] == "plan"

    plan.status = "in_approval"
    plan.submitted_at = now_utc()
    plan.pending_step = "rcu_head"
    plan.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rcu_head",
            step_group="approval",
            title="RCU Head",
            signer_mode="chosen",
            name="Signer",
            status="pending",
            pending_since=now_utc(),
        )
    )
    db.session.commit()
    row = rows(client)[0]
    assert row["status_group"] == "in_approval" and row["status_detail"] == "waiting_approval"
    assert row["status_detail_label"] == "Waiting for Approval by RCU Head"
    assert row["level"] == "ok"

    plan.signoffs[0].pending_since = now_utc() - timedelta(days=21)
    db.session.commit()
    waiting = client.get(f"{BASE}/bottlenecks").json
    assert waiting["total"] == 1
    assert waiting["items"][0]["status_detail"] == "escalated"
    assert waiting["items"][0]["level"] == "escalated"
    assert client.get(f"{BASE}/overview").json["cards"]["escalated"] == 1
    assert [r["ref_no"] for r in rows(client, state="in_signoff")] == [plan.ref_no]
    assert rows(client, state="draft_group") == []


def test_rejected_draft_needs_then_is_in_revision(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    rejected_at = now_utc() - timedelta(hours=2)
    plan.events.append(BcpEvent(action="rejected", created_at=rejected_at))
    db.session.commit()
    as_admin(client)
    assert rows(client)[0]["status_detail"] == "need_revision"
    plan.events.append(BcpEvent(action="saved", created_at=rejected_at + timedelta(hours=1)))
    db.session.commit()
    assert rows(client)[0]["status_detail"] == "in_revision"


def finalise(plan: BcpPlan, bia_days_ago: int) -> None:
    """Final BCP whose source BIA became final `bia_days_ago` days ago (the BCP follows it)."""
    bia = db.session.get(BiancaAssessment, plan.bia_assessment_id)
    bia.finalised_at = now_utc() - timedelta(days=bia_days_ago)
    plan.status, plan.finalised_at = "final", now_utc() - timedelta(days=bia_days_ago - 5)
    db.session.commit()


def test_final_in_renewal_follows_the_bia(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    # The BIA was final 350 days ago: its renewal (12 months) is due within 30 days, so is the BCP.
    finalise(plan, 350)
    as_admin(client)
    row = rows(client)[0]
    assert row["status_group"] == "in_renewal" and row["status_detail"] == "due_30"
    bia = db.session.get(BiancaAssessment, plan.bia_assessment_id)
    assert row["renewal_date"] == (bia.finalised_at + timedelta(days=365)).date().isoformat()
    renewals = client.get(f"{BASE}/renewals").json
    assert renewals["total"] == 1 and renewals["counts"]["due_30"] == 1

    finalise(plan, 30)
    assert rows(client)[0]["status_detail"] == "full_approved"

    plan.status = "superseded"
    db.session.commit()
    details = {r["status_detail"] for r in rows(client)}
    # The superseded BCP is Expired; the Group needs a BCP again (Waiting for Submission Task).
    assert details == {"expired", "waiting_submission"}


def test_final_bcp_behind_a_renewed_bia(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    finalise(plan, 300)
    make_final_bia(coordinator, ref_no="BIA-2026-0009", finalised_at=now_utc())
    as_admin(client)
    row = rows(client)[0]
    assert row["bia_renewed"] is True and row["needs_sync"] is True
    assert row["latest_bia_ref_no"] == "BIA-2026-0009"
    assert [r["ref_no"] for r in rows(client, state="needs_sync")] == [plan.ref_no]


def test_filters_and_org_values(setup):
    client, coordinator = setup
    new_plan(client, coordinator)
    make_final_bia(
        coordinator, group=OTHER, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 21)
    )
    as_admin(client)
    assert len(rows(client)) == 2
    assert [r["org_group"] for r in rows(client, org_group="Payment Operations")] == [
        "Payment Operations"
    ]
    assert [r["kind"] for r in rows(client, state="not_started")] == ["not_started"]
    assert len(rows(client, q="trade")) == 1
    values = client.get(f"{BASE}/org-values").json
    assert values["groups"] == ["Payment Operations", "Trade Operations"]


RETAIL = ("Retail Banking", "Branch Network", "ATM Operations")
BUDI = {"email": "budi@example.co.id", "name": "Budi"}


def test_every_bcp_user_opens_monitoring_scoped(setup):
    """Bug report 4 Dec: the menu shows for the User role; each sees their own (as BIA)."""
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    budi = make_user(BUDI, roles=("bcm_user",))
    make_final_bia(budi, group=RETAIL, ref_no="BIA-2026-0002")
    # bcm_user (bcp.access): only the Groups they coordinate.
    assert [r["org_group"] for r in rows(client)] == ["Trade Operations"]
    assert client.get(f"{BASE}/overview").json["cards"]["total"] == 1
    assert client.get(f"{BASE}/export.xlsx").status_code == 200
    assert client.post(f"{BASE}/bottlenecks/remind", json={"ids": [plan.id]}).status_code == 403
    # viewer: opens it, nothing of theirs, no export.
    sign_in(client, {"email": "v@example.co.id", "name": "V"}, roles=("viewer",))
    assert client.get(f"{BASE}/register").json["total"] == 0
    assert client.get(f"{BASE}/export.xlsx").status_code == 403
    # BCM management (bcp.view_all): every BCP, and opens it read-only.
    sign_in(client, RINA, roles=("bcm_management",))
    assert {r["org_group"] for r in rows(client)} == {"Trade Operations", "ATM Operations"}
    opened = client.get(f"/api/bcp/plans/{plan.id}")
    assert opened.status_code == 200 and opened.json["permissions"]["can_edit"] is False


def test_menu_is_for_every_bcp_user(app):
    from app.models import Menu

    menu = db.session.scalar(db.select(Menu).where(Menu.code == "bcp.monitoring"))
    assert menu.permission.code == "bcp.access"


def test_scope_by_directorate_and_signer(setup, app):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    budi = make_user(BUDI, roles=("bcm_user",))
    make_final_bia(budi, group=RETAIL, ref_no="BIA-2026-0002")
    from app.services.bcp import monitoring

    def seen(user, *codes):
        return sorted(
            r["org_group"]
            for r in monitoring.load_rows(monitoring.Filters(user=user, permissions=list(codes)))
        )

    # bcp.monitor without bcp.view_all: one's own directorate, whoever coordinates it.
    ops = make_user(
        {"email": "ops@example.co.id", "name": "Ops"},
        roles=("viewer",),
        directorate="Operations, Technology, Analytics & AI",
    )
    assert seen(ops, "bcp.access", "bcp.monitor") == ["Trade Operations"]
    assert seen(ops, "bcp.access", "bcp.view_all") == ["ATM Operations", "Trade Operations"]
    assert seen(budi, "bcp.access") == ["ATM Operations"]
    # A signer of a BCP sees it too.
    plan.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rcu_head",
            step_group="approval",
            title="RCU Head",
            signer_mode="chosen",
            user_id=budi.id,
            status=None,
        )
    )
    db.session.commit()
    assert seen(budi, "bcp.access") == ["ATM Operations", "Trade Operations"]


def test_export(setup):
    client, coordinator = setup
    new_plan(client, coordinator)
    as_admin(client)
    for view in ("register", "renewals", "bottlenecks"):
        response = client.get(f"{BASE}/export.xlsx", query_string={"view": view})
        assert response.status_code == 200
        assert response.data[:2] == b"PK"


def test_remind_signer_and_renewal(setup, outbox):
    client, coordinator = setup
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    waiting = new_plan(client, coordinator)
    waiting.status, waiting.submitted_at, waiting.pending_step = (
        "in_approval",
        now_utc(),
        "rcu_head",
    )
    waiting.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rcu_head",
            step_group="approval",
            title="RCU Head",
            signer_mode="chosen",
            user_id=signer.id,
            name="Signer",
            status="pending",
            pending_since=now_utc(),
        )
    )
    final = new_plan(client, coordinator, group=OTHER, ref_no="BIA-2026-0002")
    finalise(final, 370)
    db.session.commit()

    # bcm_management monitors but doesn't send reminders.
    sign_in(client, {"email": "mgmt@example.co.id", "name": "Mgmt"}, roles=("bcm_management",))
    assert client.post(f"{BASE}/bottlenecks/remind", json={"ids": [waiting.id]}).status_code == 403

    as_admin(client)
    sent = client.post(f"{BASE}/bottlenecks/remind", json={"ids": [waiting.id, final.id]}).json
    assert [r["reminders_sent"] for r in sent["reminded"]] == [1]
    assert [r["id"] for r in sent["skipped"]] == [final.id]
    assert outbox[-1]["To"] == "signer@example.co.id"
    assert "waiting for your approval" in outbox[-1]["Subject"]
    assert client.get(f"{BASE}/bottlenecks").json["items"][0]["reminders_sent"] == 1

    sent = client.post(f"{BASE}/renewals/remind", json={"ids": [final.id]}).json
    assert [r["id"] for r in sent["reminded"]] == [final.id]
    assert "Overdue BCP review" in outbox[-1]["Subject"]
    assert outbox[-1]["To"] == ALAN["email"]
    assert client.get(f"{BASE}/renewals").json["items"][0]["renewal_notices"] == 1
    assert client.post(f"{BASE}/renewals/remind", json={"ids": []}).status_code == 422


def test_group_id_from_the_organization_master(setup):
    from app.models import OrganizationUnit

    client, coordinator = setup
    new_plan(client, coordinator)
    db.session.add(
        OrganizationUnit(
            directorate="Operations, Technology, Analytics & AI",
            sub_directorate="Central Operations",
            org_group="Trade Operations",
            code="GRP-TRO-01",
        )
    )
    db.session.commit()
    as_admin(client)
    assert rows(client)[0]["group_code"] == "GRP-TRO-01"
