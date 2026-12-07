"""BCP reminder rules and the automatic run (flask bcp run-reminders), as BIANCA's."""

import time
from datetime import datetime

import pytest

from app.errors import ValidationFailed
from app.extensions import db
from app.models import BcpEvent, BcpPlan, BcpSignoff, BiancaAssessment
from app.services.admin import mail
from app.services.bcp import config as bcp_config
from app.services.bcp import monitoring, reminders, settings
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

# Monday 2 Nov 2026, 09:00 WIB: the step becomes pending.
PENDING = datetime(2026, 11, 2, 2, 0)


def at(day: int, hour_wib: int = 10) -> datetime:
    """A November 2026 moment as naive UTC (WIB is UTC+7)."""
    return datetime(2026, 11, day, hour_wib - 7, 0)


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


def in_approval(plan: BcpPlan, signer) -> BcpPlan:
    plan.status, plan.submitted_at, plan.pending_step = "in_approval", PENDING, "rcu_head"
    plan.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rcu_head",
            step_group="approval",
            title="RCU Head",
            signer_mode="chosen",
            user_id=signer.id,
            name="Signer",
            status="pending",
            pending_since=PENDING,
        )
    )
    db.session.commit()
    return plan


def events(plan: BcpPlan, action: str) -> list[BcpEvent]:
    db.session.refresh(plan)
    return [e for e in plan.events if e.action == action]


def test_settings_defaults_save_and_permission(setup):
    client, _ = setup
    assert client.get("/api/bcp/settings").status_code == 403
    # BCM management runs the approval board (bcp.approval.manage) but not the reminder rules.
    sign_in(client, {"email": "mgmt@example.co.id", "name": "Mgmt"}, roles=("bcm_management",))
    for call in (
        client.get("/api/bcp/settings"),
        client.put("/api/bcp/settings", json={}),
        client.post("/api/bcp/settings/run-reminders"),
    ):
        assert call.status_code == 403
    sign_in(client, RINA, roles=("bcm_admin",))
    rules = client.get("/api/bcp/settings").json
    assert rules["reminder_after_days"] == 3 and rules["escalate_after_days"] == 7
    bad = client.put("/api/bcp/settings", json={**rules, "escalate_after_days": 2})
    assert bad.status_code == 422 and "escalate_after_days" in bad.json["details"]
    saved = client.put(
        "/api/bcp/settings",
        json={**rules, "reminder_after_days": 2, "renewal_notice_days": [7, 90, 30, 30]},
    ).json
    assert saved["reminder_after_days"] == 2 and saved["renewal_notice_days"] == [90, 30, 7]
    assert saved["updated_by"] == "Rina"
    assert settings.get()["reminder_after_days"] == 2


def test_reminders_repeat_then_escalate_once(setup, outbox):
    client, coordinator = setup
    make_user(RINA, roles=("bcm_admin",))
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    plan = in_approval(new_plan(client, coordinator), signer)

    # Day 2: too early.
    assert reminders.run(at(4)).reminded == 0
    # 3 working days (Thursday): first reminder, to the signer, linking the approval page.
    assert reminders.run(at(5)).reminded == 1
    assert outbox[-1]["To"] == "signer@example.co.id"
    assert f"/bcp/approval/{plan.id}" in outbox[-1].get_body(("html",)).get_content()
    # Same day again: nothing twice.
    assert reminders.run(at(5, 14)).reminded == 0
    # Monday (2 working days later): the next reminder; Tuesday: not yet.
    assert reminders.run(at(9)).reminded == 1
    assert reminders.run(at(10)).reminded == 0
    # Wednesday, 7 working days: escalated once, to BCM and the coordinator, and reminded.
    result = reminders.run(at(11))
    assert (result.escalated, result.reminded) == (1, 1)
    escalation = next(m for m in outbox if m["Subject"].startswith("Escalated BCP approval"))
    assert RINA["email"] in escalation["To"] and ALAN["email"] in escalation["To"]
    assert reminders.run(at(12)).escalated == 0
    assert len(events(plan, "reminded")) == 3 and len(events(plan, "escalated")) == 1
    # Monitoring counts them, and shows it Escalated.
    row = next(r for r in monitoring.load_rows(monitoring.Filters()) if r["id"] == plan.id)
    assert row["reminders_sent"] == 3 and row["status_detail"] == "escalated"


def test_window_and_switch(setup, outbox):
    client, coordinator = setup
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    in_approval(new_plan(client, coordinator), signer)
    assert reminders.run(datetime(2026, 11, 7, 3)).skipped == "Outside the sending window."
    assert reminders.run(at(5, 19)).skipped == "Outside the sending window."
    assert reminders.run(at(5, 19), ignore_window=True).reminded == 1
    settings.save({**settings.get(), "reminders_enabled": False}, None)
    assert reminders.run(at(9)).skipped == "Reminders are off in BCP settings."


def test_wait_levels_follow_the_rules(setup):
    client, coordinator = setup
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    plan = in_approval(new_plan(client, coordinator), signer)
    plan.signoffs[0].pending_since = datetime.utcnow().replace(microsecond=0)
    db.session.commit()
    assert monitoring.wait_level(4) == "reminder"
    settings.save({**settings.get(), "reminder_after_days": 1, "escalate_after_days": 4}, None)
    assert monitoring.wait_level(4) == "escalated"
    assert monitoring.wait_level(0) == "ok"


def test_renewal_notices_by_threshold_then_overdue(setup, outbox):
    client, coordinator = setup
    make_user(RINA, roles=("bcm_admin",))
    due_soon = new_plan(client, coordinator)
    overdue = new_plan(
        client, coordinator, group=("Retail", "Branch", "ATM Operations"), ref_no="BIA-2026-0002"
    )
    for plan, bia_final in (
        (due_soon, datetime(2025, 12, 1, 2)),
        (overdue, datetime(2025, 10, 1, 2)),
    ):
        bia = db.session.get(BiancaAssessment, plan.bia_assessment_id)
        bia.finalised_at = bia_final
        plan.status, plan.finalised_at = "final", bia_final
    db.session.commit()

    result = reminders.run(at(4))
    assert (result.renewal_notices, result.overdue_notices) == (1, 1)
    notice = next(m for m in outbox if m["Subject"].startswith("BCP review due in 27 days"))
    assert notice["To"] == ALAN["email"]
    late = next(m for m in outbox if m["Subject"].startswith("Overdue BCP review"))
    assert RINA["email"] in late["To"]
    assert [e.detail["kind"] for e in events(due_soon, "renewal_notice")] == ["renewal_30"]
    # Nothing twice: the next day, and the overdue one waits overdue_repeat_days (30).
    result = reminders.run(at(5))
    assert (result.renewal_notices, result.overdue_notices) == (0, 0)
    # 20 days later: 7 days left (the next threshold); the overdue one still waits.
    result = reminders.run(at(24))
    assert (result.renewal_notices, result.overdue_notices) == (1, 0)
    assert [e.detail["kind"] for e in events(due_soon, "renewal_notice")] == [
        "renewal_30",
        "renewal_7",
    ]


def test_cli(app, setup, outbox):
    result = app.test_cli_runner().invoke(args=["bcp", "run-reminders", "--ignore-window"])
    assert result.exit_code == 0, result.output
    assert "0 reminders, 0 escalations" in result.output


def test_email_check_is_linear_and_strict(app):
    rules = settings.get()
    # A crafted address that made the old pattern backtrack: rejected at once.
    started = time.perf_counter()
    with pytest.raises(ValidationFailed):
        settings._validate({**rules, "extra_escalation_emails": ["!@!." + "!." * 20000 + "@"]})
    assert time.perf_counter() - started < 0.5
    for bad in ("a@b", "a@.b", "a@b..c", "a@b.", "a b@c.d", "x" * 250 + "@b.co"):
        with pytest.raises(ValidationFailed):
            settings._validate({**rules, "extra_escalation_emails": [bad]})
    ok = settings._validate(
        {**rules, "extra_escalation_emails": ["BCM.Team@cimbniaga.co.id", "a@b.c"]}
    )
    assert ok["extra_escalation_emails"] == ["bcm.team@cimbniaga.co.id", "a@b.c"]


def test_no_smtp_provider_sends_and_records_nothing(setup):
    client, coordinator = setup
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    plan = in_approval(new_plan(client, coordinator), signer)
    result = reminders.run(at(11))
    assert result.skipped == "Email is off: no SMTP provider is active."
    assert events(plan, "reminded") == [] and events(plan, "escalated") == []


def test_failed_delivery_is_tried_again(setup, outbox, monkeypatch):
    client, coordinator = setup
    make_user(RINA, roles=("bcm_admin",))
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    plan = in_approval(new_plan(client, coordinator), signer)
    final = new_plan(
        client, coordinator, group=("Retail", "Branch", "ATM Operations"), ref_no="BIA-2026-0002"
    )
    bia = db.session.get(BiancaAssessment, final.bia_assessment_id)
    bia.finalised_at = final.finalised_at = datetime(2025, 12, 1, 2)
    final.status = "final"
    db.session.commit()

    def refuse(settings_, message):
        raise OSError("SMTP down")

    good = mail.transport
    monkeypatch.setattr(mail, "transport", refuse)
    result = reminders.run(at(11))
    assert (result.escalated, result.reminded, result.renewal_notices) == (0, 0, 0)
    assert events(plan, "escalated") == [] and events(plan, "reminded") == []
    assert events(final, "renewal_notice") == []

    # SMTP back: the next run sends what failed, once.
    monkeypatch.setattr(mail, "transport", good)
    result = reminders.run(at(11, 11))
    assert (result.escalated, result.reminded, result.renewal_notices) == (1, 1, 1)
    from app.models import AuditEvent

    audit_events = {
        row.event: row
        for row in db.session.scalars(
            db.select(AuditEvent).where(
                AuditEvent.event.in_(
                    ["bcp.approval_escalated", "bcp.approval_reminded", "bcp.renewal_notice"]
                )
            )
        ).all()
    }
    assert set(audit_events) == {
        "bcp.approval_escalated",
        "bcp.approval_reminded",
        "bcp.renewal_notice",
    }
    assert (audit_events["bcp.approval_reminded"].detail or {}).get("auto") is True
    result = reminders.run(at(11, 12))
    assert (result.escalated, result.reminded, result.renewal_notices) == (0, 0, 0)


def test_a_second_run_stops_while_one_is_running(setup, outbox, monkeypatch):
    from contextlib import contextmanager

    client, coordinator = setup
    signer = make_user({"email": "signer@example.co.id", "name": "Signer"}, roles=("viewer",))
    plan = in_approval(new_plan(client, coordinator), signer)

    @contextmanager
    def held_elsewhere():
        yield False

    monkeypatch.setattr(reminders, "_run_lock", held_elsewhere)
    assert reminders.run(at(5)).skipped == "Another reminder run is in progress."
    assert events(plan, "reminded") == [] and outbox == []
