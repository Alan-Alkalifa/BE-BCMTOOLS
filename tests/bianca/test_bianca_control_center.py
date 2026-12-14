"""BIA > BCM Control Center (MoM 14 Dec), as SCCA's and RA's: who may open it, the menu that
replaces Window exceptions, its counts agree with Monitoring and the BCM board, the org,
category and reason filters, the window exceptions summary, renewals, reminder and email health,
and the Needs attention list."""

from datetime import datetime, timedelta

import pytest
from click.testing import Result

from app.extensions import db
from app.models import (
    BiancaAssessment,
    BiancaJobRun,
    BiancaWindowException,
    EmailOutbox,
    Permission,
    Role,
    User,
)
from app.services.bianca import config, job_runs
from app.services.bianca.approval import current_step
from app.services.scca.workdays import local_today, now_utc
from tests.bianca import test_approval as flow
from tests.bianca import test_import as workbook
from tests.bianca.test_bianca_windows import TODAY as WIN_TODAY
from tests.bianca.test_bianca_windows import _add_window, _mark_windowed, win_client
from tests.bianca.test_manage import _final
from tests.conftest import ALAN, RINA, sign_in

client_a = workbook.client_a
__all__ = ["client_a", "win_client"]  # the fixtures
OVERVIEW = "/api/bianca/control-center/overview"
GROUP = workbook.GROUP
TODAY = local_today()


def as_admin(client):
    return sign_in(client, RINA, roles=["bcm_admin"])


def _grant(days: int, reason: str = "annual_review") -> BiancaWindowException:
    row = BiancaWindowException(
        reason=reason,
        directorate=GROUP["directorate"],
        sub_directorate=GROUP["sub_directorate"],
        org_group=GROUP["org_group"],
        ends_on=TODAY + timedelta(days=days),
        note="Late review",
        granted_at=now_utc(),
    )
    db.session.add(row)
    db.session.commit()
    return row


# --- access ---------------------------------------------------------------------------------


def test_only_bcm_admin_and_administrators_open_it_and_the_menu_moves(client_a):
    assert client_a.get(OVERVIEW).status_code == 403  # a BCM User
    sign_in(client_a, RINA, roles=["bcm_management"])
    assert client_a.get(OVERVIEW).status_code == 403
    sign_in(client_a, RINA, roles=["administrator"])
    assert client_a.get(OVERVIEW).status_code == 200
    as_admin(client_a)
    assert client_a.get(OVERVIEW).status_code == 200
    tree = client_a.get("/api/me/menu").json["items"]
    bia = next(item for item in tree if item["code"] == "bianca")
    codes = [child["code"] for child in bia["children"]]
    assert "bianca.control_center" in codes and "bianca.window_exceptions" not in codes
    centre = next(child for child in bia["children"] if child["code"] == "bianca.control_center")
    assert centre["route"] == "/bianca/control-center"


def test_a_role_without_the_board_or_exceptions_gets_neither_part(client_a):
    role = Role(code="cc_reader", name="Control Center reader", is_system=False)
    role.permissions = list(
        db.session.scalars(
            db.select(Permission).where(
                Permission.code.in_(["bianca.access", "bianca.control_center.view"])
            )
        )
    )
    db.session.add(role)
    db.session.commit()
    sign_in(client_a, RINA, roles=["cc_reader"])
    body = client_a.get(OVERVIEW).json
    assert body["board"] is None and body["exceptions"] is None and body["config"] is None
    assert body["kpis"]["active_exceptions"] is None
    assert body["health"]["outbox_link"] is False
    assert [b["bucket"] for b in body["renewals"]["buckets"]] == [
        "overdue",
        "due_30",
        "due_60",
        "due_90",
    ]


# --- counts ---------------------------------------------------------------------------------


def test_counts_agree_with_monitoring_and_the_board(client_a):
    flow.submitted(client_a)
    as_admin(client_a)
    body = client_a.get(OVERVIEW).json
    cards = client_a.get("/api/bianca/monitoring/overview").json["cards"]
    board = client_a.get("/api/bianca/approvals/board").json
    assert body["kpis"]["in_approval"] == cards["in_signoff"] == board["total"] == 1
    assert body["board"]["total"] == 1
    (step,) = body["board"]["steps"]
    assert step["waiting"] == 1 and step["escalated"] == 0
    assert body["board"]["longest"][0]["org_group"] == GROUP["org_group"]
    assert body["kpis"]["drafts"] == cards["drafts"]
    sign_in(client_a, RINA, roles=["administrator"])  # who may read the configuration
    config = client_a.get(OVERVIEW).json["config"]
    assert config is not None and config["drafts_on_older_versions"] == 0
    as_admin(client_a)

    # The filters: another Group, or another category, leaves it out.
    other = client_a.get(OVERVIEW, query_string={"org_group": "Group Z"}).json
    assert other["kpis"]["in_approval"] == 0 and other["board"]["total"] == 0
    same = client_a.get(OVERVIEW, query_string={"org_group": GROUP["org_group"]}).json
    assert same["board"]["total"] == 1


def test_an_escalated_step_needs_attention_first(client_a):
    bia = flow.submitted(client_a)
    step = current_step(db.session.get(BiancaAssessment, bia["id"]))
    assert step is not None
    step.escalated_at = now_utc() - timedelta(days=1)
    db.session.commit()
    as_admin(client_a)
    body = client_a.get(OVERVIEW).json
    assert body["kpis"]["escalated"] == 1 and body["board"]["escalated"] == 1
    first = body["attention"]["items"][0]
    assert first["kind"] == "escalated" and first["assessment_id"] == bia["id"]


# --- window exceptions ----------------------------------------------------------------------


def test_the_exceptions_summary_and_an_exception_ending_unused(client_a):
    _grant(3)
    far = _grant(30, reason="new_group")
    ended = _grant(-2)
    as_admin(client_a)
    body = client_a.get(OVERVIEW).json
    summary = body["exceptions"]
    assert (summary["active"], summary["expiring"], summary["unused"]) == (2, 1, 1)
    assert summary["granted_this_month"] == 3
    (item,) = summary["expiring_items"]
    assert item["reason_label"] == "Annual review" and item["bias"] == []
    kinds = [row["kind"] for row in body["attention"]["items"]]
    assert "exception_ending" in kinds
    assert body["kpis"]["active_exceptions"] == 2

    # A BIA started under it: used, and no longer in Needs attention.
    bia = client_a.post("/api/bianca/assessments", json=GROUP).json
    row = db.session.get(BiancaAssessment, bia["id"])
    row.exception_id = ended.id
    db.session.commit()
    assert client_a.get(OVERVIEW).json["exceptions"]["unused"] == 0
    # The reason filter.
    only_new = client_a.get(OVERVIEW, query_string={"reason": "new_group"}).json
    assert only_new["exceptions"]["active"] == 1
    expiring = client_a.get(OVERVIEW).json["exceptions"]["expiring_items"]
    assert far.id not in [i["id"] for i in expiring]  # ends in 30 days: not expiring


# --- renewals -------------------------------------------------------------------------------


def test_an_overdue_renewal_with_no_draft_needs_attention(client_a):
    final = _final(client_a)
    row = db.session.get(BiancaAssessment, final["id"])
    row.finalised_at = now_utc() - timedelta(days=400)
    db.session.commit()
    as_admin(client_a)
    body = client_a.get(OVERVIEW).json
    overdue = next(b for b in body["renewals"]["buckets"] if b["bucket"] == "overdue")
    assert (overdue["total"], overdue["no_draft"]) == (1, 1)
    assert body["kpis"]["overdue_no_draft"] == 1
    item = next(i for i in body["attention"]["items"] if i["kind"] == "overdue_renewal")
    assert item["org_group"] == GROUP["org_group"] and item["age_days"] > 0

    # An active exception for the Group takes it off the list.
    _grant(10)
    kinds = [i["kind"] for i in client_a.get(OVERVIEW).json["attention"]["items"]]
    assert "overdue_renewal" not in kinds


# --- health ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("client_a")
def test_reminder_runs_are_recorded_and_read_as_health(app, client_a):
    as_admin(client_a)
    assert client_a.get(OVERVIEW).json["health"]["state"] == "never"

    result: Result = app.test_cli_runner().invoke(
        args=["bianca", "run-reminders", "--ignore-window"]
    )
    assert result.exit_code == 0, result.output
    run = db.session.scalar(db.select(BiancaJobRun))
    assert run.job == job_runs.REMINDERS and run.error is None and run.result is not None
    health = client_a.get(OVERVIEW).json["health"]
    assert health["state"] == "running" and health["last_completed_at"]

    db.session.add(
        BiancaJobRun(job=job_runs.REMINDERS, started_at=now_utc(), error="RuntimeError: boom")
    )
    db.session.add_all(
        [
            EmailOutbox(
                to=["x@example.co.id"],
                subject="BIA",
                html_body="x",
                status="failed",
                attempts=99,
                related_type="bianca_assessments",
            ),
            EmailOutbox(
                to=["y@example.co.id"],
                subject="SCCA",
                html_body="y",
                status="failed",
                attempts=99,
                related_type="scca_assessments",
            ),
        ]
    )
    db.session.commit()
    body = client_a.get(OVERVIEW).json
    assert body["health"]["state"] == "failing"
    assert body["health"]["emails"]["failed"] == 1  # only the BIA's
    kinds = [i["kind"] for i in body["attention"]["items"]]
    assert "scheduler" in kinds and "emails_failed" in kinds


# --- window campaign ------------------------------------------------------------------------


def test_the_annual_review_campaign_counts_the_groups_due_by_the_cut_off(win_client, monkeypatch):
    monkeypatch.setattr(
        "app.services.bianca.control_center.local_today", lambda _now=None: WIN_TODAY
    )
    version = config.active_version()
    assert version is not None
    _mark_windowed(version, "annual_review")
    _add_window(
        version,
        ["annual_review"],
        WIN_TODAY - timedelta(days=1),
        WIN_TODAY + timedelta(days=14),
        due_by=WIN_TODAY + timedelta(days=30),
        reminder_days=[7],
        name="Q2 Annual Window",
    )
    alan = db.session.scalar(db.select(User).filter_by(username=ALAN["email"]))
    db.session.add(
        BiancaAssessment(
            config_version_id=version.id,
            ref_no="BIA-2026-0099",
            directorate=GROUP["directorate"],
            sub_directorate=GROUP["sub_directorate"],
            org_group=GROUP["org_group"],
            status="final",
            assessment_reason="new_group",
            created_by_id=alan.id,
            bcm_coordinator_id=alan.id,
            finalised_at=datetime.combine(WIN_TODAY - timedelta(days=355), datetime.min.time()),
        )
    )
    db.session.commit()

    body = win_client.get(OVERVIEW).json
    windows_part = body["windows"]
    assert windows_part["off"] is False
    (reason,) = windows_part["reasons"]
    assert reason["code"] == "annual_review" and reason["open"]["name"] == "Q2 Annual Window"
    campaign = windows_part["campaign"]
    assert campaign["phase"] == "open" and campaign["days_left"] == 14
    assert (campaign["in_scope"], campaign["not_started"], campaign["started_percent"]) == (1, 1, 0)
    assert campaign["cut_off"] == (WIN_TODAY + timedelta(days=30)).isoformat()
    assert [n["kind"] for n in campaign["notices"]] == ["open", "reminder"]
    assert campaign["notices"][1]["state"] == "scheduled"

    # Outside the window's scope: the Group filter leaves it out.
    other = win_client.get(OVERVIEW, query_string={"org_group": "Group Z"}).json
    assert other["windows"]["campaign"]["in_scope"] == 0
