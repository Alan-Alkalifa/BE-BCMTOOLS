"""SCCA > BCM Control Center (PRD 10 Dec 2026): who may open it, its counts agree with
Monitoring and the BCM board, its filters, the window exceptions summary and statuses, the
Annual review campaign, configuration status, reminder and email health, and the Needs
attention list."""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    AuditEvent,
    EmailOutbox,
    Permission,
    Role,
    SccaFormulaVersion,
    SccaJobRun,
    SccaSignoff,
    SccaWindowException,
)
from app.services.scca import job_runs
from app.services.scca.workdays import local_today, now_utc
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import add_application, give_final
from tests.scca.test_scca_approval import mails, ready, url  # noqa: F401
from tests.scca.test_scca_windows import add_window, windowed

OVERVIEW = "/api/scca/control-center/overview"
EXCEPTIONS = "/api/scca/window-exceptions"
TODAY = local_today()


def as_admin(client):
    return sign_in(client, RINA, roles=["bcm_admin"])


def submitted(client) -> dict:
    """An SCCA in approval, waiting at its first step."""
    sign_in(client, ALAN)
    draft = ready(client)
    assert client.post(url(draft, "submit")).status_code == 200
    return draft


def grant(client, code: str, days: int, reason: str = "new_application") -> dict:
    response = client.post(
        EXCEPTIONS,
        json={
            "reason": reason,
            "application_code": code,
            "application_name": f"Application {code}",
            "ends_on": (TODAY + timedelta(days=days)).isoformat(),
            "note": "Go-live moved up",
        },
    )
    assert response.status_code == 201, response.json
    return response.json


# --- access ---------------------------------------------------------------------------------


def test_only_bcm_admin_and_administrators_open_the_control_center(signed_in):
    assert signed_in.get(OVERVIEW).status_code == 403  # BCM User
    sign_in(signed_in, RINA, roles=["bcm_management"])
    assert signed_in.get(OVERVIEW).status_code == 403
    as_admin(signed_in)
    assert signed_in.get(OVERVIEW).status_code == 200
    sign_in(signed_in, RINA, roles=["administrator"])
    assert signed_in.get(OVERVIEW).status_code == 200


def test_the_menu_replaces_window_exceptions_with_the_control_center(signed_in):
    as_admin(signed_in)
    tree = signed_in.get("/api/me/menu").json["items"]
    scca = next(item for item in tree if item["code"] == "scca")
    codes = [child["code"] for child in scca["children"]]
    assert "scca.control_center" in codes and "scca.window_exceptions" not in codes
    centre = next(child for child in scca["children"] if child["code"] == "scca.control_center")
    assert centre["route"] == "/scca/control-center"


def test_a_role_without_the_board_or_exceptions_gets_neither_part(signed_in):
    role = Role(code="cc_reader", name="Control Center reader", is_system=False)
    role.permissions = list(
        db.session.scalars(
            db.select(Permission).where(
                Permission.code.in_(["scca.access", "scca.control_center.view"])
            )
        )
    )
    db.session.add(role)
    db.session.commit()
    sign_in(signed_in, RINA, roles=["cc_reader"])
    body = signed_in.get(OVERVIEW).json
    assert body["board"] is None and body["exceptions"] is None and body["config"] is None
    assert body["kpis"]["active_exceptions"] is None
    assert body["health"]["outbox_link"] is False
    assert body["renewals"]["buckets"][0]["bucket"] == "overdue"


# --- counts ---------------------------------------------------------------------------------


def test_counts_agree_with_monitoring_and_the_board(signed_in, mails):  # noqa: F811
    draft = submitted(signed_in)
    late = add_application("OVR", "Overdue application")
    give_final(late, due_date=TODAY - timedelta(days=12))
    soon = add_application("SOON", "Due soon")
    give_final(soon, due_date=TODAY + timedelta(days=20))
    as_admin(signed_in)

    body = signed_in.get(OVERVIEW).json
    cards = signed_in.get("/api/scca/monitoring/overview").json["cards"]
    board = signed_in.get("/api/scca/approvals/board").json
    for key in ("drafts", "in_approval", "escalated", "overdue", "due_30", "due_90", "active"):
        assert body["kpis"][key] == cards[key], key
    assert body["kpis"]["in_approval"] == board["total"] == body["board"]["total"] == 1
    assert body["board"]["steps"] == [
        {
            "step": "system_user_lead",
            "step_title": body["board"]["steps"][0]["step_title"],
            "waiting": 1,
            "oldest_working_days": 0,
            "escalated": 0,
        }
    ]
    assert body["board"]["longest"][0]["id"] == draft["id"]
    buckets = {b["bucket"]: b for b in body["renewals"]["buckets"]}
    assert buckets["overdue"] == {
        "bucket": "overdue",
        "label": "Overdue",
        "total": 1,
        "with_draft": 0,
        "no_draft": 1,
    }
    assert buckets["due_30"]["total"] == 1 and body["kpis"]["overdue_no_draft"] == 1
    kinds = [item["kind"] for item in body["attention"]["items"]]
    assert "overdue_renewal" in kinds


def test_an_escalated_sign_off_comes_first_in_needs_attention(signed_in, mails):  # noqa: F811
    draft = submitted(signed_in)
    late = add_application("OVR", "Overdue application")
    give_final(late, due_date=TODAY - timedelta(days=3))
    step = db.session.scalars(
        db.select(SccaSignoff).filter_by(assessment_id=draft["id"], role="system_user_lead")
    ).one()
    step.pending_since = now_utc() - timedelta(days=21)
    db.session.commit()
    as_admin(signed_in)

    body = signed_in.get(OVERVIEW).json
    assert body["kpis"]["escalated"] == 1 and body["board"]["escalated"] == 1
    first = body["attention"]["items"][0]
    assert first["kind"] == "escalated" and first["assessment_id"] == draft["id"]
    assert first["age_unit"] == "working_days" and first["age_days"] >= 7
    kinds = [i["kind"] for i in body["attention"]["items"]]
    assert kinds.index("escalated") < kinds.index("overdue_renewal") < kinds.index("scheduler")


def test_filters_narrow_every_scca_count(signed_in, mails):  # noqa: F811
    submitted(signed_in)
    as_admin(signed_in)
    everything = signed_in.get(OVERVIEW).json
    assert everything["kpis"]["in_approval"] == 1
    narrowed = signed_in.get(f"{OVERVIEW}?reason=annual_review").json
    assert narrowed["kpis"]["in_approval"] == 0 and narrowed["board"]["total"] == 0
    elsewhere = signed_in.get(f"{OVERVIEW}?directorate=NOWHERE").json
    assert elsewhere["kpis"]["in_approval"] == 0
    # Configuration and email health cover the whole bank, whatever the filters.
    assert elsewhere["config"] == everything["config"]
    assert elsewhere["health"]["state"] == everything["health"]["state"]


# --- window exceptions ----------------------------------------------------------------------


def test_exception_statuses_summary_and_revoke_note(signed_in):
    windowed("new_application")
    as_admin(signed_in)
    ending = grant(signed_in, "PAYA", 3)
    grant(signed_in, "PAYB", 40)
    ended = grant(signed_in, "PAYC", 5)
    gone = grant(signed_in, "PAYD", 60)
    row = db.session.get(SccaWindowException, ended["id"])
    row.ends_on = TODAY - timedelta(days=2)
    db.session.commit()
    revoked = signed_in.delete(f"{EXCEPTIONS}/{gone['id']}", json={"note": "Project cancelled"})
    assert revoked.status_code == 200 and revoked.json["state"] == "revoked"

    def codes(status):
        items = signed_in.get(f"{EXCEPTIONS}?status={status}").json["items"]
        return [item["application_code"] for item in items]

    assert codes("expiring") == ["PAYA"]
    assert codes("unused") == ["PAYC"]
    assert codes("used") == []
    assert sorted(codes("active")) == ["PAYA", "PAYB"]
    assert signed_in.get(f"{EXCEPTIONS}?status=bad").status_code == 422

    summary = signed_in.get(OVERVIEW).json["exceptions"]
    assert summary["active"] == 2 and summary["expiring"] == 1 and summary["unused"] == 1
    assert summary["granted_this_month"] == 4
    assert [item["id"] for item in summary["expiring_items"]] == [ending["id"]]
    attention = signed_in.get(OVERVIEW).json["attention"]["items"]
    assert any(
        i["kind"] == "exception_ending" and i["exception_id"] == ending["id"] for i in attention
    )
    event = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "scca.window_exception_revoked")
    ).one()
    assert event.detail["revoke_note"] == "Project cancelled"


def test_an_exception_an_scca_was_started_under_is_used(signed_in):
    windowed("new_application")
    as_admin(signed_in)
    granted = grant(signed_in, "PAYX", 10)
    sign_in(signed_in, ALAN)
    from tests.scca.test_scca_windows import new_app

    started = new_app(signed_in, application_code="PAYX", application_name="Payments X")
    assert started.status_code == 201, started.json
    as_admin(signed_in)
    items = signed_in.get(f"{EXCEPTIONS}?status=used").json["items"]
    assert [item["id"] for item in items] == [granted["id"]]
    assert items[0]["sccas"][0]["id"] == started.json["id"]
    # Not listed as ending without an SCCA.
    attention = signed_in.get(OVERVIEW).json["attention"]["items"]
    assert not any(i["kind"] == "exception_ending" for i in attention)


# --- window campaign ------------------------------------------------------------------------


def test_the_annual_review_campaign_counts_applications_due_by_the_cut_off(signed_in):
    windowed("annual_review")
    add_window(
        ["annual_review"],
        TODAY - timedelta(days=5),
        TODAY + timedelta(days=20),
        due_by=TODAY + timedelta(days=30),
        name="Annual review Dec",
    )
    due = add_application("DUE1", "Due in the window")
    give_final(due, due_date=TODAY + timedelta(days=10))
    later = add_application("LATE", "Due next year")
    give_final(later, due_date=TODAY + timedelta(days=200))
    as_admin(signed_in)

    windows = signed_in.get(OVERVIEW).json["windows"]
    assert windows["off"] is False
    campaign = windows["campaign"]
    assert campaign["phase"] == "open" and campaign["days_left"] == 20
    assert campaign["in_scope"] == 1 and campaign["not_started"] == 1
    assert campaign["started_percent"] == 0
    states = {(n["kind"], n["days_before"]): n["state"] for n in campaign["notices"]}
    assert states[("reminder", 30)] == "skipped"  # before the window opened
    assert states[("reminder", 14)] == "scheduled"
    assert states[("reminder", 3)] == "scheduled"


def test_windows_are_off_until_a_reason_is_windows_only(signed_in):
    as_admin(signed_in)
    windows = signed_in.get(OVERVIEW).json["windows"]
    assert windows == {"off": True, "reasons": [], "campaign": None}


# --- configuration and health ---------------------------------------------------------------


def test_a_configuration_draft_waiting_too_long_needs_attention(signed_in):
    requester = make_user({"email": "dewi@example.co.id", "name": "Dewi"})
    db.session.add(
        SccaFormulaVersion(
            code="V9.9",
            name="Next version",
            status="draft",
            requested_by=requester,
            requested_at=now_utc() - timedelta(days=14),
        )
    )
    db.session.commit()
    as_admin(signed_in)
    body = signed_in.get(OVERVIEW).json
    assert body["config"]["active"]["code"]
    waiting = body["config"]["waiting"][0]
    assert waiting["code"] == "V9.9" and waiting["requested_by"] == "Dewi"
    assert waiting["working_days_waiting"] > 3
    assert any(i["kind"] == "config_waiting" for i in body["attention"]["items"])


def test_health_reads_the_reminder_runs_and_the_scca_emails(signed_in, app):
    as_admin(signed_in)
    assert signed_in.get(OVERVIEW).json["health"]["state"] == "never"

    result = app.test_cli_runner().invoke(args=["scca", "run-reminders", "--ignore-window"])
    assert result.exit_code == 0, result.output
    run = db.session.scalars(db.select(SccaJobRun)).one()
    assert run.job == job_runs.REMINDERS and run.error is None and run.finished_at

    for status, attempts in (("sent", 1), ("sent", 1), ("failed", 1), ("failed", 3)):
        db.session.add(
            EmailOutbox(
                to=["x@example.co.id"],
                subject="SCCA",
                html_body="<p>x</p>",
                status=status,
                attempts=attempts,
                related_type="scca_assessments",
                related_id=1,
            )
        )
    db.session.add(
        EmailOutbox(
            to=["x@example.co.id"],
            subject="RA",
            html_body="<p>x</p>",
            status="failed",
            attempts=3,
            related_type="ra_assessments",
        )
    )
    db.session.commit()
    health = signed_in.get(OVERVIEW).json["health"]
    assert health["state"] == "running" and health["last_run"]["error"] is None
    assert health["emails"] == {"days": 7, "sent": 2, "retrying": 1, "failed": 1}
    attention = signed_in.get(OVERVIEW).json["attention"]["items"]
    assert any(i["kind"] == "emails_failed" for i in attention)


def test_a_reminder_run_that_fails_is_recorded_and_raised(signed_in):
    def broken():
        raise RuntimeError("SMTP down")

    with pytest.raises(RuntimeError):
        job_runs.run(job_runs.REMINDERS, broken)
    run = db.session.scalars(db.select(SccaJobRun)).one()
    assert run.error == "RuntimeError: SMTP down"
    as_admin(signed_in)
    body = signed_in.get(OVERVIEW).json
    assert body["health"]["state"] == "failing"
    assert any(i["kind"] == "scheduler" for i in body["attention"]["items"])


def test_a_late_scheduler_is_flagged_in_working_hours(signed_in, monkeypatch):
    from app.services.scca import control_center

    db.session.add(
        SccaJobRun(
            job=job_runs.REMINDERS,
            started_at=datetime(2026, 12, 9, 1, 0),  # 08:00 WIB, a Wednesday
            finished_at=datetime(2026, 12, 9, 1, 1),
        )
    )
    db.session.commit()
    at = datetime(2026, 12, 9, 5, 0)  # 12:00 WIB, four hours later
    monkeypatch.setattr(control_center, "now_utc", lambda: at)
    as_admin(signed_in)
    assert signed_in.get(OVERVIEW).json["health"]["state"] == "late"
