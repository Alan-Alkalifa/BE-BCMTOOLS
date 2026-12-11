from datetime import UTC, datetime, timedelta
from io import BytesIO

import openpyxl
import pytest

from app.extensions import db
from app.models import (
    Application,
    BiancaApprovalEvent,
    BiancaAssessment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    BiancaSignoff,
    OrganizationUnit,
    RaLocation,
)
from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP_A = {
    "directorate": "Operations & IT",
    "sub_directorate": "IT Infrastructure",
    "org_group": "Core Banking Operations",
}


@pytest.fixture
def monitoring_setup(app, client):
    user = make_user(ALAN, roles=("bcm_admin",), **GROUP_A)
    sign_in(client, ALAN, roles=("bcm_admin",))

    loc = RaLocation(
        name="Graha CIMB Niaga",
        code="HO-0001",
        kind="head_office",
        address="Jl. Jend. Sudirman Kav. 58",
        city="Jakarta Selatan",
    )
    app_row = Application(
        application_code="RIB",
        application_name="Retail Internet Banking",
        rto_hours="4 hrs",
        rpo="LST",
    )
    db.session.add_all([loc, app_row])
    db.session.flush()

    now = datetime.now(UTC).replace(tzinfo=None)
    # 1. Final BIA from 400 days ago -> overdue renewal
    final_bia = BiancaAssessment(
        ref_no="BIA-2025-0001",
        directorate=GROUP_A["directorate"],
        sub_directorate=GROUP_A["sub_directorate"],
        org_group=GROUP_A["org_group"],
        group_description="Core banking settlement and RTGS",
        main_location_id=loc.id,
        main_floor="12th Floor",
        recovery_strategy="Split Operations for BAU Activities",
        bcm_coordinator="Alan Alkalifa",
        bcm_coordinator_nik="EMP-001",
        bcm_coordinator_email=ALAN["email"],
        bcm_alternate="Rina Putri",
        staff_senior=1,
        staff_middle=3,
        staff_manager=8,
        staff_non_staff=12,
        ra_considers_bc=True,
        ra_tools="ORMS",
        ra_controls_included=True,
        ra_completed=True,
        status="final",
        created_by_id=user.id,
        created_at=now - timedelta(days=405),
        submitted_at=now - timedelta(days=402),
        finalised_at=now - timedelta(days=400),
    )
    db.session.add(final_bia)
    db.session.flush()

    fn = BiancaFunction(
        assessment_id=final_bia.id,
        seq=1,
        name="RTGS High Value Settlement",
        loss=[5_000_000_000, 10_000_000_000, 0, 0, 0, 0, 0, 0],
        regulatory_scores=[3, 3, 3, 3, 3, 3, 3, 3],
        customer_scores=[2, 3, 3, 3, 3, 3, 3, 3],
        suggested_mtd="4 hours",
        expected_mtd="2 hours",
        category="Business Critical",
        planned_capacity="100%",
        total_staff=24,
        staff_required=16,
        recovery_level="100%",
        alt_site_strategy="Dedicated BCP Site",
        seats_current=12,
        seats_required=16,
        vital_record="Daily RTGS Ledger",
        vital_record_location="BSD DRC Vault",
        frequency="Daily",
        critical_timings="14:00 - 16:30 WIB",
        critical_activity="BI-RTGS Cut-off Settlement",
    )
    db.session.add(fn)
    db.session.flush()

    db.session.add(
        BiancaItDependency(
            function_id=fn.id,
            seq=1,
            application_id=app_row.id,
            application_name=app_row.application_name,
            rto="4 hrs",
            rpo="LST",
            workaround="No",
            backlog_hours=1,
            system_usage="Full Dependency",
            gaps="RTO 4h exceeds Expected MTD 2h",
            daat_hours=-3,
        )
    )
    db.session.add(
        BiancaDependency(
            function_id=fn.id,
            seq=1,
            up_name="Treasury Front Office",
            up_capacity="100%",
            up_mtd="2 hours",
            up_sla="Yes",
            up_outsourced="No",
            up_material="Yes",
        )
    )

    # 2. In-approval BIA for a second group -> shows up in bottlenecks
    pending_bia = BiancaAssessment(
        ref_no="BIA-2026-0002",
        directorate="Operations & IT",
        sub_directorate="Digital Banking",
        org_group="Digital Channels Group",
        status="in_approval",
        pending_role="group_head",
        created_by_id=user.id,
        created_at=now - timedelta(days=10),
        submitted_at=now - timedelta(days=8),
    )
    db.session.add(pending_bia)
    db.session.flush()
    db.session.add(
        BiancaSignoff(
            assessment_id=pending_bia.id,
            role="group_head",
            name="Budi Santoso",
            designation="Group Head Digital",
            status="pending",
            pending_since=now - timedelta(days=8),
            reminders_sent=2,
        )
    )
    db.session.commit()
    return {"final_id": final_bia.id, "pending_id": pending_bia.id}


def test_monitoring_overview_and_org_values(client, monitoring_setup):
    ov = client.get("/api/bianca/monitoring/overview").json
    assert ov["cards"]["groups"] == 2
    assert ov["cards"]["assessed"] == 1
    assert ov["cards"]["in_signoff"] == 1
    assert ov["cards"]["overdue_renewals"] == 1
    ex_counts = [item["groups"] for item in ov["by_existing_status"]]
    assert ex_counts == sorted(ex_counts, reverse=True)
    op_counts = [item["groups"] for item in ov["by_open_status"]]
    assert op_counts == sorted(op_counts, reverse=True)
    assert ov["cards"]["business_critical"] == 1

    orgs = client.get("/api/bianca/monitoring/org-values").json
    assert "Operations & IT" in orgs["directorates"]
    assert "Core Banking Operations" in orgs["groups"]


def test_monitoring_register_and_history(client, monitoring_setup):
    reg = client.get("/api/bianca/monitoring/register").json
    assert reg["total"] == 2
    core_row = next(r for r in reg["items"] if r["group"]["name"] == "Core Banking Operations")
    assert core_row["group_status"] == "approved"
    assert core_row["group_status_label"] == "Final"
    assert core_row["group_users"][0]["name"] == ALAN["name"]
    assert core_row["group_users"][0]["directorate"] == GROUP_A["directorate"]
    assert core_row["group_users"][0]["sub_directorate"] == GROUP_A["sub_directorate"]

    # Directorate-level D-1 user in a separate unit should still surface in `directorate_users`.
    dir_head = make_user(
        {"email": "dir.ops@example.com", "name": "Darma Director"},
        roles=("bcm_user",),
        directorate=GROUP_A["directorate"],
        sub_directorate="OTAAI Office Sub",
        org_group="OTAAI Office",
    )
    dir_head.org_level = "D-1"
    db.session.commit()
    reg_with_dir = client.get("/api/bianca/monitoring/register").json
    core_row_2 = next(
        r for r in reg_with_dir["items"] if r["group"]["name"] == "Core Banking Operations"
    )
    assert any(u["name"] == "Darma Director" for u in core_row_2["directorate_users"])
    assert core_row["approved"]["highest_category"] == "Business Critical"
    assert core_row["approved"]["shortest_mtd"] == "2 hours"
    pending_row = next(r for r in reg["items"] if r["group"]["name"] == "Digital Channels Group")
    assert pending_row["group_status"] == "in_signoff"
    assert pending_row["group_status_label"] == "In approval"

    hist = client.get(f"/api/bianca/monitoring/history?group_id={core_row['group']['id']}").json
    assert hist["total"] == 1
    assert hist["items"][0]["mark"] == "current"


def test_monitoring_renewals_and_generate(client, monitoring_setup):
    ren = client.get("/api/bianca/monitoring/renewals").json
    assert ren["counts"]["overdue"] == 1
    assert ren["total"] == 1

    gen = client.post(
        "/api/bianca/monitoring/renewals/generate",
        json={"ids": [monitoring_setup["final_id"]]},
    )
    assert gen.status_code == 200
    body = gen.json
    assert len(body["created"]) == 1
    assert body["created"][0]["renews"] == "BIA-2025-0001"

    # Calling generate a second time skips because a draft is now open for the group.
    again = client.post(
        "/api/bianca/monitoring/renewals/generate",
        json={"ids": [monitoring_setup["final_id"]]},
    ).json
    assert len(again["skipped"]) == 1


def test_monitoring_bottlenecks_and_detail_and_export(client, monitoring_setup):
    bot = client.get("/api/bianca/monitoring/bottlenecks").json
    assert bot["total"] == 1
    assert bot["items"][0]["ref_no"] == "BIA-2026-0002"
    assert bot["items"][0]["step"] == "group_head"
    assert bot["items"][0]["coordinator"] == "Alan Alkalifa"

    steps = client.get("/api/bianca/monitoring/step-averages").json
    assert len(steps["items"]) == 3

    detail = client.get(f"/api/bianca/monitoring/assessments/{monitoring_setup['final_id']}").json
    assert detail["ref_no"] == "BIA-2025-0001"
    assert detail["created_by"] == ALAN["name"]
    assert detail["group_users"][0]["name"] == ALAN["name"]
    assert detail["highest_category"] == "Business Critical"
    assert detail["ra_questionnaire"]["total_staff"] == 24
    assert detail["functions"][0]["it_dependencies"][0]["daat"] == "-3 hours"

    xlsx = client.get("/api/bianca/monitoring/export.xlsx")
    assert xlsx.status_code == 200
    assert xlsx.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    from io import BytesIO

    import openpyxl

    wb = openpyxl.load_workbook(BytesIO(xlsx.data))
    ws = wb.active
    assert ws["A1"].value == "BIA Monitoring Register"
    assert ws["A5"].value == "Group"
    assert ws.freeze_panes == "A6"
    assert ws.auto_filter.ref is not None
    headers = [ws.cell(5, col).value for col in range(1, ws.max_column + 1)]
    open_status_col = headers.index("Open Status") + 1
    group_status_col = headers.index("Status") + 1
    status_group_col = headers.index("Status Group") + 1
    group_users_col = headers.index("BIA Users (Group)") + 1
    assert "Assessor" in headers
    assert "BCM Coordinator" not in headers
    assert "Alternate Coordinator" not in headers
    assert ws.column_dimensions["A"].width >= 15
    statuses = [ws.cell(r, open_status_col).value for r in range(6, ws.max_row + 1)]
    assert any(s and ("Waiting for Approval" in s or s == "Escalated") for s in statuses)
    assert "in_signoff" not in statuses
    group_statuses = [ws.cell(r, group_status_col).value for r in range(6, ws.max_row + 1)]
    assert "Overdue" in group_statuses
    assert "In progress (No final BIA)" in group_statuses
    status_groups = [ws.cell(r, status_group_col).value for r in range(6, ws.max_row + 1)]
    assert {"In Approval", "In Renewal"}.issubset(set(status_groups))
    all_users = [ws.cell(r, group_users_col).value for r in range(6, ws.max_row + 1)]
    assert ALAN["name"] in all_users

    ren_xlsx = client.get("/api/bianca/monitoring/export.xlsx?tab=renewals")
    assert ren_xlsx.status_code == 200
    ren_wb = openpyxl.load_workbook(BytesIO(ren_xlsx.data))
    ren_ws = ren_wb.active
    assert ren_ws["A1"].value == "BIA Monitoring Renewals"

    bot_xlsx = client.get("/api/bianca/monitoring/export.xlsx?tab=bottlenecks")
    assert bot_xlsx.status_code == 200
    bot_wb = openpyxl.load_workbook(BytesIO(bot_xlsx.data))
    bot_ws = bot_wb.active
    assert bot_ws["A1"].value == "BIA Approval Bottlenecks"

    all_bia = client.get("/api/bianca/monitoring/assessments").json
    assert all_bia["total"] == 2
    assert {item["ref_no"] for item in all_bia["items"]} == {"BIA-2025-0001", "BIA-2026-0002"}

    all_xlsx = client.get("/api/bianca/monitoring/export.xlsx?tab=assessments")
    assert all_xlsx.status_code == 200
    all_wb = openpyxl.load_workbook(BytesIO(all_xlsx.data))
    all_ws = all_wb.active
    assert all_ws["A1"].value == "BIA Monitoring All BIA"


def test_bianca_reminder_settings_get_and_save(client, monitoring_setup):
    initial = client.get("/api/bianca/settings").json
    assert initial["reminder_after_days"] == 3
    assert initial["escalate_after_days"] == 7

    bad_email = client.put(
        "/api/bianca/settings",
        json={"extra_escalation_emails": ["!@" + ("!." * 500)]},
    )
    assert bad_email.status_code == 422

    saved = client.put(
        "/api/bianca/settings",
        json={
            "reminders_enabled": True,
            "reminder_after_days": 2,
            "reminder_every_days": 1,
            "escalate_after_days": 4,
            "escalate_to_supervisor": True,
            "extra_escalation_emails": ["bcm.team@cimbniaga.co.id"],
            "renewal_notice_days": [90, 30, 14],
            "overdue_repeat_days": 14,
            "window_start_hour": 8,
            "window_end_hour": 18,
        },
    )
    assert saved.status_code == 200
    body = saved.json
    assert body["reminder_after_days"] == 2
    assert body["escalate_after_days"] == 4
    assert body["extra_escalation_emails"] == ["bcm.team@cimbniaga.co.id"]
    assert body["updated_by"] == "Alan Alkalifa"

    run_res = client.post("/api/bianca/settings/run-reminders")
    assert run_res.status_code == 200
    run_body = run_res.json
    assert run_body["escalated"] >= 1
    assert run_body["overdue_notices"] >= 1

    # Automatic escalation & overdue renewal notice must both be recorded in audit_events.
    from app.extensions import db
    from app.models import AuditEvent

    esc_audit = db.session.scalar(
        db.select(AuditEvent).where(
            AuditEvent.event == "bianca.approval_escalated",
            AuditEvent.target_id == monitoring_setup["pending_id"],
        )
    )
    assert esc_audit is not None
    assert esc_audit.detail and esc_audit.detail.get("org_group")

    ren_audit = db.session.scalar(
        db.select(AuditEvent).where(
            AuditEvent.event == "bianca.renewal_notice",
            AuditEvent.target_id == monitoring_setup["final_id"],
        )
    )
    assert ren_audit is not None
    assert ren_audit.detail and ren_audit.detail.get("kind") == "overdue"
    assert isinstance(ren_audit.detail.get("days_left"), int) and ren_audit.detail["days_left"] < 0

    # Manual approval reminder (Monitoring > Approval)
    manual_app = client.post(
        "/api/bianca/monitoring/bottlenecks/remind",
        json={"ids": [monitoring_setup["pending_id"]]},
    )
    assert manual_app.status_code == 200
    assert len(manual_app.json["reminded"]) == 1
    assert manual_app.json["reminded"][0]["reminders_sent"] >= 3

    # Manual renewal reminder (Monitoring > Renewals)
    manual_ren = client.post(
        "/api/bianca/monitoring/renewals/remind",
        json={"ids": [monitoring_setup["final_id"]]},
    )
    assert manual_ren.status_code == 200
    assert len(manual_ren.json["reminded"]) == 1

    # Regular bcm_user cannot change reminder settings or nudge cross-group
    sign_in(client, RINA, roles=("bcm_user",))
    assert client.put("/api/bianca/settings", json={}).status_code == 403
    assert (
        client.post(
            "/api/bianca/monitoring/bottlenecks/remind",
            json={"ids": [monitoring_setup["pending_id"]]},
        ).status_code
        == 403
    )


def test_monitoring_reflects_versioned_bianca_config(client, monitoring_setup, outbox):
    from app.models import BiancaConfigVersion
    from app.services.bianca.defaults import default_payload

    payload = default_payload()
    payload["hours_per_day"] = 8
    payload["staff_grades"].append(
        {
            "code": "specialists",
            "label": "Specialist Support",
            "min_level": 12,
            "max_level": 13,
            "active": True,
            "requires_note": False,
        }
    )
    payload["signoff_steps"] = [
        step for step in payload["signoff_steps"] if step["code"] != "head_of"
    ]
    for step in payload["signoff_steps"]:
        if step["code"] == "group_head":
            step["title"] = "Division Head Custom"

    custom = BiancaConfigVersion(
        code="V2",
        name="Custom hours & personnel",
        status="active",
        slot=None,
        revision=1,
        payload=payload,
    )
    db.session.add(custom)
    db.session.flush()

    pending = db.session.get(BiancaAssessment, monitoring_setup["pending_id"])
    pending.config_version_id = custom.id
    pending.bcm_coordinator_email = ALAN["email"]
    pending.personnel_counts = {
        "staff_senior": 2,
        "staff_middle": 4,
        "staff_manager": 6,
        "staff_non_staff": 10,
        "staff_others": 2,
        "specialists": 5,
    }
    pending.personnel_notes = {"staff_others": "Outsourced ops"}
    fn = BiancaFunction(
        assessment_id=pending.id,
        seq=1,
        name="Custom MTD Function",
        loss=[0] * 8,
        regulatory_scores=[1] * 8,
        customer_scores=[1] * 8,
        suggested_mtd="1 day",
        expected_mtd="1 day",  # 8 hours under V2 instead of 24 hours
        category="Important",
    )
    db.session.add(fn)
    db.session.flush()
    db.session.add(
        BiancaItDependency(
            function_id=fn.id,
            seq=1,
            application_name="Core Payment",
            rto="6 hours",
            rpo="LST",
            workaround="No",
            backlog_hours=0,
            system_usage="Full Dependency",
        )
    )
    db.session.commit()

    detail = client.get(f"/api/bianca/monitoring/assessments/{pending.id}").json
    assert detail["config_version"] == "V2"
    assert detail["current_step_title"] == "Division Head Custom"
    assert detail["functions"][0]["it_dependencies"][0]["daat"] == "2 hours"
    breakdown = {g["code"]: g for g in detail["ra_questionnaire"]["personnel_breakdown"]}
    assert breakdown["specialists"]["label"] == "Specialist Support (U12–U13)"
    assert breakdown["specialists"]["count"] == 5
    assert detail["ra_questionnaire"]["total_staff"] == 29
    assert detail["ra_questionnaire"]["others_note"] == "Outsourced ops"
    assert [s["role"] for s in detail["signoffs"]] == ["bcm_coordinator", "group_head", "bcm_head"]
    assert detail["signoffs"][1]["title"] == "Division Head Custom"

    bot = client.get("/api/bianca/monitoring/bottlenecks").json
    assert bot["items"][0]["step_title"] == "Division Head Custom"

    # Reminder emails should also carry the configured custom step title.
    manual_app = client.post(
        "/api/bianca/monitoring/bottlenecks/remind",
        json={"ids": [pending.id]},
    )
    assert manual_app.status_code == 200
    assert "Division Head Custom" in outbox[-1].get_body(("html",)).get_content()


def test_seed_demo_all_groups_gives_every_group_a_bia(app, client, monitoring_setup):
    from app.services.bianca import demo

    make_user(
        RINA,
        roles=("bcm_user",),
        directorate="Risk Management",
        sub_directorate="Enterprise Risk",
        org_group="Enterprise Risk Management",
    )
    res = app.test_cli_runner().invoke(args=["bianca", "seed-demo", "--all-groups"])
    assert res.exit_code == 0, res.output
    reg = client.get("/api/bianca/monitoring/register").json
    er_row = next(r for r in reg["items"] if r["group"]["name"] == "Enterprise Risk Management")
    assert er_row["assessment_count"] == 1
    assert er_row["group_status"] != "not_started"
    # Second run is idempotent.
    second = demo.seed_all_groups()
    assert second["created"] == []
    # Reset removes only seeded demo BIAs.
    assert demo.reset() == 1


def test_suggested_mtd_trigger_rules():
    from app.services.bianca import calculator as calc
    from app.services.bianca.config import Configuration
    from app.services.bianca.defaults import default_payload

    # Financial loss triggers first at Day 2 (index 2 -> '2 days')
    res = calc.suggested_mtd_trigger(
        [1e9, 2e9, 5e9, 6e9, 7e9, 8e9, 9e9, 10e9],
        [1, 1, 2, 2, 2, 2, 2, 2],
        [1, 1, 1, 1, 1, 1, 1, 1],
    )
    assert res["period_index"] == 2
    assert res["suggested_mtd"] == "2 days"
    assert res["triggers"] == ["loss"]

    # Multiple triggers at Day 1 (index 1 -> '1 day')
    res2 = calc.suggested_mtd_trigger(
        [1e9, 5e9, 6e9, 6e9, 6e9, 6e9, 6e9, 6e9],
        [1, 3, 3, 3, 3, 3, 3, 3],
        [1, 3, 3, 3, 3, 3, 3, 3],
    )
    assert res2["period_index"] == 1
    assert res2["suggested_mtd"] == "1 day"
    assert res2["triggers"] == ["loss", "regulatory", "customer"]

    # Fallback when nothing exceeds threshold
    res3 = calc.suggested_mtd_trigger([0] * 8, [1] * 8, [1] * 8)
    assert res3["period_index"] == 7
    assert res3["suggested_mtd"] == "4 weeks"
    assert res3["triggers"] == []

    # Respects custom parameterized cfg threshold
    payload = default_payload()
    payload["loss_alert_idr"] = 1_000_000_000
    custom_cfg = Configuration(payload, code="V9")
    res4 = calc.suggested_mtd_trigger([2e9] + [2e9] * 7, [1] * 8, [1] * 8, custom_cfg)
    assert res4["period_index"] == 0
    assert res4["suggested_mtd"] == "4 hours"
    assert res4["triggers"] == ["loss"]


def test_monitoring_detail_exposes_triggers_mtd_check_and_guides(client, monitoring_setup):
    res = client.get(f"/api/bianca/monitoring/assessments/{monitoring_setup['final_id']}")
    assert res.status_code == 200
    body = res.json
    assert "guides" in body
    assert body["guides"].get("suggested_mtd")
    assert body["guides"].get("recovery")
    assert body["guides"].get("attestation")
    fn = body["functions"][0]
    assert "computed_suggested_mtd" in fn
    assert "suggested_trigger_index" in fn
    assert "suggested_triggers" in fn
    assert "suggested_mtd_matches" in fn
    assert "expected_within_suggested" in fn
    assert "prioritization_strategy" in fn
    assert "outstanding_strategy" in fn
    assert "equipment" in fn
    assert "description" in fn
    assert "considered_bc" in body["ra_questionnaire"]
    assert "ra_justification_required" in body["ra_questionnaire"]
    assert "scores" in body["impact_reference"]
    assert "expected_mtd" in body["impact_reference"]
    assert "peak_loss" in body["loss_totals"]
    assert "peak_period" in body["loss_totals"]
    assert "events" in body
    assert "org_structure" in body
    assert "peak_loss" in fn
    assert "alt_site_strategy_code" in fn
    if fn["it_dependencies"]:
        assert "is_other" in fn["it_dependencies"][0]
        assert "workaround_gap_required" in fn["it_dependencies"][0]
    if fn["non_it_dependencies"]:
        assert "alignment_warnings" in fn["non_it_dependencies"][0]


def test_monitoring_uses_configured_list_labels(client, monitoring_setup):
    from app.models import BiancaConfigVersion
    from app.services.bianca import config as bianca_config
    from app.services.bianca.defaults import default_payload

    payload = default_payload()
    items = bianca_config.list_items(payload)
    items["periods"][0]["label"] = "0–4 Jam"
    items["suggested_mtd"][0]["label"] = "4 Jam (Kritis)"
    for row in items["dependency_mtd"]:
        if row["code"] == "2 hours":
            row["label"] = "2 Jam"
    for row in items["system_usage"]:
        if row["code"] == "Full Dependency":
            row["label"] = "Ketergantungan Penuh"
    for row in items["yes_no"]:
        if row["code"] == "Yes":
            row["label"] = "Ya"
        elif row["code"] == "No":
            row["label"] = "Tidak"
    payload["list_items"] = items

    custom = BiancaConfigVersion(
        code="V3",
        name="Custom labels",
        status="active",
        slot=None,
        revision=1,
        payload=payload,
    )
    db.session.add(custom)
    db.session.flush()

    final_bia = db.session.get(BiancaAssessment, monitoring_setup["final_id"])
    final_bia.config_version_id = custom.id
    db.session.commit()

    detail = client.get(f"/api/bianca/monitoring/assessments/{final_bia.id}").json
    assert detail["periods"][0] == "0–4 Jam"
    assert detail["shortest_mtd"] == "2 Jam"
    fn = detail["functions"][0]
    assert fn["suggested_mtd"] == "4 Jam (Kritis)"
    assert fn["expected_mtd"] == "2 Jam"
    assert fn["expected_within_suggested"] is True
    assert fn["it_dependencies"][0]["system_usage"] == "Ketergantungan Penuh"
    assert fn["it_dependencies"][0]["workaround"] == "Tidak"
    assert detail["ra_questionnaire"]["considered_bc"] == "Ya"

    groups = client.get("/api/bianca/monitoring/register").json["items"]
    matched = next(g for g in groups if g["approved"] and g["approved"]["id"] == final_bia.id)
    assert matched["approved"]["shortest_mtd"] == "2 Jam"


def test_renewal_detail_and_reminders_use_directory_coordinators(client, monitoring_setup):
    from app.models import User
    from app.services.bianca import reminders as bianca_reminders

    coord = User(
        username="coord_dir",
        email="coord.live@cimbniaga.co.id",
        display_name="Coord Directory",
        employee_id="EMP-9001",
        is_active=True,
    )
    alt = User(
        username="alt_dir",
        email="alt.live@cimbniaga.co.id",
        display_name="Alt Directory",
        employee_id="EMP-9002",
        is_active=True,
    )
    db.session.add_all([coord, alt])
    db.session.flush()

    final_bia = db.session.get(BiancaAssessment, monitoring_setup["final_id"])
    final_bia.bcm_coordinator_id = coord.id
    final_bia.bcm_coordinator = "Old Snapshot Coord"
    final_bia.bcm_coordinator_email = "old.coord@cimbniaga.co.id"
    final_bia.bcm_alternate_id = alt.id
    final_bia.bcm_alternate = "Old Snapshot Alt"
    final_bia.bcm_alternate_email = "old.alt@cimbniaga.co.id"
    db.session.commit()

    # Reminders prefer live email from linked active directory users
    assert bianca_reminders._coordinator_email(final_bia) == "coord.live@cimbniaga.co.id"
    assert bianca_reminders._alternate_emails(final_bia) == ["alt.live@cimbniaga.co.id"]

    # Detail exposes coordinator and alternate directory user IDs
    detail = client.get(f"/api/bianca/monitoring/assessments/{final_bia.id}").json
    assert detail["coordinator"]["id"] == coord.id
    assert detail["alt_coordinator"]["id"] == alt.id

    # Renewal preserves directory links & refreshes from directory instead of overwriting with actor
    gen = client.post(
        "/api/bianca/monitoring/renewals/generate",
        json={"ids": [final_bia.id]},
    )
    assert gen.status_code == 200
    draft_id = gen.json["created"][0]["id"]
    draft = db.session.get(BiancaAssessment, draft_id)
    assert draft.bcm_coordinator_id == coord.id
    assert draft.bcm_coordinator == "Coord Directory"
    assert draft.bcm_coordinator_email == "coord.live@cimbniaga.co.id"
    assert draft.bcm_alternate_id == alt.id
    assert draft.bcm_alternate == "Alt Directory"
    assert draft.bcm_alternate_email == "alt.live@cimbniaga.co.id"

    # Inactive user falls back to stored string email in reminders
    coord.is_active = False
    db.session.commit()
    assert bianca_reminders._coordinator_email(final_bia) == "old.coord@cimbniaga.co.id"


def test_monitoring_directorates_and_detail_hierarchy(client, monitoring_setup):
    from urllib.parse import quote

    from app.services.scca.workdays import now_utc

    # Add a Directorate with &, comma, and slash that is fully compliant (no alerts)
    special_dir = "Operations, Technology & AI / Cloud"
    db.session.add(
        OrganizationUnit(
            directorate=special_dir,
            sub_directorate="Platform & Infra",
            org_group="Cloud Engineering",
            is_active=True,
        )
    )
    compliant = BiancaAssessment(
        ref_no="BIA-2026-9901",
        directorate=special_dir,
        sub_directorate="Platform & Infra",
        org_group="Cloud Engineering",
        status="final",
        finalised_at=now_utc() - timedelta(days=30),
        created_at=now_utc() - timedelta(days=35),
    )
    db.session.add(compliant)
    db.session.flush()
    db.session.add(
        BiancaFunction(
            assessment_id=compliant.id,
            seq=1,
            name="Cloud Ops",
            loss=[0] * 8,
            regulatory_scores=[1] * 8,
            customer_scores=[1] * 8,
            suggested_mtd="4 weeks",
            expected_mtd="1 week",
            category="Important",
        )
    )
    db.session.commit()

    # Default sort: urgent first (overdue / no_final before all-on-track)
    res = client.get("/api/bianca/monitoring/directorates")
    assert res.status_code == 200
    body = res.json
    assert body["total_directorates"] >= 2
    assert body["attention_directorates"] >= 1
    names = [d["name"] for d in body["items"]]
    assert special_dir in names
    # The compliant special_dir has no alerts, so it should appear after urgent ones
    special_row = next(d for d in body["items"] if d["name"] == special_dir)
    assert special_row["severity"] == "ok"
    assert special_row["needs_attention"] is False
    assert special_row["coverage"]["valid_final"] == 1
    assert special_row["coverage"]["total"] == 1
    assert special_row["alerts"] == []

    # attention_only excludes all-on-track directorates
    att = client.get("/api/bianca/monitoring/directorates?attention_only=1").json
    assert all(d["needs_attention"] for d in att["items"])
    assert special_dir not in [d["name"] for d in att["items"]]

    # sort=name orders alphabetically
    by_name = client.get("/api/bianca/monitoring/directorates?sort=name").json["items"]
    alpha_names = [d["name"] for d in by_name if d["name"] != "—"]
    assert alpha_names == sorted(alpha_names, key=str.lower)

    # Detail for special characters directorate
    det_special = client.get(
        f"/api/bianca/monitoring/directorates/detail?name={quote(special_dir, safe='')}"
    )
    assert det_special.status_code == 200
    ds = det_special.json
    assert ds["exists"] is True
    assert ds["name"] == special_dir
    assert ds["needs_action"] == []
    assert len(ds["sub_directorates"]) == 1
    assert ds["sub_directorates"][0]["name"] == "Platform & Infra"
    assert len(ds["sub_directorates"][0]["groups"]) == 1
    assert ds["sub_directorates"][0]["groups"][0]["group"]["name"] == "Cloud Engineering"
    assert any(d["name"] == special_dir for d in ds["directorates"])

    # Detail for a Directorate with overdue/warning exposes needs_action
    urgent_dir = att["items"][0]["name"]
    det_urgent = client.get(
        f"/api/bianca/monitoring/directorates/detail?name={quote(urgent_dir, safe='')}"
    )
    assert det_urgent.status_code == 200
    du = det_urgent.json
    assert len(du["needs_action"]) >= 1
    assert du["summary"]["needs_attention"] is True

    # Missing name returns 422
    bad = client.get("/api/bianca/monitoring/directorates/detail")
    assert bad.status_code == 422


def test_overview_period_filter_limits_monthly_approvals(client, monitoring_setup):
    base = client.get("/api/bianca/monitoring/overview")
    assert base.status_code == 200
    body = base.json
    assert isinstance(body["available_years"], list) and len(body["available_years"]) >= 1
    assert len(body["approved_per_month"]) == 12

    ranged = client.get("/api/bianca/monitoring/overview?from=2026-01-01&to=2026-03-31")
    assert ranged.status_code == 200
    assert [row["month"] for row in ranged.json["approved_per_month"]] == [
        "2026-01",
        "2026-02",
        "2026-03",
    ]
    assert sum(row["assessments"] for row in ranged.json["approved_per_month"]) == 0


def test_monitoring_detail_section_exports_xlsx_and_checks_permissions(client, monitoring_setup):
    final_id = monitoring_setup["final_id"]
    expected_sheets = {
        "details": ["Details & personnel"],
        "impact": ["Impact summary", "Financial loss", "Reg & Cust scores"],
        "dependencies": ["IT dependencies", "Non-IT dependencies", "Dependency notes"],
        "recovery": ["Recovery strategies"],
        "timings": ["Critical timings"],
        "signoff": ["Sign-off & history"],
        "appendix": ["Appendix summary"],
        "all": [
            "Details & personnel",
            "Impact summary",
            "Financial loss",
            "Reg & Cust scores",
            "IT dependencies",
            "Non-IT dependencies",
            "Dependency notes",
            "Recovery strategies",
            "Critical timings",
            "Appendix summary",
            "Sign-off & history",
        ],
    }

    for section, sheet_names in expected_sheets.items():
        res = client.get(f"/api/bianca/monitoring/assessments/{final_id}/export?section={section}")
        assert res.status_code == 200, f"section={section} failed"
        assert res.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        disposition = res.headers.get("Content-Disposition", "")
        assert "BIA-2025-0001-monitoring-" in disposition
        assert disposition.endswith(".xlsx") or '.xlsx"' in disposition
        wb = openpyxl.load_workbook(BytesIO(res.data))
        assert wb.sheetnames == sheet_names

    # Verify key values appear across sections in `all`
    all_res = client.get(f"/api/bianca/monitoring/assessments/{final_id}/export?section=all")
    wb_all = openpyxl.load_workbook(BytesIO(all_res.data))
    details_values = "\n".join(
        str(v)
        for row in wb_all["Details & personnel"].iter_rows(values_only=True)
        for v in row
        if v is not None
    )
    assert "Core Banking Operations" in details_values
    assert "Graha CIMB Niaga" in details_values
    assert "RTGS High Value Settlement" in "\n".join(
        str(v)
        for row in wb_all["Impact summary"].iter_rows(values_only=True)
        for v in row
        if v is not None
    )

    # Dependencies issues_only=1 includes functions with alerts and marks the banner filter
    dep_issues = client.get(
        f"/api/bianca/monitoring/assessments/{final_id}/export?section=dependencies&issues_only=1"
    )
    assert dep_issues.status_code == 200
    wb_issues = openpyxl.load_workbook(BytesIO(dep_issues.data))
    assert wb_issues.sheetnames == ["IT dependencies", "Non-IT dependencies", "Dependency notes"]
    it_banner = str(wb_issues["IT dependencies"].cell(row=1, column=1).value or "")
    assert "With gaps / alerts only" in it_banner
    it_values = "\n".join(
        str(v)
        for row in wb_issues["IT dependencies"].iter_rows(values_only=True)
        for v in row
        if v is not None
    )
    assert "Retail Internet Banking" in it_values

    # Invalid section -> 422
    bad = client.get(f"/api/bianca/monitoring/assessments/{final_id}/export?section=unknown")
    assert bad.status_code == 422

    # Unrelated user in another group without monitor perm -> 404
    outsider = {
        "nik": "EMP-999",
        "name": "Outsider User",
        "email": "outsider@cimbniaga.co.id",
    }
    make_user(
        outsider,
        roles=("bcm_user",),
        directorate="Other",
        sub_directorate="Other",
        org_group="Other",
    )
    sign_in(client, outsider, roles=("bcm_user",))
    denied = client.get(f"/api/bianca/monitoring/assessments/{final_id}/export?section=details")
    assert denied.status_code == 404


def test_monitoring_detail_events_sorted_newest_first(client, monitoring_setup):
    final_id = monitoring_setup["final_id"]
    base = datetime(2026, 11, 14, 11, 0, 0)
    db.session.add_all(
        [
            BiancaApprovalEvent(
                assessment_id=final_id,
                action="submitted",
                created_at=base,
            ),
            BiancaApprovalEvent(
                assessment_id=final_id,
                action="approved",
                created_at=base + timedelta(days=10),
            ),
            BiancaApprovalEvent(
                assessment_id=final_id,
                action="finalised",
                created_at=base + timedelta(days=10),
            ),
        ]
    )
    db.session.commit()

    res = client.get(f"/api/bianca/monitoring/assessments/{final_id}")
    assert res.status_code == 200
    assert [ev["action"] for ev in res.json["events"]] == ["finalised", "approved", "submitted"]


def test_monitoring_overview_by_assessments_counts_each_bia(client, monitoring_setup):
    now = datetime.now(UTC).replace(tzinfo=None)
    # A renewed final BIA in an active group stays Final / Full Approved (not Expired).
    prior_final_bia = BiancaAssessment(
        ref_no="BIA-2024-0001",
        directorate=GROUP_A["directorate"],
        sub_directorate=GROUP_A["sub_directorate"],
        org_group=GROUP_A["org_group"],
        status="final",
        created_at=now - timedelta(days=770),
        submitted_at=now - timedelta(days=767),
        finalised_at=now - timedelta(days=765),
    )
    # A final BIA whose group was deleted / renamed / deactivated in DB becomes Expired.
    missing_group_bia = BiancaAssessment(
        ref_no="BIA-2025-0009",
        directorate="Legacy Directorate",
        sub_directorate="Legacy Sub",
        org_group="Retired Legacy Group",
        status="final",
        created_at=now - timedelta(days=60),
        submitted_at=now - timedelta(days=58),
        finalised_at=now - timedelta(days=55),
    )
    draft_bia = BiancaAssessment(
        ref_no="BIA-2026-0003",
        directorate=GROUP_A["directorate"],
        sub_directorate=GROUP_A["sub_directorate"],
        org_group=GROUP_A["org_group"],
        status="draft",
        created_at=now - timedelta(days=2),
    )
    db.session.add_all([prior_final_bia, missing_group_bia, draft_bia])
    db.session.commit()

    ov_assess = client.get("/api/bianca/monitoring/overview?basis=assessments")
    assert ov_assess.status_code == 200
    body = ov_assess.json
    assert body["basis"] == "assessments"
    # Total assessments = 2 (final_bia + pending_bia) + 3 added = 5 across 3 groups
    assert body["cards"]["assessments"] == 5
    assert body["cards"]["groups"] == 3
    assert body["cards"]["full_approved"] == 1
    assert body["cards"]["expired"] == 1
    assert body["cards"]["overdue_renewals"] == 1
    assert body["cards"]["in_signoff"] == 1
    assert body["cards"]["waiting_submission"] == 1
    assert sum(row["count"] for row in body["by_status_group"]) == 5

    # Renewed prior final BIA of an active group stays Final / Full Approved (year on ref_no).
    prior_detail = client.get(f"/api/bianca/monitoring/assessments/{prior_final_bia.id}").json
    assert prior_detail["status_group"] == "final"
    assert prior_detail["status_detail"] == "full_approved"
    assert prior_detail["status_detail_label"] == "Full Approved"

    # Missing/renamed group final BIA is Expired in detail, assessments list, and register.
    expired_detail = client.get(f"/api/bianca/monitoring/assessments/{missing_group_bia.id}").json
    assert expired_detail["status_group"] == "final"
    assert expired_detail["status_detail"] == "expired"
    assert expired_detail["status_detail_label"] == "Expired"

    final_list = client.get("/api/bianca/monitoring/assessments?state=final_group").json
    assert sorted(row["ref_no"] for row in final_list["items"]) == [
        "BIA-2024-0001",
        "BIA-2025-0009",
    ]
    expired_list = client.get("/api/bianca/monitoring/assessments?state=expired").json
    assert [row["ref_no"] for row in expired_list["items"]] == ["BIA-2025-0009"]
    expired_reg = client.get("/api/bianca/monitoring/register?state=expired").json
    assert [row["group"]["name"] for row in expired_reg["items"]] == ["Retired Legacy Group"]
    assert expired_reg["items"][0]["can_generate"] is False


def test_monitoring_expired_when_org_unit_renamed_or_deactivated(client, monitoring_setup):
    now = datetime.now(UTC).replace(tzinfo=None)
    unit = OrganizationUnit(
        directorate="Operations & IT",
        sub_directorate="IT Infrastructure",
        org_group="Payment Gateway",
        is_active=True,
    )
    db.session.add(unit)
    bia = BiancaAssessment(
        ref_no="BIA-2026-0050",
        directorate=unit.directorate,
        sub_directorate=unit.sub_directorate,
        org_group=unit.org_group,
        status="final",
        created_at=now - timedelta(days=20),
        submitted_at=now - timedelta(days=18),
        finalised_at=now - timedelta(days=15),
    )
    db.session.add(bia)
    db.session.commit()

    # While active in DB, the BIA is Full Approved.
    assert (
        client.get(f"/api/bianca/monitoring/assessments/{bia.id}").json["status_detail"]
        == "full_approved"
    )

    # Renaming the group in DB leaves the old BIA's group absent -> Expired.
    unit.org_group = "Payment Switching"
    db.session.commit()
    assert (
        client.get(f"/api/bianca/monitoring/assessments/{bia.id}").json["status_detail"]
        == "expired"
    )

    # Restoring name then deactivating the unit -> also Expired.
    unit.org_group = "Payment Gateway"
    unit.is_active = False
    db.session.commit()
    assert (
        client.get(f"/api/bianca/monitoring/assessments/{bia.id}").json["status_detail"]
        == "expired"
    )


def test_monitoring_detail_activity_history_and_xlsx_export(client, monitoring_setup):
    from io import BytesIO

    from openpyxl import load_workbook

    from app.models import AuditEvent

    final_id = monitoring_setup["final_id"]
    now = datetime.now(UTC).replace(tzinfo=None)
    db.session.add_all(
        [
            AuditEvent(
                event="bianca.submitted",
                username="alan@example.co.id",
                target_type="bianca_assessments",
                target_id=final_id,
                detail={"ref_no": "BIA-2026-0001", "role": "group_head"},
                created_at=now - timedelta(hours=2),
            ),
            AuditEvent(
                event="bianca.approved",
                username="gh@example.co.id",
                target_type="bianca_assessments",
                target_id=final_id,
                detail={"ref_no": "BIA-2026-0001", "role": "group_head", "note": "Verified"},
                created_at=now - timedelta(hours=1),
            ),
            AuditEvent(
                event="bianca.workbook_exported",
                username="alan@example.co.id",
                target_type="bianca_assessments",
                target_id=final_id,
                detail={"ref_no": "BIA-2026-0001", "format": "xlsx"},
                created_at=now,
            ),
        ]
    )
    db.session.commit()

    # User with bianca.access + bianca.monitor (no admin.audit.view) can read & export activity.
    res = client.get(f"/api/bianca/monitoring/assessments/{final_id}/activity")
    assert res.status_code == 200, res.json
    assert [item["event"] for item in res.json["items"]] == [
        "bianca.workbook_exported",
        "bianca.approved",
        "bianca.submitted",
    ]

    signoff_only = client.get(
        f"/api/bianca/monitoring/assessments/{final_id}/activity?group=signoff"
    )
    assert signoff_only.status_code == 200
    assert [item["event"] for item in signoff_only.json["items"]] == [
        "bianca.approved",
        "bianca.submitted",
    ]

    xlsx = client.get(f"/api/bianca/monitoring/assessments/{final_id}/activity.xlsx?group=signoff")
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.content_type
    wb = load_workbook(BytesIO(xlsx.data))
    assert wb.sheetnames == ["Summary", "Audit Trail"]
    trail = wb["Audit Trail"]
    assert trail.max_row >= 3

    pdf = client.get(f"/api/bianca/monitoring/assessments/{final_id}/activity.pdf?group=signoff")
    assert pdf.status_code == 200
    assert pdf.content_type == "application/pdf"
    assert pdf.data.startswith(b"%PDF")
    assert "BIA-2025-0001" in pdf.headers["Content-Disposition"]


def test_monitoring_list_directorate_scope_for_bia_user_without_view_all(client, monitoring_setup):
    from app.models import Permission, Role
    from tests.conftest import make_user, sign_in

    now = datetime.now(UTC).replace(tzinfo=None)
    # Second sub-directorate/group inside GROUP_A's directorate, plus a group in Directorate B.
    dir_a_other_group = {
        "directorate": GROUP_A["directorate"],
        "sub_directorate": "Enterprise Ops",
        "org_group": "Compliance Group",
    }
    dir_b_group = {
        "directorate": "Network & Digital Banking",
        "sub_directorate": "Branch Network",
        "org_group": "Regional Sales Group",
    }
    unstarted_dir_a = {
        "directorate": GROUP_A["directorate"],
        "sub_directorate": "Service Desk",
        "org_group": "Unstarted Dir A Group",
    }
    unstarted_dir_b = {
        "directorate": "Network & Digital Banking",
        "sub_directorate": "Digital Channels",
        "org_group": "Unstarted Dir B Group",
    }
    for idx, org in enumerate((unstarted_dir_a, unstarted_dir_b), 1):
        make_user(
            {"email": f"unstarted{idx}@example.co.id", "name": f"Unstarted {idx}"},
            directorate=org["directorate"],
            sub_directorate=org["sub_directorate"],
            org_group=org["org_group"],
        )

    bia_dir_a = BiancaAssessment(
        ref_no="BIA-2026-0101",
        directorate=dir_a_other_group["directorate"],
        sub_directorate=dir_a_other_group["sub_directorate"],
        org_group=dir_a_other_group["org_group"],
        status="draft",
        created_at=now - timedelta(days=1),
    )
    bia_dir_b = BiancaAssessment(
        ref_no="BIA-2026-0102",
        directorate=dir_b_group["directorate"],
        sub_directorate=dir_b_group["sub_directorate"],
        org_group=dir_b_group["org_group"],
        status="final",
        created_at=now - timedelta(days=2),
        submitted_at=now - timedelta(days=1),
        finalised_at=now - timedelta(days=1),
    )
    db.session.add_all([bia_dir_a, bia_dir_b])

    # Custom BIA User role: can open BIANCA Monitoring (`bianca.monitor`) WITHOUT `bianca.view_all`.
    perms = list(
        db.session.scalars(
            db.select(Permission).where(
                Permission.code.in_(["bianca.access", "bianca.monitor", "bianca.report.download"])
            )
        )
    )
    bia_user_role = Role(code="bia_user", name="BIA User", is_system=False, permissions=perms)
    db.session.add(bia_user_role)
    db.session.commit()

    make_user(
        {"email": "biauser@example.co.id", "name": "BIA User"},
        roles=("bia_user",),
        directorate=GROUP_A["directorate"],
        sub_directorate=GROUP_A["sub_directorate"],
        org_group=GROUP_A["org_group"],
    )
    sign_in(client, {"email": "biauser@example.co.id", "name": "BIA User"}, roles=("bia_user",))

    # All BIA mode: only sees BIAs within Directorate A (monitoring_setup's GROUP_A + bia_dir_a).
    all_bias = client.get("/api/bianca/monitoring/assessments").json
    ref_nos = {row["ref_no"] for row in all_bias["items"]}
    assert "BIA-2026-0101" in ref_nos
    assert "BIA-2026-0102" not in ref_nos

    # All groups mode: sees Directorate A groups (started & unstarted), excludes Directorate B.
    reg = client.get("/api/bianca/monitoring/register").json
    group_names = {row["group"]["name"] for row in reg["items"]}
    assert GROUP_A["org_group"] in group_names
    assert dir_a_other_group["org_group"] in group_names
    assert unstarted_dir_a["org_group"] in group_names
    assert dir_b_group["org_group"] not in group_names
    assert unstarted_dir_b["org_group"] not in group_names

    # By directorate & org-values only expose Directorate A.
    dirs = client.get("/api/bianca/monitoring/directorates").json
    assert [d["name"] for d in dirs["items"]] == [GROUP_A["directorate"]]
    org_vals = client.get("/api/bianca/monitoring/org-values").json
    assert org_vals["directorates"] == [GROUP_A["directorate"]]

    # Direct detail lookup succeeds inside own directorate and 404s outside it.
    assert client.get(f"/api/bianca/monitoring/assessments/{bia_dir_a.id}").status_code == 200
    assert client.get(f"/api/bianca/monitoring/assessments/{bia_dir_b.id}").status_code == 404

    # Admins holding `bianca.view_all` still see all directorates.
    sign_in(client, ALAN, roles=("bcm_admin",))
    admin_dirs = client.get("/api/bianca/monitoring/directorates").json
    assert {d["name"] for d in admin_dirs["items"]} >= {
        GROUP_A["directorate"],
        dir_b_group["directorate"],
    }


def test_monitoring_assessor_uses_creator_and_exports_assessor_column(client, monitoring_setup):
    from io import BytesIO

    import openpyxl

    now = datetime.now(UTC).replace(tzinfo=None)
    filler = make_user({"email": "filler@example.co.id", "name": "Dina Filler"}, **GROUP_A)
    other_bia = BiancaAssessment(
        ref_no="BIA-2026-0099",
        directorate=GROUP_A["directorate"],
        sub_directorate=GROUP_A["sub_directorate"],
        org_group=GROUP_A["org_group"],
        bcm_coordinator="Different Coordinator",
        status="draft",
        created_by_id=filler.id,
        created_at=now - timedelta(hours=1),
    )
    db.session.add(other_bia)
    db.session.commit()

    # Each assessment row shows its own creator (who filled it out), not bcm_coordinator.
    items = client.get("/api/bianca/monitoring/assessments").json["items"]
    by_ref = {it["ref_no"]: it for it in items}
    assert by_ref["BIA-2026-0099"]["assessor"] == "Dina Filler"
    assert by_ref["BIA-2025-0001"]["assessor"] == ALAN["name"]

    for tab in ("renewals", "assessments"):
        res = client.get(f"/api/bianca/monitoring/export.xlsx?tab={tab}")
        ws = openpyxl.load_workbook(BytesIO(res.data)).active
        headers = [ws.cell(5, col).value for col in range(1, ws.max_column + 1)]
        assert "Assessor" in headers
        assert "BCM Coordinator" not in headers
        assert "Alternate Coordinator" not in headers


def test_top_filters_apply_across_overview_renewals_and_approval(client, monitoring_setup):
    today = datetime.now(UTC).date()
    future_from = (today + timedelta(days=30)).isoformat()

    # Date filter applies to overview (assessments & groups), renewals, and bottlenecks.
    ov_assess = client.get(
        f"/api/bianca/monitoring/overview?basis=assessments&from={future_from}"
    ).json
    assert ov_assess["cards"]["assessments"] == 0
    ov_groups = client.get(f"/api/bianca/monitoring/overview?from={future_from}").json
    assert ov_groups["cards"]["groups"] == 0

    ren_future = client.get(f"/api/bianca/monitoring/renewals?from={future_from}").json
    assert ren_future["total"] == 0

    bot_future = client.get(f"/api/bianca/monitoring/bottlenecks?from={future_from}").json
    assert bot_future["total"] == 0

    # State filter also filters renewals and Approval bottlenecks.
    ren_overdue = client.get("/api/bianca/monitoring/renewals?state=overdue").json
    assert ren_overdue["total"] == 1
    assert client.get("/api/bianca/monitoring/renewals?state=due_30").json["total"] == 0

    bot_waiting = client.get("/api/bianca/monitoring/bottlenecks?state=waiting_approval").json
    assert bot_waiting["total"] == 1
    bot_escalated = client.get("/api/bianca/monitoring/bottlenecks?state=escalated").json
    assert bot_escalated["total"] == 0

    # Step averages respects filters (directorate without matching signoffs -> empty approvals).
    steps_filtered = client.get(
        "/api/bianca/monitoring/step-averages?directorate=NoSuchDirectorate"
    ).json
    assert all(row["approvals"] == 0 for row in steps_filtered["items"])

    # Reference dictionaries include raw_status so final/approved/valid/open filters and overview
    # assessment category/assessed counts match as expected.
    now = datetime.now(UTC).replace(tzinfo=None)
    db.session.add(
        BiancaSignoff(
            assessment_id=monitoring_setup["final_id"],
            role="group_head",
            name="Gina Final",
            status="approved",
            pending_since=now - timedelta(days=402),
            decided_at=now - timedelta(days=400),
        )
    )
    db.session.commit()

    steps_final = client.get("/api/bianca/monitoring/step-averages?state=final").json
    gh_final = next(row for row in steps_final["items"] if row["step"] == "group_head")
    assert gh_final["approvals"] == 1
    assert gh_final["average_working_days"] is not None

    steps_approved = client.get("/api/bianca/monitoring/step-averages?state=approved").json
    assert (
        next(row for row in steps_approved["items"] if row["step"] == "group_head")["approvals"]
        == 1
    )

    # monitoring_setup['final_id'] is overdue so state=valid excludes it, while state=open keeps
    # pending_id; a non-overdue final BIA for an active group matches state=valid.
    db.session.add(
        OrganizationUnit(
            directorate="Operations & IT",
            sub_directorate="Digital Banking",
            org_group="Valid Final Group",
            is_active=True,
        )
    )
    valid_bia = BiancaAssessment(
        ref_no="BIA-2026-0999",
        directorate="Operations & IT",
        sub_directorate="Digital Banking",
        org_group="Valid Final Group",
        status="final",
        created_at=now - timedelta(days=20),
        submitted_at=now - timedelta(days=15),
        finalised_at=now - timedelta(days=10),
    )
    db.session.add(valid_bia)
    db.session.flush()
    db.session.add(
        BiancaSignoff(
            assessment_id=valid_bia.id,
            role="group_head",
            name="Gina Valid",
            status="approved",
            pending_since=now - timedelta(days=15),
            decided_at=now - timedelta(days=12),
        )
    )
    db.session.commit()

    steps_valid = client.get("/api/bianca/monitoring/step-averages?state=valid").json
    assert (
        next(row for row in steps_valid["items"] if row["step"] == "group_head")["approvals"] == 1
    )
    steps_open = client.get("/api/bianca/monitoring/step-averages?state=open").json
    assert next(row for row in steps_open["items"] if row["step"] == "group_head")["approvals"] == 1

    assert client.get("/api/bianca/monitoring/assessments?state=final").json["total"] == 2
    assert client.get("/api/bianca/monitoring/assessments?state=valid").json["total"] == 1
    assert client.get("/api/bianca/monitoring/assessments?state=open").json["total"] == 1

    ov_assess_all = client.get("/api/bianca/monitoring/overview?basis=assessments").json
    assert ov_assess_all["cards"]["assessed"] == 2
    assert any(row["groups"] == 1 for row in ov_assess_all["by_category"])


def test_monitoring_filters_distinct_groups_exports_and_scheduler_safety(
    client, monitoring_setup, outbox, monkeypatch
):
    from contextlib import contextmanager

    from app.services.admin import mail
    from app.services.bianca import reminders as bia_reminders

    now = datetime.now(UTC).replace(tzinfo=None)
    # 1. Two groups sharing the same org_group name in different directorates remain distinct.
    other_group = BiancaAssessment(
        ref_no="BIA-2026-0888",
        directorate="Finance Directorate",
        sub_directorate="Treasury",
        org_group="Core Banking Operations",
        status="cancelled",
        created_at=now - timedelta(days=5),
    )
    db.session.add(other_group)
    db.session.commit()

    reg = client.get("/api/bianca/monitoring/register").json
    core_matches = [r for r in reg["items"] if r["group"]["name"] == "Core Banking Operations"]
    assert len(core_matches) == 2
    assert len({r["group"]["id"] for r in core_matches}) == 2

    # Group-mode supports state=cancelled.
    cancelled_reg = client.get("/api/bianca/monitoring/register?state=cancelled").json
    assert cancelled_reg["total"] == 1
    assert cancelled_reg["items"][0]["group"]["directorate"] == "Finance Directorate"

    # Renewals server sorting and selected bottlenecks Excel export work cleanly.
    ren_sorted = client.get("/api/bianca/monitoring/renewals?sort=group&dir=desc").json
    assert ren_sorted["total"] >= 1
    bot_xlsx = client.get(
        f"/api/bianca/monitoring/export.xlsx?tab=bottlenecks&bia_ids={monitoring_setup['pending_id']}"
    )
    assert bot_xlsx.status_code == 200
    wb = openpyxl.load_workbook(BytesIO(bot_xlsx.data))
    ws = wb.active
    assert ws.max_row == 6

    # Detail exposes can_decide and can_renew accurately.
    detail = client.get(f"/api/bianca/monitoring/assessments/{monitoring_setup['final_id']}").json
    assert detail["can_decide"] is False
    assert detail["can_renew"] is True

    # Scheduler run lock skips overlapping run.
    @contextmanager
    def held_elsewhere():
        yield False

    real_lock = bia_reminders._run_lock
    monkeypatch.setattr(bia_reminders, "_run_lock", held_elsewhere)
    skipped_res = bia_reminders.run(now, ignore_window=True)
    assert skipped_res.skipped == "Another reminder run is in progress."
    monkeypatch.setattr(bia_reminders, "_run_lock", real_lock)

    # Failed SMTP delivery never marks escalated/reminded/renewal_notice and retries on recovery.
    pending_bia = db.session.get(BiancaAssessment, monitoring_setup["pending_id"])
    assert pending_bia is not None
    for s in pending_bia.signoffs:
        if s.role == pending_bia.pending_role:
            s.pending_since = now - timedelta(days=14)
    db.session.commit()

    def fail_smtp(_settings, _msg):
        raise OSError("SMTP down")

    good_transport = mail.transport
    monkeypatch.setattr(mail, "transport", fail_smtp)
    failed_res = bia_reminders.run(now, ignore_window=True)
    assert (failed_res.escalated, failed_res.overdue_notices) == (0, 0)

    monkeypatch.setattr(mail, "transport", good_transport)
    recovered_res = bia_reminders.run(now, ignore_window=True)
    assert recovered_res.escalated >= 1
    assert recovered_res.overdue_notices >= 1
