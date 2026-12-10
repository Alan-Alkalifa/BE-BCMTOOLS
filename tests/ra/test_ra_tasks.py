"""Task Management: buildings (RA HO, RA Branch), disasters and incidents (Sites) waiting for
approval, the emails to their approvers, and the RA activity in the audit log."""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, Menu, RaCrisisEvent, RaLocation
from app.services import menus
from app.services.menus import SITES_MENU
from app.services.ra import approvals, reminders
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import ADDRESS, approve_location, sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create

TASKS = "/api/tasks"
LOCATIONS = "/api/ra/locations"
AUDIT = "/api/admin/audit/events"
MONDAY = datetime(2026, 10, 5, 2, 0)  # 09:00 WIB
APPROVER = {"email": "dewi.approver@example.co.id", "name": "Dewi Approver"}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    sign_in(signed_in, ALAN, roles=("bcm_user",))
    return signed_in


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        approvals.mail,
        "send",
        lambda to, subject, html, **kw: (
            sent.append({"to": to, "subject": subject, "html": html}) or True
        ),
    )
    return sent


def add_building(client, name="Menara Sentraya", **fields):
    response = client.post(LOCATIONS, json={**ADDRESS, "name": name, **fields})
    assert response.status_code == 201, response.json
    return response.json


def test_a_new_building_and_incident_wait_on_task_management(ra, mails):
    approver = make_user(APPROVER, roles=("bcm_management",))
    admin = make_user(
        {"email": "bcm.admin@example.co.id", "name": "BCM Admin"}, roles=("bcm_admin",)
    )
    building = add_building(ra)
    # Every approver who opens Master building (where it is reviewed), but the requester, is
    # told at once.
    notice = mails[-1]
    assert notice["subject"] == "Waiting for your approval: New building: Menara Sentraya"
    assert admin.email in notice["to"] and "alan@example.co.id" not in notice["to"]
    assert approver.email not in notice["to"]
    assert f"/admin/buildings/{building['id']}" in notice["html"]

    sign_in(ra, ALAN, roles=("bcm_admin",))
    incident = ra.post(
        "/api/ra/crises",
        json={"hazard_code": "H01", "latitude": -6.2, "longitude": 106.8, "radius_m": 1000},
    )  # fmt: skip
    assert incident.status_code == 201, incident.json
    assert mails[-1]["subject"].startswith("Approve the disaster: Disaster DS-")

    # A BCM user (no approval rights) has no Sites tab. An approver sees the disaster on Sites
    # and the building on RA HO (buildings are added with their RA).
    sign_in(ra, ALAN, roles=("bcm_user",))
    assert "sites" not in [tab["module"] for tab in ra.get(TASKS).json["tabs"]]
    assert ra.get(TASKS, query_string={"module": "sites"}).json["module"] != "sites"
    sign_in(ra, RINA, roles=("bcm_management",))
    data = ra.get(TASKS, query_string={"module": "sites"}).json
    assert data["module"] == "sites" and data["oversees"] is True
    assert {"module": "sites", "total": 1} in data["tabs"]
    assert (data["counts"]["disaster"], data["counts"]["incident"]) == (1, 0)
    (disaster,) = data["items"]
    assert (disaster["type"], disaster["module"], disaster["action"], disaster["url"]) == (
        "disaster", "sites", "declare", f"/disasters/{incident.json['id']}"
    )  # fmt: skip
    sites = {"module": "sites"}
    assert ra.get(TASKS, query_string={**sites, "type": "disaster"}).json["total"] == 1
    assert ra.get(TASKS, query_string={**sites, "type": "incident"}).json["total"] == 0

    # Buildings are only for who opens Master building (BCM admin): BCM management has none.
    assert ra.get(TASKS, query_string={"module": "ra"}).json["counts"]["building"] == 0
    assert (
        "building"
        not in {row["module"]: row for row in ra.get(f"{TASKS}/summary").json["modules"]}["ra"]
    )
    sign_in(ra, RINA, roles=("bcm_admin",))
    ho = ra.get(TASKS, query_string={"module": "ra"}).json
    assert ho["counts"]["building"] == 1
    (task,) = [row for row in ho["items"] if row["type"] == "building"]
    assert (task["module"], task["ref"], task["kind"]) == ("ra", building["code"], "head_office")
    assert task["title"] == "New building: Menara Sentraya" and task["mine"] is True
    assert task["url"] == f"/admin/buildings/{building['id']}"
    assert task["requested_by"] == ALAN["name"]
    assert ra.get(TASKS, query_string={"module": "ra", "q": "sentraya"}).json["total"] == 1
    assert ra.get(TASKS, query_string={"module": "ra_branch"}).json["counts"]["building"] == 0
    # Task Management sends no reminders: the approvers are the administrators.
    assert ra.post(f"{TASKS}/building/{building['id']}/remind").status_code in (404, 405)
    assert "can_remind" not in task
    # The Home overview counts the building under RA HO and the disaster under Sites.
    glance = {row["module"]: row for row in ra.get(f"{TASKS}/summary").json["modules"]}
    assert glance["sites"] == {
        "module": "sites",
        "oversees": True,
        "mine": 1,
        "in_approval": 1,
        "stuck": 0,
    }
    assert glance["ra"]["building"] == 1 and glance["ra_branch"]["building"] == 0

    # Once decided, it leaves the list.
    assert ra.post(f"{LOCATIONS}/{building['id']}/approve", json={}).status_code == 200
    assert ra.get(TASKS, query_string={"module": "ra"}).json["counts"]["building"] == 0


def test_waiting_buildings_and_incidents_are_reminded(ra, mails):
    make_user(APPROVER, roles=("bcm_management",))
    bcm = make_user({"email": "bcm.head@example.co.id", "name": "BCM Head"}, roles=("bcm_admin",))
    building = add_building(ra)
    row = db.session.get(RaLocation, building["id"])
    row.requested_at = MONDAY
    sign_in(ra, ALAN, roles=("bcm_admin",))
    point = {"latitude": -6.2, "longitude": 106.8, "radius_m": 500}
    incident = ra.post("/api/ra/crises", json={"hazard_code": "H01", **point}).json
    event = db.session.get(RaCrisisEvent, incident["id"])
    event.created_at = MONDAY
    db.session.commit()
    mails.clear()

    # Monday 10:00: the incident has waited an hour, the building no working day yet.
    result = reminders.run(MONDAY + timedelta(hours=1))
    assert (result.approvals_reminded, result.approvals_escalated) == (1, 0)
    assert mails[-1]["subject"].startswith("Reminder: Disaster DS-")
    assert reminders.run(MONDAY + timedelta(hours=1, minutes=30)).approvals_reminded == 0
    # Saturday night, outside the window: the incident is still reminded and escalated.
    late = MONDAY + timedelta(days=5, hours=14)
    result = reminders.run(late)
    assert result.skipped == "Outside the sending window."
    assert (result.approvals_reminded, result.approvals_escalated) == (1, 1)
    escalation = next(m for m in mails if m["subject"].startswith("Escalation: Disaster"))
    assert bcm.email in escalation["to"]

    # The building: after 3 working days (Thursday), then every 2, escalated after 7.
    mails.clear()
    db.session.get(RaCrisisEvent, incident["id"]).status = "open"
    db.session.commit()
    assert reminders.run(MONDAY + timedelta(days=2, hours=1)).approvals_reminded == 0
    thursday = MONDAY + timedelta(days=3, hours=1)
    assert reminders.run(thursday).approvals_reminded == 1
    assert mails[-1]["subject"] == "Reminder: New building: Menara Sentraya waits for approval"
    assert reminders.run(thursday).approvals_reminded == 0
    wednesday = MONDAY + timedelta(days=9, hours=1)
    result = reminders.run(wednesday)
    assert (result.approvals_reminded, result.approvals_escalated) == (1, 1)


def test_ra_activity_in_the_audit_log(ra, mails):
    building = approve_location(add_building(ra, name="Griya CIMB Niaga 2"))
    url = f"{LOCATIONS}/{building['id']}"
    assert ra.put(url, json={"address": "Jl. Raya Bintaro"}).status_code == 200
    tree = [
        {"level": 1, "caller": "LIC", "contact_name": "Budi", "division": "GA", "mobile": "0812"}
    ]
    assert ra.put(f"{url}/call-tree", json={"entries": tree}).status_code == 200
    assert ra.put(f"{url}/call-tree", json={"entries": tree}).status_code == 200  # no change
    assessment = create(ra, location_id=building["id"])
    rated = ra.put(
        f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": sample_ratings_body()[:2]}
    )
    assert rated.status_code == 200
    assert (
        ra.put(
            f"{ASSESSMENTS}/{assessment['id']}", json={"lic_phone": "0899-1111-2222"}
        ).status_code
        == 200
    )
    other = add_building(ra, name="Menara Sentraya")

    sign_in(ra, ALAN, roles=("administrator",))
    log = ra.get(AUDIT, query_string={"kind": "ra", "per_page": 50}).json["items"]
    events = [row["event"] for row in log]
    for event in (
        "ra.building_updated",
        "ra.building_call_tree_saved",
        "ra.assessment_created",
        "ra.ratings_saved",
        "ra.assessment_updated",
        "ra.building_approval_requested",
        "ra.approval_notice_sent",
    ):
        assert event in events, event
    assert events.count("ra.building_call_tree_saved") == 1
    updated = next(row for row in log if row["event"] == "ra.building_updated")
    assert updated["detail"]["fields"] == ["address"]
    assert updated["detail"]["building"] == "Griya CIMB Niaga 2"
    saved = next(row for row in log if row["event"] == "ra.building_call_tree_saved")
    assert (saved["detail"]["rows"], saved["detail"]["before"]) == (1, 0)
    ratings = next(row for row in log if row["event"] == "ra.ratings_saved")
    assert ratings["detail"]["ref_no"] == assessment["ref_no"]
    assert len(ratings["detail"]["hazards"]) == 2

    # One building with its RAs; a search by RA reference; a group.
    mine = ra.get(AUDIT, query_string={"kind": "ra", "building_id": building["id"]}).json
    assert mine["total"] >= 5
    assert all(row["detail"].get("building_id") in (building["id"], None) for row in mine["items"])
    assert other["id"] not in {row["detail"].get("building_id") for row in mine["items"]}
    found = ra.get(AUDIT, query_string={"kind": "ra", "q": assessment["ref_no"]}).json["items"]
    assert found and {row["detail"]["ref_no"] for row in found} == {assessment["ref_no"]}
    group = ra.get(AUDIT, query_string={"kind": "ra", "group": "assessments"}).json["items"]
    assert {row["event"] for row in group} <= {
        "ra.assessment_created", "ra.assessment_updated", "ra.ratings_saved"
    }  # fmt: skip
    # The sign-in and admin view no longer mixes RA in.
    plain = ra.get(AUDIT).json["items"]
    assert not any(row["event"].startswith("ra.") for row in plain)


def test_both_reminder_commands_run(app, ra, mails):
    """The scheduler runs `flask scca run-reminders` and `flask ra run-reminders` in turn."""
    add_building(ra)
    runner = app.test_cli_runner()
    scca = runner.invoke(args=["scca", "run-reminders", "--ignore-window"])
    assert scca.exit_code == 0, scca.output
    assert "renewal notices" in scca.output and "approval reminders" not in scca.output
    result = runner.invoke(args=["ra", "run-reminders", "--ignore-window"])
    assert result.exit_code == 0, result.output
    assert "0 approval reminders, 0 approval escalations" in result.output


def set_sites_menu(active: bool) -> None:
    """Administration > Menus: switch the Sites menu (code "locations") on or off."""
    row = db.session.scalar(db.select(Menu).filter_by(code=SITES_MENU))
    if row is None:
        row = Menu(code=SITES_MENU, label="Sites", route="/sites")
        db.session.add(row)
    row.is_active = active
    db.session.commit()


def waiting_building_and_incident(client):
    """A building and a disaster both waiting for approval since Monday 09:00 WIB."""
    make_user(APPROVER, roles=("bcm_management",))
    building = add_building(client)
    db.session.get(RaLocation, building["id"]).requested_at = MONDAY
    sign_in(client, ALAN, roles=("bcm_admin",))
    point = {"latitude": -6.2, "longitude": 106.8, "radius_m": 500}
    incident = client.post("/api/ra/crises", json={"hazard_code": "H01", **point}).json
    db.session.get(RaCrisisEvent, incident["id"]).created_at = MONDAY
    db.session.commit()
    return building, incident


def test_with_the_sites_menu_off_events_send_no_email_and_buildings_keep_theirs(ra, mails):
    set_sites_menu(False)
    building, incident = waiting_building_and_incident(ra)
    # Declaring a disaster emails nobody.
    assert not any(mail["subject"].startswith("Approve the disaster") for mail in mails)
    notice = db.session.scalars(
        db.select(AuditEvent).filter_by(
            event="ra.approval_notice_sent",
            target_type=RaCrisisEvent.__tablename__,
            target_id=incident["id"],
        )
    ).one()
    assert notice.detail["sent"] is False and notice.detail["skipped"] == "Sites menu off"
    mails.clear()

    # Hours later, and past the escalation time: no disaster reminder or escalation.
    result = reminders.run(MONDAY + timedelta(hours=6))
    assert (result.approvals_reminded, result.approvals_escalated) == (0, 0)
    event = db.session.get(RaCrisisEvent, incident["id"])
    assert (event.approval_reminders_sent or 0, event.approval_escalated_at) == (0, None)
    # The building is reminded as usual: after 3 working days, inside the window.
    thursday = MONDAY + timedelta(days=3, hours=1)
    assert reminders.run(thursday).approvals_reminded == 1
    assert db.session.get(RaLocation, building["id"]).approval_reminders_sent == 1


def test_switching_sites_back_on_sends_one_reminder_per_waiting_event(ra, mails):
    set_sites_menu(False)
    _, incident = waiting_building_and_incident(ra)
    for hours in range(1, 9):  # a working day of runs while Sites is off
        assert reminders.run(MONDAY + timedelta(hours=hours)).approvals_reminded == 0
    mails.clear()

    set_sites_menu(True)
    back = MONDAY + timedelta(hours=9)
    result = reminders.run(back)
    # One reminder and the escalation (already due), not one per hour it waited.
    assert (result.approvals_reminded, result.approvals_escalated) == (1, 1)
    assert sorted(mail["subject"].split(":")[0] for mail in mails) == ["Escalation", "Reminder"]
    event = db.session.get(RaCrisisEvent, incident["id"])
    assert event.approval_reminders_sent == 1
    # Then the normal interval (every hour), and the escalation never again.
    assert reminders.run(back + timedelta(minutes=30)).approvals_reminded == 0
    result = reminders.run(back + timedelta(hours=1))
    assert (result.approvals_reminded, result.approvals_escalated) == (1, 0)


def test_the_sites_menu_on_keeps_the_declared_email(ra, mails):
    set_sites_menu(True)
    _, incident = waiting_building_and_incident(ra)
    assert any(mail["subject"].startswith("Approve the disaster:") for mail in mails)
    assert menus.sites_shown() is True
    assert incident["status"] == "pending"
