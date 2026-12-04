"""RA and RA Branch assessment windows, as SCCA's (tests/scca/test_scca_windows.py): reason
availability, windows in the configuration version, window exceptions, read-only drafts after
the window and its grace days, the Annual review cut-off, window emails, the rollout, and the
migration that turns the former assessment period (and the division list and team charts) into
version data. The clock is fixed."""

import importlib.util
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import (
    AuditEvent,
    RaAssessment,
    RaAssessmentWindow,
    RaDiagram,
    RaDivision,
    RaLocation,
    RaWindowNotice,
    User,
)
from app.services.ra import (
    assessments,
    imports,
    monitoring,
    notifications,
    renewals,
    scope,
    window_exceptions,
    window_notices,
    windows,
)
from app.services.ra.admin_config import settings
from app.services.ra.formula import active_version
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import ADDRESS, BRANCH_ADDRESS, open_ra_scope, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create_location, final_ra, team
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft, publish
from tests.ra.test_ra_import import GRIYA, IMPORT, NEW_BUILDING, plan, upload
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers
from tests.ra.test_ra_workflow import approve_all

TODAY = date(2026, 10, 15)
NOW = datetime(2026, 10, 15, 3, 0)  # 10:00 WIB, a Thursday
CURRENT = "/api/ra/windows/current"
EXCEPTIONS = "/api/ra/window-exceptions"
RENEWALS = "/api/ra/monitoring/renewals"
KINDS = ("head_office", "branch")
NINA = {"email": "nina@example.co.id", "name": "Nina"}
DEDE = {"email": "dede@example.co.id", "name": "Dede"}
ROOT = Path(__file__).resolve().parents[2]
CLOCKED = (assessments, imports, monitoring, renewals, scope, window_exceptions, windows)


def days(count: int) -> date:
    return TODAY + timedelta(days=count)


def at(monkeypatch, today: date) -> None:
    for module in CLOCKED:
        if hasattr(module, "local_today"):
            monkeypatch.setattr(module, "local_today", lambda: today)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    at(monkeypatch, TODAY)


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        notifications.mail,
        "send",
        lambda to, subject, html, **kw: (
            sent.append({"to": to, "subject": subject, "html": html}) or True
        ),
    )
    return sent


@pytest.fixture
def ra(signed_in, mails):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def windowed(*reasons: str, kind="head_office") -> None:
    """Mark reasons Windows only in the active version (as a published version would)."""
    version = active_version(kind)
    version.availability = {**(version.availability or {}), **dict.fromkeys(reasons, "windows")}
    db.session.commit()


def add_window(reasons, starts_on, ends_on, grace_days=0, due_by=None, kind="head_office", **more):
    row = RaAssessmentWindow(
        name=more.pop("name", f"{'/'.join(reasons)} {starts_on.isoformat()}"),
        reasons=list(reasons),
        starts_on=starts_on,
        ends_on=ends_on,
        grace_days=grace_days,
        reminder_days=[30, 14, 3],
        due_by=due_by,
        **more,
    )
    version = active_version(kind)
    version.windows.append(row)
    db.session.commit()
    return row


def building(client, kind="head_office", name="Griya"):
    extra = {"kind": "branch", **BRANCH_ADDRESS} if kind == "branch" else {}
    return create_location(client, name=name, **extra)


def start(client, location_id, reason="new_building", **fields):
    body = {
        "location_id": location_id,
        "period_year": 2026,
        "assessment_date": TODAY.isoformat(),
        "reason": reason,
        **team(),
        **fields,
    }
    return client.post(ASSESSMENTS, json=body)


def renewable(client, name="Griya", due=None, kind="head_office"):
    """A building with a final RA of last year, due on `due`."""
    place = building(client, kind, name)
    made = final_ra(client, place["id"], period_year=2025, due=(due or days(20)).isoformat())
    return place, made


def reason_state(client, reason, kind="head_office"):
    reasons = client.get(f"{CURRENT}?kind={kind}").json["reasons"]
    return next(row for row in reasons if row["code"] == reason)


def grant(client, kind="head_office", **body):
    body = {"ends_on": days(7).isoformat(), "note": "Early review for the audit", **body}
    return client.post(f"{EXCEPTIONS}?kind={kind}", json=body)


def bcm(client):
    sign_in(client, ALAN, roles=BCM_ADMIN)
    return client


# --- availability and starting ------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_every_reason_is_open_all_year_until_one_is_marked_windows_only(ra, kind):
    current = ra.get(f"{CURRENT}?kind={kind}").json
    assert current["today"] == TODAY.isoformat()
    assert {r["code"]: (r["availability"], r["open"]) for r in current["reasons"]} == {
        "annual_review": ("all_year", True),
        "new_building": ("all_year", True),
        "structural_change": ("all_year", True),
    }
    created = start(ra, building(ra, kind)["id"])
    assert created.status_code == 201, created.json
    assert created.json["window"] is None


@pytest.mark.parametrize("kind", KINDS)
def test_a_windows_only_reason_is_refused_outside_its_windows_of_that_module(ra, kind):
    other = "branch" if kind == "head_office" else "head_office"
    windowed("new_building", kind=kind)
    upcoming = add_window(["new_building"], days(10), days(40), kind=kind)
    place = building(ra, kind)
    refused = start(ra, place["id"])
    assert refused.status_code == 422, refused.json
    assert refused.json["error"] == "window_closed"
    assert "next one opens on 25 Oct 2026" in refused.json["details"]["reason"]
    state = reason_state(ra, "new_building", kind)
    assert state["open"] is False and state["next_window"]["key"] == upcoming.key
    # The other module is not limited.
    assert reason_state(ra, "new_building", other)["open"] is True

    add_window(["new_building"], days(-1), days(5), kind=kind)
    made = start(ra, place["id"])
    assert made.status_code == 201, made.json
    assert made.json["window"]["edit_until"] == days(5).isoformat()


def test_a_new_building_entered_with_its_ra_waits_for_the_window(ra):
    windowed("new_building")
    body = {
        "location": {**ADDRESS, "name": "Menara Sentraya"},
        "period_year": 2026,
        "assessment_date": TODAY.isoformat(),
        **team(),
    }
    refused = ra.post(f"{ASSESSMENTS}/new-building", json=body)
    assert refused.status_code == 422 and refused.json["error"] == "window_closed", refused.json
    assert db.session.query(RaLocation).count() == 0

    # BCM names the building that is not registered yet.
    bcm(ra)
    granted = grant(ra, reason="new_building", location_name="menara  sentraya")
    assert granted.status_code == 201, granted.json
    made = ra.post(f"{ASSESSMENTS}/new-building", json=body)
    assert made.status_code == 201, made.json
    assert made.json["window"]["exception"]["id"] == granted.json["id"]
    assert made.json["window"]["edit_until"] == granted.json["ends_on"]


def test_the_excel_import_waits_for_the_window_before_it_creates_the_building(ra):
    windowed("new_building")
    options = {
        "location": NEW_BUILDING,
        "assessment": plan(period_year=2026, assessment_date=TODAY.isoformat()),
    }
    refused = upload(ra, GRIYA.read_bytes(), IMPORT, options=options)
    assert refused.status_code == 422 and refused.json["error"] == "window_closed", refused.json
    assert db.session.query(RaLocation).count() == 0
    add_window(["new_building"], days(-1), days(5))
    made = upload(ra, GRIYA.read_bytes(), IMPORT, options=options)
    assert made.status_code == 201, made.json


# --- editing after the window -------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_draft_started_in_a_window_is_read_only_after_the_grace_days(ra, monkeypatch, kind):
    windowed("new_building", kind=kind)
    window = add_window(["new_building"], days(-5), TODAY, grace_days=3, kind=kind)
    created = start(ra, building(ra, kind)["id"])
    assert created.status_code == 201, created.json
    url = f"{ASSESSMENTS}/{created.json['id']}"
    assert created.json["window"]["phase"] == "open"
    assert created.json["window"]["edit_until"] == days(3).isoformat()
    assert created.json["window"]["window"]["key"] == window.key

    at(monkeypatch, days(2))
    body = ra.get(url).json
    assert body["window"]["phase"] == "grace" and body["can_edit"] is True
    assert ra.put(url, json={"lic_phone": "0812-0000-1111"}).status_code == 200

    at(monkeypatch, days(4))
    body = ra.get(url).json
    assert body["window"]["phase"] == "closed"
    assert (body["can_edit"], body["can_submit"]) == (False, False)
    for response in (
        ra.put(url, json={"lic_phone": "0812-0000-2222"}),
        ra.put(f"{url}/ratings", json={"ratings": []}),
        ra.post(f"{url}/submit", json={}),
    ):
        assert response.status_code == 409, response.json
        assert "read-only until the next window" in response.get_data(as_text=True)

    # A new window for the reason opens it again.
    add_window(["new_building"], days(4), days(9), kind=kind)
    assert ra.put(url, json={"lic_phone": "0812-0000-2222"}).status_code == 200
    assert ra.get(url).json["window"]["edit_until"] == days(9).isoformat()


def test_an_exception_reopens_a_closed_draft_until_it_ends(ra, monkeypatch):
    windowed("new_building")
    add_window(["new_building"], days(-5), TODAY)
    place = building(ra)
    created = start(ra, place["id"]).json
    url = f"{ASSESSMENTS}/{created['id']}"
    at(monkeypatch, days(2))
    assert ra.put(url, json={"lic_phone": "0812-0000-1111"}).status_code == 409
    bcm(ra)
    granted = grant(ra, reason="new_building", location_id=place["id"])
    assert granted.status_code == 201, granted.json
    assert ra.put(url, json={"lic_phone": "0812-0000-1111"}).status_code == 200
    assert ra.get(url).json["window"]["edit_until"] == days(7).isoformat()


def test_sign_off_continues_after_the_window_closes(ra, monkeypatch):
    windowed("new_building")
    add_window(["new_building"], days(-5), TODAY)
    made = complete_assessment(
        ra, location_id=building(ra)["id"], period_year=2026, assessment_date=TODAY.isoformat()
    )
    assign(ra, made, ho_signers())
    assert act(ra, made, "submit").status_code == 200
    at(monkeypatch, days(30))
    approve_all(ra, made)
    assert db.session.get(RaAssessment, made["id"]).status == "approved"


# --- annual review and structural change --------------------------------------------------------


def test_annual_review_covers_buildings_due_by_the_cut_off(ra):
    overdue, _ = renewable(ra, "Overdue", due=days(-10))
    later, _ = renewable(ra, "Later", due=days(80))
    windowed("annual_review")
    add_window(["annual_review"], days(-1), days(30), due_by=days(30))
    bcm(ra)  # BCM gets no bypass
    refused = start(ra, later["id"], reason="annual_review")
    assert refused.status_code == 422 and refused.json["error"] == "window_closed", refused.json
    assert "renewals due by 14 Nov 2026" in refused.json["details"]["location_id"]
    started = start(ra, overdue["id"], reason="annual_review")
    assert started.status_code == 201, started.json

    # An exception ignores the cut-off.
    assert grant(ra, reason="annual_review", location_id=later["id"]).status_code == 201
    started = start(ra, later["id"], reason="annual_review")
    assert started.status_code == 201, started.json


def test_an_overdue_building_takes_a_structural_change_only_with_an_exception(ra):
    place, _ = renewable(ra, due=days(-10))
    bcm(ra)
    lookup = "/api/ra/locations/scope?kind=head_office&reason=structural_change"
    assert str(place["id"]) in ra.get(lookup).json["problems"]
    refused = start(ra, place["id"], reason="structural_change")
    assert refused.status_code == 422, refused.json
    assert "overdue" in refused.json["details"]["location_id"]

    granted = grant(ra, reason="structural_change", location_id=place["id"])
    assert granted.status_code == 201, granted.json
    assert ra.get(lookup).json["problems"] == {}
    due = days(200).isoformat()
    started = start(ra, place["id"], reason="structural_change", due_date=due)
    assert started.status_code == 201, started.json


def test_renewals_generate_only_in_the_annual_review_window(ra):
    place, final = renewable(ra)
    windowed("annual_review")
    make_user(DEDE, org_level="D-2", mobile_phone="0817-7777-8888")
    licom = db.session.scalars(db.select(User.id).filter_by(username=DEDE["email"])).one()
    bcm(ra)
    listed = ra.get(RENEWALS).json
    row = listed["items"][0]
    assert listed["window"]["open"] is False
    assert row["can_generate"] is False and "no window is planned" in row["window_problem"]
    body = {"assessment_ids": [final["id"]], "licom_user_id": licom}
    result = ra.post(f"{RENEWALS}/generate", json=body).json
    assert result["created"] == [] and "no window is planned" in result["refused"][0]["reason"]

    add_window(["annual_review"], days(-1), days(30), due_by=days(10))
    row = ra.get(RENEWALS).json["items"][0]
    assert row["can_generate"] is False and "Not due by" in row["window_problem"]
    active_version("head_office").windows[0].due_by = days(30)
    db.session.commit()
    listed = ra.get(RENEWALS).json
    assert listed["window"]["window"]["ends_on"] == days(30).isoformat()
    assert listed["items"][0]["can_generate"] is True
    result = ra.post(f"{RENEWALS}/generate", json=body).json
    assert len(result["created"]) == 1, result
    assert db.session.get(RaAssessment, result["created"][0]["id"]).edit_until == days(30)


# --- window exceptions --------------------------------------------------------------------------


def test_window_exceptions_are_per_module_bcm_only_and_audited(ra):
    place = building(ra)
    windowed("new_building")
    assert ra.get(EXCEPTIONS).status_code == 403  # a bcm_user
    assert grant(ra, reason="new_building", location_id=place["id"]).status_code == 403
    bcm(ra)
    bad = grant(ra, reason="annual_review", location_id=None, ends_on=days(-1).isoformat())
    assert bad.status_code == 422
    assert set(bad.json["details"]) == {"reason", "ends_on", "location_id"}
    wrong = grant(ra, "branch", reason="structural_change", location_id=place["id"])
    assert wrong.json["details"] == {"location_id": "No such branch."}
    taken = grant(ra, reason="new_building", location_name="Griya")
    assert "Pick it from the list" in taken.json["details"]["location_name"]

    granted = grant(ra, reason="new_building", location_id=place["id"])
    assert granted.status_code == 201, granted.json
    assert granted.json["active"] is True and granted.json["location_name"] == "Griya"
    assert grant(ra, reason="new_building", location_id=place["id"]).status_code == 409
    one = f"{EXCEPTIONS}/{granted.json['id']}"
    assert ra.put(f"{one}?kind=branch", json={"note": "x"}).status_code == 404
    changed = ra.put(one, json={"ends_on": days(20).isoformat()})
    assert changed.status_code == 200 and changed.json["ends_on"] == days(20).isoformat()
    listed = ra.get(f"{EXCEPTIONS}?q=griya&reason=new_building").json
    assert [row["id"] for row in listed["items"]] == [granted.json["id"]]
    assert {r["code"] for r in listed["reasons"]} == {"new_building", "structural_change"}
    assert ra.get(f"{EXCEPTIONS}?kind=branch").json["items"] == []
    assert ra.delete(one).json["active"] is False
    assert ra.put(one, json={"note": "again"}).status_code == 409
    assert ra.get(f"{EXCEPTIONS}?status=revoked").json["items"][0]["id"] == granted.json["id"]
    events = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event.like("ra.window_exception_%"))
        .order_by(AuditEvent.id)
    ).all()  # fmt: skip
    assert [(e.event, e.detail["kind"]) for e in events] == [
        ("ra.window_exception_granted", "head_office"),
        ("ra.window_exception_changed", "head_office"),
        ("ra.window_exception_revoked", "head_office"),
    ]
    # An RA Branch exception needs RA Branch's permission.
    sign_in(ra, RINA, roles=("viewer",))
    assert ra.get(f"{EXCEPTIONS}?kind=branch").status_code == 403


# --- the configuration version ------------------------------------------------------------------


def window_body(**fields):
    return {
        "name": "Q4 review",
        "reasons": ["annual_review"],
        "starts_on": "2026-10-01",
        "ends_on": "2026-12-31",
        **fields,
    }


@pytest.mark.parametrize("kind", KINDS)
def test_windows_are_saved_in_a_draft_and_published_by_two_people(ra, kind):
    bcm(ra)
    active = active_version(kind).code
    frozen = ra.put(f"{VERSIONS}/{active}/windows?kind={kind}", json={"windows": []})
    assert frozen.status_code == 409
    version = draft(ra, kind)
    url = f"{VERSIONS}/{version['code']}/windows?kind={kind}"
    overlap = ra.put(url, json={"windows": [window_body(), window_body(name="Other")]})
    assert overlap.status_code == 422
    assert "can't overlap" in overlap.json["details"]["windows.1.starts_on"]
    saved = ra.put(
        url,
        json={"windows": [window_body(grace_days=5)], "availability": {"annual_review": "windows"}},
    )
    assert saved.status_code == 200, saved.json
    row = saved.json["windows"][0]
    assert row["due_by"] == "2026-12-31" and row["reminder_days"] == [30, 14, 3]
    assert saved.json["availability"] == {
        "annual_review": "windows",
        "new_building": "all_year",
        "structural_change": "all_year",
    }
    # Nothing applies before the publish.
    assert reason_state(ra, "annual_review", kind)["availability"] == "all_year"
    diff = ra.get(f"{VERSIONS}/{version['code']}/diff?kind={kind}").json["changes"]
    assert ("Availability", "Annual review", "Windows only") in {
        (c["part"], c["item"], c["to"]) for c in diff
    }
    assert ("Assessment windows", "Q4 review", "Opens on") in {
        (c["part"], c["item"], c["field"]) for c in diff
    }
    requested = ra.post(f"{VERSIONS}/{version['code']}/request-publish?kind={kind}")
    assert requested.status_code == 200, requested.json
    own = ra.post(f"{VERSIONS}/{version['code']}/publish?kind={kind}")
    assert own.status_code == 403
    ra.post(f"{VERSIONS}/{version['code']}/withdraw-request?kind={kind}")
    publish(ra, version)
    state = reason_state(ra, "annual_review", kind)
    assert state["open"] is True and state["window"]["key"] == row["key"]
    # The next draft keeps the window's key: it is the same campaign.
    assert draft(ra, kind)["windows"][0]["key"] == row["key"]
    assert db.session.query(AuditEvent).filter_by(event="ra.config_changed").count() == 1


def test_live_settings_are_saved_at_once_while_a_draft_exists(ra):
    bcm(ra)
    version = draft(ra)
    current = ra.get("/api/admin/ra-config/settings").json
    body = {k: v for k, v in current.items() if k not in ("updated_at", "updated_by")}
    saved = ra.put("/api/admin/ra-config/settings", json={**body, "reminder_after_days": 3})
    assert saved.status_code == 200, saved.json
    assert settings().reminder_after_days == 3
    rules = "/api/admin/ra-config/access-rules"
    rule = {"name": "Stand-in", "reasons": ["annual_review"], "levels": ["D-2"]}
    assert ra.post(rules, json=rule).status_code == 201
    assert "Stand-in" in [row["name"] for row in ra.get(rules).json["items"]]
    changes = ra.get(f"{VERSIONS}/{version['code']}/diff?kind=head_office").json["changes"]
    assert {row["part"] for row in changes} <= {"Version"}


def test_the_former_assessment_period_route_answers_from_the_windows(ra):
    url = "/api/ra/assessment-period"
    assert ra.get(url).json["limited"] is False
    windowed("new_building", "annual_review")
    add_window(["new_building", "annual_review"], days(10), days(40), due_by=days(40))
    state = ra.get(url).json
    assert (state["limited"], state["open"], state["next_opens"]) == (
        True,
        False,
        days(10).isoformat(),
    )
    assert set(state["limited_reasons"]) == {"new_building", "annual_review"}
    assert state["reason_note"] == "Opens on 25 Oct 2026"
    add_window(["new_building", "annual_review"], days(-2), days(2), due_by=days(2))
    state = ra.get(url).json
    assert (state["open"], state["until"]) == (True, days(2).isoformat())


# --- emails and rollout -------------------------------------------------------------------------


def test_annual_review_window_emails_go_out_once(ra, mails, monkeypatch):
    renewable(ra, "Griya")
    started, _ = renewable(ra, "Graha")
    make_user(NINA, roles=("bcm_user",), org_level="D-2", directorate="OPS")
    open_ra_scope(NINA)
    windowed("annual_review")
    window = add_window(["annual_review"], TODAY, days(40), due_by=days(60))
    mails.clear()
    # Graha's review is started in the window, so only Griya is left to start.
    bcm(ra)
    assert start(ra, started["id"], reason="annual_review").status_code == 201
    mails.clear()

    assert window_notices.run(NOW) == 1
    assert mails[0]["to"] == [NINA["email"]]
    assert "RA Annual review window open until 24 Nov 2026: 1 due" == mails[0]["subject"]
    assert "Griya" in mails[0]["html"] and "Graha" not in mails[0]["html"]
    assert window_notices.run(NOW) == 0  # once

    mails.clear()
    sent = window_notices.run(NOW + timedelta(days=27))  # 13 days left: the 14-day reminder
    assert sent == 2, mails
    to = {mail["to"][0]: mail["html"] for mail in mails}
    assert set(to) == {NINA["email"], ALAN["email"]}
    assert "Drafts to finish and submit" in to[ALAN["email"]]  # the assessor of the draft
    assert window_notices.run(NOW + timedelta(days=27)) == 0
    keys = {row.window_key for row in db.session.query(RaWindowNotice)}
    assert keys == {window.key}


def test_only_annual_review_windows_send_emails(ra, mails):
    renewable(ra)
    make_user(NINA, roles=("bcm_user",), org_level="D-2", directorate="OPS")
    open_ra_scope(NINA)
    windowed("new_building")
    add_window(["new_building"], TODAY, days(20))
    assert window_notices.run(NOW) == 0


def test_transition_gives_drafts_started_before_the_windows_an_end_date(ra, monkeypatch):
    created = start(ra, building(ra)["id"]).json
    url = f"{ASSESSMENTS}/{created['id']}"
    assert windows.transition(days(10)) == {"reasons": {}, "drafts": 0}
    windowed("new_building")
    assert windows.transition(days(10)) == {
        "reasons": {"head_office": ["new_building"]},
        "drafts": 1,
    }
    at(monkeypatch, days(11))
    assert ra.get(url).json["window"]["phase"] == "closed"
    # Back to all year: nothing is locked.
    active_version("head_office").availability = None
    db.session.commit()
    assert ra.get(url).json["can_edit"] is True


# --- the migration ------------------------------------------------------------------------------


def migration():
    path = next((ROOT / "migrations/versions").glob("*a5c7e9b1d3f6_*.py"))
    spec = importlib.util.spec_from_file_location("ra_windows_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def convert(period: dict) -> None:
    settings().assessment_period = json.loads(json.dumps(period))
    db.session.commit()
    migration()._convert_period(db.session.connection())
    db.session.commit()
    db.session.expire_all()


def described(kind):
    version = active_version(kind)
    return version.availability, [
        (w.name, w.starts_on, w.ends_on, w.due_by, w.repeat_yearly, w.reasons)
        for w in version.windows
    ]


def test_the_migration_turns_a_date_period_into_a_window_of_both_modules(ra):
    year = date.today().year
    convert(
        {
            "head_office": {
                "limit": True,
                "mode": "dates",
                "repeat_yearly": True,
                "periods": [{"start_date": "2026-12-01", "end_date": "2027-01-31"}],
            }
        }
    )
    both = ["new_building", "annual_review"]
    expected = (
        {"new_building": "windows", "annual_review": "windows"},
        [
            (
                "Assessment period",
                date(year - 1, 12, 1),
                date(year, 1, 31),
                date(year + 1, 1, 31),
                True,
                both,
            )
        ],
    )
    # The branch followed the head office's period.
    assert described("head_office") == expected
    assert described("branch") == expected


def test_the_migration_turns_quarters_into_one_window_each_and_leaves_off_modules(ra):
    year = date.today().year - 1
    convert(
        {
            "head_office": {"limit": False},
            "branch": {
                "limit": True,
                "mode": "quarters",
                "quarters": [1, 4],
                "same_as_head_office": False,
            },
        }
    )
    assert described("head_office") == (None, [])
    _availability, rows = described("branch")
    assert [(row[0], row[1], row[2], row[4]) for row in rows] == [
        ("Q1 (Jan to Mar)", date(year, 1, 1), date(year, 3, 31), True),
        ("Q4 (Oct to Dec)", date(year, 10, 1), date(year, 12, 31), True),
    ]
    convert({"branch": {"limit": True, "mode": "quarters", "quarters": [2]}})
    assert len(described("branch")[1]) == 2  # run again: nothing is added twice


def test_the_migration_copies_divisions_and_charts_into_the_versions(ra):
    db.session.add(RaDivision(id=7, name="Treasury", mtd="0-4 hours", critical_rating="Critical"))
    db.session.add(
        RaDiagram(
            kind="branch", diagram="call_tree", filename="t.png", content_type="image/png",
            width=1, height=1, size=3, sha256="a" * 64, data=b"png",
        )
    )  # fmt: skip
    bcm(ra)
    version = draft(ra)
    module = migration()
    for _ in range(2):
        module._copy_divisions(db.session.connection())
        module._copy_diagrams(db.session.connection())
        db.session.commit()
    db.session.expire_all()
    for kind in KINDS:
        assert [(d.ref, d.name) for d in active_version(kind).divisions] == [(7, "Treasury")]
    copied = ra.get(f"{VERSIONS}/{version['code']}/divisions?kind=head_office").json["items"]
    assert [row["id"] for row in copied] == [7]
    assert [d.diagram for d in active_version("branch").diagrams] == ["call_tree"]
    assert active_version("head_office").diagrams == []
    # The former route answers from RA HO's active version.
    assert [row["name"] for row in ra.get("/api/ra/divisions").json["items"]] == ["Treasury"]
