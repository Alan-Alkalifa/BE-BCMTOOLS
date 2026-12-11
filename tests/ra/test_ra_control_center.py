"""RA HO and RA Branch > BCM Control Center, as SCCA's (tests/scca/test_scca_control_center.py):
who may open it, the menus, its counts agree with Monitoring and the BCM board, its filters,
the window exceptions summary and statuses, the Annual review campaign, configuration status,
reminder and email health, the job runs, and the Needs attention list."""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    EmailOutbox,
    Permission,
    RaAssessment,
    RaFormulaVersion,
    RaJobRun,
    RaLocation,
    RaWindowException,
    Role,
)
from app.services.ra import control_center, job_runs
from app.services.scca.workdays import now_utc
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create, final_ra
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers
from tests.ra.test_ra_windows import (
    NOW,
    TODAY,
    add_window,
    at,
    building,
    days,
    grant,
    renewable,
    start,
    windowed,
)

OVERVIEW = "/api/ra/control-center/overview"
EXCEPTIONS = "/api/ra/window-exceptions"
KINDS = ("head_office", "branch")


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


@pytest.fixture
def fixed(monkeypatch):
    """The windows tests' clock (15 Oct 2026, 10:00 WIB) for the Control Center too."""
    at(monkeypatch, TODAY)
    monkeypatch.setattr(control_center, "now_utc", lambda: NOW)


def as_admin(client):
    return sign_in(client, RINA, roles=["bcm_admin"])


def overview(client, kind="head_office", query="") -> dict:
    response = client.get(f"{OVERVIEW}?kind={kind}{query}")
    assert response.status_code == 200, response.json
    return response.json


def submitted(client) -> dict:
    """An RA in approval, waiting at its first step (Prepared by, Alan)."""
    assessment = complete_assessment(client)
    assign(client, assessment, ho_signers())
    assert act(client, assessment, "submit").status_code == 200
    return assessment


def reader_role(*codes: str) -> None:
    role = Role(code="cc_reader", name="Control Center reader", is_system=False)
    role.permissions = list(
        db.session.scalars(db.select(Permission).where(Permission.code.in_(codes)))
    )
    db.session.add(role)
    db.session.commit()


# --- access and menus -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_only_bcm_admin_and_administrators_open_the_control_center(ra, kind):
    assert ra.get(f"{OVERVIEW}?kind={kind}").status_code == 403  # BCM User
    sign_in(ra, RINA, roles=["bcm_management"])
    assert ra.get(f"{OVERVIEW}?kind={kind}").status_code == 403
    as_admin(ra)
    assert overview(ra, kind)["kind"] == kind
    sign_in(ra, RINA, roles=["administrator"])
    assert overview(ra, kind)["kind"] == kind


def test_each_module_has_its_own_permission(ra):
    reader_role("ra.access", "ra_branch.access", "ra.control_center.view")
    sign_in(ra, RINA, roles=["cc_reader"])
    assert ra.get(f"{OVERVIEW}?kind=head_office").status_code == 200
    refused = ra.get(f"{OVERVIEW}?kind=branch")
    assert refused.status_code == 403
    assert "RA Branch" in refused.json["message"]


def test_the_menus_replace_window_exceptions_with_the_control_center(ra):
    as_admin(ra)
    tree = ra.get("/api/me/menu").json["items"]
    for group, route in (("ra", "/ra/control-center"), ("ra_branch", "/ra-branch/control-center")):
        module = next(item for item in tree if item["code"] == group)
        codes = [child["code"] for child in module["children"]]
        assert f"{group}.control_center" in codes
        assert f"{group}.window_exceptions" not in codes
        centre = next(c for c in module["children"] if c["code"] == f"{group}.control_center")
        assert centre["route"] == route


def test_a_role_without_the_board_exceptions_or_configuration_gets_none_of_them(ra):
    reader_role("ra.access", "ra.control_center.view")
    sign_in(ra, RINA, roles=["cc_reader"])
    body = overview(ra)
    assert body["board"] is None and body["exceptions"] is None and body["config"] is None
    assert body["kpis"]["active_exceptions"] is None
    assert body["kpis"]["expiring_exceptions"] is None
    assert body["health"]["outbox_link"] is False
    assert [b["bucket"] for b in body["renewals"]["buckets"]] == ["overdue", "due_30", "due_90"]


# --- counts ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_counts_agree_with_monitoring_for_each_module(ra, kind):
    late = building(ra, kind, "Late place")
    final_ra(
        ra, late["id"], period_year=2024, due=(now_utc() - timedelta(days=12)).date().isoformat()
    )
    soon = building(ra, kind, "Soon place")
    final_ra(
        ra, soon["id"], period_year=2024, due=(now_utc() + timedelta(days=20)).date().isoformat()
    )
    later = building(ra, kind, "Later place")
    final_ra(
        ra, later["id"], period_year=2024, due=(now_utc() + timedelta(days=60)).date().isoformat()
    )
    as_admin(ra)

    body = overview(ra, kind)
    cards = ra.get(f"/api/ra/monitoring/overview?kind={kind}").json["cards"]
    kpis = body["kpis"]
    assert kpis["in_approval"] == cards["in_signoff"]
    assert kpis["drafts"] == cards["drafts"] + cards["need_revision"] + cards["in_revision"]
    assert kpis["final"] == cards["assessed"] == 3
    for key in ("waiting_submission", "need_revision", "in_revision", "escalated"):
        assert kpis[key] == cards[key], key
    for key in ("overdue", "due_30", "due_90"):
        assert kpis[key] == cards[key] == 1, key
    renewals = ra.get(f"/api/ra/monitoring/renewals?kind={kind}").json
    buckets = {b["bucket"]: b for b in body["renewals"]["buckets"]}
    assert buckets["overdue"] == {
        "bucket": "overdue",
        "label": "Overdue",
        "total": 1,
        "with_draft": 0,
        "no_draft": 1,
    }
    assert sum(b["total"] for b in buckets.values()) == renewals["total"]
    assert kpis["overdue_no_draft"] == 1
    overdue = [i for i in body["attention"]["items"] if i["kind"] == "overdue_renewal"]
    assert [i["location_id"] for i in overdue] == [late["id"]]
    assert body["board"]["total"] == 0


def test_an_ra_in_approval_counts_on_the_board_as_the_board_tab_does(ra):
    assessment = submitted(ra)
    as_admin(ra)
    body = overview(ra)
    board = ra.get("/api/ra/approvals/board?kind=head_office").json
    assert body["kpis"]["in_approval"] == board["total"] == body["board"]["total"] == 1
    assert body["board"]["steps"] == [
        {
            "step": "prepared_by",
            "step_title": body["board"]["steps"][0]["step_title"],
            "step_short": "LIC",
            "waiting": 1,
            "oldest_working_days": 0,
            "escalated": 0,
        }
    ]
    longest = body["board"]["longest"][0]
    assert longest["id"] == assessment["id"]
    # The board tab's row shape, so the same dialogs act on it.
    assert set(board["items"][0]) <= set(longest)
    # RA Branch has its own board.
    assert overview(ra, "branch")["board"]["total"] == 0


def test_an_escalated_step_comes_first_in_needs_attention(ra):
    assessment = submitted(ra)
    late = building(ra, name="Late place")
    final_ra(
        ra, late["id"], period_year=2024, due=(now_utc() - timedelta(days=3)).date().isoformat()
    )
    row = db.session.get(RaAssessment, assessment["id"])
    row.submitted_at = now_utc() - timedelta(days=21)
    db.session.commit()
    as_admin(ra)

    body = overview(ra)
    assert body["kpis"]["escalated"] == 1 and body["board"]["escalated"] == 1
    first = body["attention"]["items"][0]
    assert first["kind"] == "escalated" and first["assessment_id"] == assessment["id"]
    assert first["age_unit"] == "working_days" and first["age_days"] >= 7
    kinds = [i["kind"] for i in body["attention"]["items"]]
    assert kinds.index("escalated") < kinds.index("overdue_renewal") < kinds.index("scheduler")


def test_filters_narrow_every_count_but_not_configuration_or_health(ra):
    submitted(ra)
    as_admin(ra)
    everything = overview(ra)
    assert everything["kpis"]["in_approval"] == 1
    narrowed = overview(ra, query="&reason=annual_review")
    assert narrowed["kpis"]["in_approval"] == 0 and narrowed["board"]["total"] == 0
    elsewhere = overview(ra, query="&directorate=NOWHERE")
    assert elsewhere["kpis"]["in_approval"] == 0 and elsewhere["board"]["total"] == 0
    # The same filters in Monitoring give the same count.
    cards = ra.get("/api/ra/monitoring/overview?kind=head_office&directorate=NOWHERE").json
    assert cards["cards"]["in_signoff"] == 0
    assert elsewhere["config"] == everything["config"]
    assert elsewhere["health"]["state"] == everything["health"]["state"]


def test_a_building_waiting_for_approval_too_long_needs_attention(ra):
    response = ra.post(
        "/api/ra/locations",
        json={"name": "Plaza Waiting", "address": "Jl. Sudirman 1", **_address()},
    )
    assert response.status_code == 201, response.json
    place = db.session.get(RaLocation, response.json["id"])
    assert place.approval_status == "pending"
    place.requested_at = now_utc() - timedelta(days=14)
    db.session.commit()
    as_admin(ra)
    items = overview(ra)["attention"]["items"]
    waiting = [i for i in items if i["kind"] == "location_waiting"]
    assert [i["location_id"] for i in waiting] == [place.id]
    assert waiting[0]["age_unit"] == "working_days" and waiting[0]["age_days"] > 3
    assert not any(
        i["kind"] == "location_waiting" for i in overview(ra, "branch")["attention"]["items"]
    )


def _address() -> dict:
    from tests.ra.ra_seed import ADDRESS

    return ADDRESS


# --- window exceptions ----------------------------------------------------------------------


def test_exception_statuses_and_the_summary(ra, fixed):
    windowed("new_building")
    as_admin(ra)
    ending = grant(ra, reason="new_building", location_name="Plaza A", ends_on=days(3).isoformat())
    assert ending.status_code == 201, ending.json
    grant(ra, reason="new_building", location_name="Plaza B", ends_on=days(40).isoformat())
    ended = grant(ra, reason="new_building", location_name="Plaza C", ends_on=days(5).isoformat())
    row = db.session.get(RaWindowException, ended.json["id"])
    row.ends_on = TODAY - timedelta(days=2)
    db.session.commit()

    def names(status):
        items = ra.get(f"{EXCEPTIONS}?kind=head_office&status={status}").json["items"]
        return [item["location_name"] for item in items]

    assert names("expiring") == ["Plaza A"]
    assert names("unused") == ["Plaza C"]
    assert names("used") == []
    assert sorted(names("active")) == ["Plaza A", "Plaza B"]
    assert ra.get(f"{EXCEPTIONS}?kind=head_office&status=bad").status_code == 422

    body = overview(ra)
    summary = body["exceptions"]
    assert summary["active"] == 2 and summary["expiring"] == 1 and summary["unused"] == 1
    assert summary["granted_this_month"] == 3
    assert [item["id"] for item in summary["expiring_items"]] == [ending.json["id"]]
    assert summary["expiring_items"][0]["state"] == "expiring"
    assert body["kpis"]["active_exceptions"] == 2 and body["kpis"]["expiring_exceptions"] == 1
    assert any(
        i["kind"] == "exception_ending" and i["exception_id"] == ending.json["id"]
        for i in body["attention"]["items"]
    )
    # RA Branch's exceptions are its own.
    assert overview(ra, "branch")["exceptions"]["active"] == 0


def test_an_exception_an_ra_was_started_under_is_used(ra, fixed):
    windowed("new_building")
    as_admin(ra)
    place = building(ra, name="Plaza Used")
    granted = grant(ra, reason="new_building", location_id=place["id"], ends_on=days(5).isoformat())
    assert granted.status_code == 201, granted.json
    started = start(ra, place["id"])
    assert started.status_code == 201, started.json
    used = db.session.get(RaAssessment, started.json["id"])
    assert used.window_exception_id == granted.json["id"]
    row = db.session.get(RaWindowException, granted.json["id"])
    row.ends_on = TODAY - timedelta(days=1)
    db.session.commit()
    items = ra.get(f"{EXCEPTIONS}?kind=head_office&status=used").json["items"]
    assert [item["id"] for item in items] == [granted.json["id"]]
    assert items[0]["assessments"][0]["id"] == started.json["id"]


# --- window campaign ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_the_annual_review_campaign_counts_buildings_due_by_the_cut_off(ra, fixed, kind):
    windowed("annual_review", kind=kind)
    add_window(
        ["annual_review"],
        TODAY - timedelta(days=5),
        TODAY + timedelta(days=20),
        due_by=TODAY + timedelta(days=30),
        name="Annual review Oct",
        kind=kind,
    )
    renewable(ra, "Due in the window", due=days(10), kind=kind)
    renewable(ra, "Due next year", due=days(200), kind=kind)
    as_admin(ra)

    windows = overview(ra, kind)["windows"]
    assert windows["off"] is False
    campaign = windows["campaign"]
    assert campaign["phase"] == "open" and campaign["days_left"] == 20
    assert campaign["in_scope"] == 1 and campaign["not_started"] == 1
    assert campaign["started_percent"] == 0
    states = {(n["kind"], n["days_before"]): n["state"] for n in campaign["notices"]}
    assert states[("reminder", 30)] == "skipped"  # before the window opened
    assert states[("reminder", 14)] == "scheduled"
    assert states[("reminder", 3)] == "scheduled"
    # The other module has no window.
    other = "branch" if kind == "head_office" else "head_office"
    assert overview(ra, other)["windows"] == {"off": True, "reasons": [], "campaign": None}


def test_a_started_annual_review_counts_as_a_draft(ra, fixed):
    windowed("annual_review")
    add_window(["annual_review"], TODAY - timedelta(days=5), TODAY + timedelta(days=20))
    place, _ = renewable(ra, "Started place", due=days(10))
    started = start(ra, place["id"], reason="annual_review")
    assert started.status_code == 201, started.json
    as_admin(ra)
    campaign = overview(ra)["windows"]["campaign"]
    assert campaign["in_scope"] == 1 and campaign["draft"] == 1
    assert campaign["started_percent"] == 100 and campaign["open_drafts"] == 1


# --- configuration and health ---------------------------------------------------------------


def test_a_configuration_draft_waiting_too_long_needs_attention(ra):
    requester = make_user({"email": "dewi@example.co.id", "name": "Dewi"})
    db.session.add(
        RaFormulaVersion(
            code="V.99",
            kind="head_office",
            name="Next version",
            status="draft",
            requested_by=requester,
            requested_at=now_utc() - timedelta(days=14),
        )
    )
    db.session.commit()
    as_admin(ra)
    body = overview(ra)
    assert body["config"]["active"]["code"]
    waiting = body["config"]["waiting"][0]
    assert waiting["code"] == "V.99" and waiting["requested_by"] == "Dewi"
    assert waiting["working_days_waiting"] > 3
    assert any(i["kind"] == "config_waiting" for i in body["attention"]["items"])
    # RA Branch's configuration is its own.
    assert overview(ra, "branch")["config"]["waiting"] == []


def test_a_draft_on_an_older_version_is_counted(ra):
    made = create(ra)
    older = RaFormulaVersion(code="V.00", kind="head_office", name="Older", status="retired")
    db.session.add(older)
    db.session.flush()
    db.session.get(RaAssessment, made["id"]).formula_version_id = older.id
    db.session.commit()
    as_admin(ra)
    assert overview(ra)["config"]["drafts_on_older_versions"] == 1


def test_health_reads_the_reminder_runs_and_the_module_emails(ra, app):
    as_admin(ra)
    assert overview(ra)["health"]["state"] == "never"

    result = app.test_cli_runner().invoke(args=["ra", "run-reminders", "--ignore-window"])
    assert result.exit_code == 0, result.output
    run = db.session.scalars(db.select(RaJobRun)).one()
    assert run.job == job_runs.REMINDERS and run.error is None and run.finished_at
    assert run.result is not None and "reminded" in run.result

    head_office = create(ra)
    branch_place = building(ra, "branch", "Branch place")
    rows = [
        ("sent", 1, "ra_assessments", head_office["id"]),
        ("sent", 1, "ra_assessments", head_office["id"]),
        ("failed", 1, "ra_assessments", head_office["id"]),
        ("failed", 3, "ra_assessments", head_office["id"]),
        ("failed", 3, "ra_locations", branch_place["id"]),  # RA Branch's
        ("failed", 3, "scca_assessments", 1),  # not RA's
    ]
    for status, attempts, related_type, related_id in rows:
        db.session.add(
            EmailOutbox(
                to=["x@example.co.id"],
                subject="RA",
                html_body="<p>x</p>",
                status=status,
                attempts=attempts,
                related_type=related_type,
                related_id=related_id,
            )
        )
    db.session.commit()
    health = overview(ra)["health"]
    assert health["state"] == "running" and health["last_run"]["error"] is None
    assert health["emails"] == {"days": 7, "sent": 2, "retrying": 1, "failed": 1}
    assert health["outbox_link"] is False  # BCM Admin has no audit log
    attention = overview(ra)["attention"]["items"]
    assert any(i["kind"] == "emails_failed" for i in attention)
    branch = overview(ra, "branch")["health"]
    assert branch["emails"]["failed"] == 1 and branch["state"] == "running"


def test_a_reminder_run_that_fails_is_recorded_and_raised(ra):
    def broken():
        raise RuntimeError("SMTP down")

    with pytest.raises(RuntimeError):
        job_runs.run(job_runs.REMINDERS, broken)
    run = db.session.scalars(db.select(RaJobRun)).one()
    assert run.error == "RuntimeError: SMTP down"
    as_admin(ra)
    body = overview(ra)
    assert body["health"]["state"] == "failing"
    assert any(i["kind"] == "scheduler" for i in body["attention"]["items"])


def test_a_skipped_run_is_a_run_but_not_completed(ra):
    from app.services.ra.admin_config import settings

    settings().reminders_enabled = False
    db.session.commit()
    from app.services.ra import reminders

    job_runs.run(job_runs.REMINDERS, lambda: reminders.run(ignore_window=True))
    run = db.session.scalars(db.select(RaJobRun)).one()
    assert run.skipped == "Reminders are off in RA configuration."
    assert job_runs.last_completed() is None
    as_admin(ra)
    health = overview(ra)["health"]
    assert health["state"] == "running" and health["last_completed_at"] is None


def test_a_late_scheduler_is_flagged_in_working_hours(ra, monkeypatch):
    db.session.add(
        RaJobRun(
            job=job_runs.REMINDERS,
            started_at=datetime(2026, 12, 9, 1, 0),  # 08:00 WIB, a Wednesday
            finished_at=datetime(2026, 12, 9, 1, 1),
        )
    )
    db.session.commit()
    at_noon = datetime(2026, 12, 9, 5, 0)  # 12:00 WIB, four hours later
    monkeypatch.setattr(control_center, "now_utc", lambda: at_noon)
    as_admin(ra)
    assert overview(ra)["health"]["state"] == "late"
    # Outside the sending hours a quiet scheduler is not late.
    at_night = datetime(2026, 12, 9, 15, 0)  # 22:00 WIB
    monkeypatch.setattr(control_center, "now_utc", lambda: at_night)
    assert overview(ra)["health"]["state"] == "running"


def test_only_the_last_ninety_days_of_runs_are_kept(ra):
    old = RaJobRun(job=job_runs.REMINDERS, started_at=now_utc() - timedelta(days=120))
    db.session.add(old)
    db.session.commit()
    job_runs.run(job_runs.REMINDERS, lambda: None)
    assert db.session.scalar(db.select(db.func.count(RaJobRun.id))) == 1


def test_alan_the_bcm_user_gets_nothing(ra):
    sign_in(ra, ALAN)
    assert ra.get(f"{OVERVIEW}?kind=head_office").status_code == 403
