"""SCCA assessment windows (PRD 3 Dec 2026): reason availability, campaign windows in the
configuration version, window exceptions, read-only drafts after the window and its grace
days, the Annual review cut-off, window emails and the rollout."""

from datetime import date, timedelta

from app.extensions import db
from app.models import (
    AuditEvent,
    SccaAssessment,
    SccaAssessmentWindow,
    SccaFormulaVersion,
    SccaWindowNotice,
)
from app.services.scca import config as scca_config
from app.services.scca import reminders, window_notices, windows
from app.services.scca.formula import active_version
from app.services.scca.workdays import local_today, now_utc
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import add_application, give_final
from tests.scca.test_scca_approval import mails, ready, url  # noqa: F401
from tests.scca.test_scca_config import BASE, BOB, as_admin, publish, start_draft
from tests.scca.test_scca_scope import CITRA, DIMAS, DINA, apps, header, people

TODAY = local_today()
EXCEPTIONS = "/api/scca/window-exceptions"
RENEWALS = "/api/scca/monitoring/renewals"


def windowed(*reasons: str) -> None:
    """Mark reasons Windows only in the active version (as a published version would)."""
    version = active_version()
    for item in version.list_items:
        if item.list == "assessment_reason" and item.code in reasons:
            item.attrs = {**(item.attrs or {}), "availability": "windows"}
    db.session.commit()
    scca_config.forget()


def add_window(reasons, starts_on, ends_on, grace_days=0, due_by=None, name=None):
    row = SccaAssessmentWindow(
        name=name or f"{'/'.join(reasons)} {starts_on.isoformat()}",
        reasons=list(reasons),
        starts_on=starts_on,
        ends_on=ends_on,
        grace_days=grace_days,
        reminder_days=[30, 14, 3],
        due_by=due_by,
    )
    version = active_version()
    version.windows.append(row)
    db.session.commit()
    scca_config.forget()
    return row


def later(monkeypatch, days: int) -> None:
    """Pretend today is `days` from now for the window rules."""
    monkeypatch.setattr(windows, "local_today", lambda: TODAY + timedelta(days=days))


def new_app(client, **fields):
    return client.post("/api/scca/assessments", json=header(**fields))


# --- availability ---------------------------------------------------------------------------


def test_every_reason_is_open_all_year_until_one_is_marked_windows_only(signed_in):
    current = signed_in.get("/api/scca/windows/current").json
    assert current["today"] == TODAY.isoformat()
    assert {r["code"]: (r["availability"], r["open"]) for r in current["reasons"]} == {
        "new_application": ("all_year", True),
        "system_change": ("all_year", True),
        "annual_review": ("all_year", True),
    }
    created = new_app(signed_in)
    assert created.status_code == 201
    assert created.json["window"] is None


def test_a_windows_only_reason_is_refused_outside_its_windows(signed_in):
    windowed("new_application")
    upcoming = add_window(
        ["new_application"], TODAY + timedelta(days=10), TODAY + timedelta(days=40)
    )
    refused = new_app(signed_in)
    assert refused.status_code == 422
    assert refused.json["error"] == "window_closed"
    assert "next one opens on" in refused.json["details"]["assessment_reason"]
    reason = next(
        r
        for r in signed_in.get("/api/scca/windows/current").json["reasons"]
        if r["code"] == "new_application"
    )
    assert reason["open"] is False and reason["next_window"]["key"] == upcoming.key

    # System change stays open all year.
    assert next(
        r
        for r in signed_in.get("/api/scca/windows/current").json["reasons"]
        if r["code"] == "system_change"
    )["open"]


def test_a_draft_started_in_a_window_is_read_only_after_the_grace_days(signed_in, monkeypatch):
    windowed("new_application")
    window = add_window(["new_application"], TODAY - timedelta(days=5), TODAY, grace_days=3)
    created = new_app(signed_in)
    assert created.status_code == 201, created.json
    assert created.json["window"]["phase"] == "open"
    assert created.json["window"]["edit_until"] == (TODAY + timedelta(days=3)).isoformat()
    assert created.json["window"]["window"]["key"] == window.key

    later(monkeypatch, 2)
    body = signed_in.get(url(created.json)).json
    assert body["window"]["phase"] == "grace" and body["permissions"]["can_edit"] is True
    assert signed_in.put(url(created.json), json={"it_support": "IT Ops"}).status_code == 200

    later(monkeypatch, 4)
    body = signed_in.get(url(created.json)).json
    assert body["window"]["phase"] == "closed"
    assert body["permissions"]["can_edit"] is False and body["permissions"]["can_submit"] is False
    refused = signed_in.put(url(created.json), json={"it_support": "IT"})
    assert refused.status_code == 409
    assert "read-only until the next window" in refused.json["message"]
    assert signed_in.post(url(created.json, "submit")).status_code == 409


def test_a_new_window_reopens_a_closed_draft(signed_in, monkeypatch):
    windowed("new_application")
    add_window(["new_application"], TODAY - timedelta(days=5), TODAY)
    created = new_app(signed_in).json
    add_window(["new_application"], TODAY + timedelta(days=30), TODAY + timedelta(days=40))
    later(monkeypatch, 31)
    assert signed_in.put(url(created), json={"it_support": "IT"}).status_code == 200
    draft = db.session.get(SccaAssessment, created["id"])
    assert draft.edit_until == TODAY + timedelta(days=40)


def test_approval_continues_after_the_window_closes(signed_in, monkeypatch):
    windowed("new_application")
    add_window(["new_application"], TODAY - timedelta(days=5), TODAY)
    created = ready(signed_in)
    assert signed_in.post(url(created, "submit")).status_code == 200
    later(monkeypatch, 10)
    assert signed_in.get(url(created)).json["window"]["phase"] is None


# --- Annual review cut-off and System change ---------------------------------------------------


def test_annual_review_covers_applications_due_by_the_cut_off(signed_in):
    dina, *_ = people()
    overdue, active, _other = apps()
    windowed("annual_review")
    add_window(
        ["annual_review"], TODAY - timedelta(days=1), TODAY + timedelta(days=30), due_by=TODAY
    )
    sign_in(signed_in, DINA)
    refused = new_app(signed_in, assessment_reason="annual_review", application_id=active.id)
    assert refused.status_code == 422 and "application_id" in refused.json["details"]
    started = new_app(signed_in, assessment_reason="annual_review", application_id=overdue.id)
    assert started.status_code == 201, started.json

    # An exception ignores the cut-off.
    as_admin(signed_in)
    granted = signed_in.post(
        EXCEPTIONS,
        json={
            "reason": "annual_review",
            "application_id": active.id,
            "ends_on": (TODAY + timedelta(days=7)).isoformat(),
            "note": "Early renewal for the audit",
        },
    )
    assert granted.status_code == 201, granted.json
    sign_in(signed_in, DINA)
    started = new_app(signed_in, assessment_reason="annual_review", application_id=active.id)
    assert started.status_code == 201, started.json
    assert started.json["window"]["exception"]["id"] == granted.json["id"]
    assert started.json["window"]["edit_until"] == granted.json["ends_on"]


def test_an_overdue_application_takes_a_system_change_only_with_an_exception(signed_in):
    people()
    overdue, *_ = apps()
    sign_in(signed_in, DINA)
    due = (TODAY + timedelta(days=365)).isoformat()
    refused = new_app(
        signed_in, assessment_reason="system_change", application_id=overdue.id, due_date=due
    )
    assert refused.status_code == 422

    as_admin(signed_in)
    signed_in.post(
        EXCEPTIONS,
        json={
            "reason": "system_change",
            "application_id": overdue.id,
            "ends_on": TODAY.isoformat(),
            "note": "Urgent patch",
        },
    )
    sign_in(signed_in, DINA)
    items = signed_in.get("/api/scca/applications?reason=system_change").json["items"]
    assert next(i for i in items if i["application_code"] == "OVR")["available"] is True
    started = new_app(
        signed_in, assessment_reason="system_change", application_id=overdue.id, due_date=due
    )
    assert started.status_code == 201, started.json


def test_renewals_generate_only_in_the_annual_review_window(signed_in):
    dina, *_ = people()
    apps()
    sign_in(signed_in, DINA)
    rows = {r["application_code"]: r for r in signed_in.get(RENEWALS).json["items"]}
    assert rows["OVR"]["can_generate"] is True and rows["OVR"]["window_problem"] is None

    windowed("annual_review")
    body = signed_in.get(RENEWALS).json
    assert body["window"]["availability"] == "windows" and body["window"]["open"] is False
    overdue = next(r for r in body["items"] if r["application_code"] == "OVR")
    assert overdue["can_generate"] is False
    assert "assessment window" in overdue["window_problem"]

    add_window(["annual_review"], TODAY, TODAY + timedelta(days=10), due_by=TODAY)
    rows = {r["application_code"]: r for r in signed_in.get(RENEWALS).json["items"]}
    assert rows["OVR"]["can_generate"] is True


# --- exceptions -----------------------------------------------------------------------------


def test_window_exceptions_are_bcm_admin_only_and_audited(signed_in):
    windowed("new_application")
    assert signed_in.get(EXCEPTIONS).status_code == 403  # BCM User
    as_admin(signed_in)
    listing = signed_in.get(EXCEPTIONS).json
    assert {r["code"] for r in listing["reasons"]} == {"new_application", "system_change"}

    body = {
        "reason": "new_application",
        "application_code": "PAYX",
        "application_name": "Payments X",
        "ends_on": (TODAY + timedelta(days=400)).isoformat(),  # no maximum
        "note": "Go-live moved up",
    }
    assert signed_in.post(EXCEPTIONS, json={**body, "note": ""}).status_code == 422
    past = {**body, "ends_on": (TODAY - timedelta(days=1)).isoformat()}
    assert "ends_on" in signed_in.post(EXCEPTIONS, json=past).json["details"]
    granted = signed_in.post(EXCEPTIONS, json=body)
    assert granted.status_code == 201 and granted.json["active"] is True
    assert signed_in.post(EXCEPTIONS, json=body).status_code == 409  # one active at a time
    taken = signed_in.post(EXCEPTIONS, json={**body, "application_code": "OCTO"})
    assert "application list" in taken.json["details"]["application_code"]
    annual = signed_in.post(EXCEPTIONS, json={**body, "reason": "annual_review"})
    assert annual.status_code == 422  # Annual review is open all year here

    # The new application can be started under it, by code (case-insensitive).
    sign_in(signed_in, ALAN)
    started = new_app(signed_in, application_code="payx", application_name="Payments X")
    assert started.status_code == 201, started.json
    assert new_app(signed_in, application_code="OTHER").status_code == 422

    as_admin(signed_in)
    item = f"{EXCEPTIONS}/{granted.json['id']}"
    changed = signed_in.put(item, json={"ends_on": TODAY.isoformat()})
    assert changed.json["ends_on"] == TODAY.isoformat() and changed.json["updated_by"] == "Rina"
    revoked = signed_in.delete(item).json
    assert revoked["active"] is False and revoked["revoked_by"] == "Rina"
    assert signed_in.put(item, json={"note": "x"}).status_code == 409
    assert signed_in.get(f"{EXCEPTIONS}?status=revoked").json["items"][0]["id"] == revoked["id"]
    assert signed_in.get(f"{EXCEPTIONS}?status=bad").status_code == 422
    names = [
        e.event
        for e in db.session.scalars(
            db.select(AuditEvent).where(AuditEvent.event.like("scca.window_exception%"))
        )
    ]
    assert names == [
        "scca.window_exception_granted",
        "scca.window_exception_changed",
        "scca.window_exception_revoked",
    ]


# --- configuration --------------------------------------------------------------------------


def reasons_payload(draft: dict, **availability) -> list[dict]:
    items = []
    for item in draft["lists"]["assessment_reason"]:
        attrs = dict(item["attrs"] or {})
        if item["code"] in availability:
            attrs["availability"] = availability[item["code"]]
        items.append({**{k: item[k] for k in ("code", "label", "active")}, "attrs": attrs})
    return items


def test_windows_are_part_of_the_configuration_version(signed_in):
    draft = start_draft(signed_in)
    bad = signed_in.put(
        f"{BASE}/V4.3/lists/assessment_reason",
        json={"items": reasons_payload(draft, annual_review="sometimes")},
    )
    index = [i["code"] for i in draft["lists"]["assessment_reason"]].index("annual_review")
    assert bad.json["details"][f"items.{index}.attrs.availability"] == "All year or Windows only."
    response = signed_in.put(
        f"{BASE}/V4.3/lists/assessment_reason",
        json={"items": reasons_payload(draft, annual_review="windows", new_application="windows")},
    )
    assert response.status_code == 200, response.json

    q1 = {
        "name": "Annual review Q1",
        "reasons": ["annual_review"],
        "starts_on": "2027-01-04",
        "ends_on": "2027-03-31",
        "grace_days": 5,
        "reminder_days": [3, 30, 14, 14],
    }
    overlap = {**q1, "name": "Overlap", "starts_on": "2027-03-31", "ends_on": "2027-04-30"}
    refused = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [q1, overlap]})
    assert "Overlaps Annual review Q1" in refused.json["details"]["windows.1.starts_on"]
    backwards = {**q1, "starts_on": "2027-04-01"}
    assert signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [backwards]}).status_code == 422
    unknown = {**q1, "reasons": ["nope"]}
    assert signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [unknown]}).status_code == 422

    saved = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [q1]}).json["windows"]
    assert saved[0]["due_by"] == "2027-03-31"  # the cut-off defaults to the end date
    assert saved[0]["reminder_days"] == [30, 14, 3]
    key = saved[0]["key"]
    renamed = {**q1, "key": key, "name": "Annual review 2027 Q1"}
    saved = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [renamed]}).json["windows"]
    assert saved[0]["key"] == key

    sections = {c["section"] for c in signed_in.get(f"{BASE}/V4.3/diff").json["changes"]}
    assert "Assessment windows" in sections

    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")
    as_admin(signed_in, RINA)
    copied = signed_in.post(BASE, json={}).json
    assert copied["windows"][0]["key"] == key


# --- emails ---------------------------------------------------------------------------------


def test_annual_review_window_emails_go_out_once(signed_in, mails):  # noqa: F811
    people()
    apps()
    make_user(RINA, roles=["bcm_admin"])  # BCM: no window email
    windowed("annual_review")
    window = add_window(
        ["annual_review"], TODAY, TODAY + timedelta(days=60), due_by=TODAY + timedelta(days=30)
    )
    now = now_utc()
    # The D-2 and D-1 of OTAAI (OVR overdue; ACT is not due by the cut-off), the D-2 of CEBB.
    assert window_notices.run(now) == 3
    opened = {m["to"][0]: m for m in mails if "window open" in m["subject"]}
    assert set(opened) == {DINA["email"], DIMAS["email"], CITRA["email"]}
    assert "OVR" in opened[DINA["email"]]["html"]
    assert "ACT" not in opened[DINA["email"]]["html"]
    assert "CEB" in opened[CITRA["email"]]["html"]
    assert window_notices.run(now) == 0  # nothing twice

    # Dina starts OVR; 30 days before the end, a reminder for what is not started, and the
    # draft's editors.
    sign_in(signed_in, DINA)
    overdue_id = db.session.scalar(
        db.select(SccaAssessment.application_id).where(SccaAssessment.application_code == "OVR")
    )
    started = new_app(signed_in, assessment_reason="annual_review", application_id=overdue_id)
    assert started.status_code == 201, started.json
    window.ends_on = TODAY + timedelta(days=30)
    db.session.commit()
    mails.clear()
    assert window_notices.run(now) == 2  # Dimas has nothing left: OVR is started
    reminded = {m["to"][0]: m for m in mails}
    assert set(reminded) == {DINA["email"], CITRA["email"]}
    assert "closes in 30 days" in reminded[DINA["email"]]["subject"]
    assert "Drafts to finish" in reminded[DINA["email"]]["html"]
    assert "Not started yet" not in reminded[DINA["email"]]["html"]
    assert window_notices.run(now) == 0
    keys = set(db.session.scalars(db.select(SccaWindowNotice.window_key)))
    assert keys == {window.key}


def test_window_emails_only_for_annual_review_windows(signed_in, mails):  # noqa: F811
    people()
    apps()
    windowed("new_application")
    add_window(["new_application"], TODAY, TODAY + timedelta(days=3))
    assert window_notices.run(now_utc()) == 0
    assert reminders.run(now_utc(), ignore_window=True).window_notices == 0


# --- rollout --------------------------------------------------------------------------------


def test_transition_gives_drafts_started_before_the_windows_an_end_date(signed_in):
    created = new_app(signed_in).json
    assert windows.transition(TODAY)["reasons"] == []
    windowed("new_application")
    result = windows.transition(TODAY + timedelta(days=30))
    assert result == {"reasons": ["new_application"], "drafts": 1}
    assert db.session.get(SccaAssessment, created["id"]).edit_until == TODAY + timedelta(days=30)
    assert windows.transition(TODAY)["drafts"] == 0  # set once


def test_demo_does_not_check_windows(signed_in):
    from app.services.scca import demo

    windowed("new_application", "annual_review", "system_change")
    assert demo.seed(ALAN["email"], "Demo-Check-2026-x")["sccas"]


# --- the live configuration decides (review findings, 3 Dec 2026) -----------------------------


def test_a_reason_back_to_all_year_unlocks_its_closed_drafts(signed_in, monkeypatch):
    windowed("new_application")
    add_window(["new_application"], TODAY - timedelta(days=5), TODAY)
    created = new_app(signed_in).json
    later(monkeypatch, 3)
    assert signed_in.put(url(created), json={"it_support": "IT"}).status_code == 409

    version = active_version()
    for item in version.list_items:
        if item.code == "new_application":
            item.attrs = {**item.attrs, "availability": "all_year"}
    db.session.commit()
    scca_config.forget()
    body = signed_in.get(url(created)).json
    assert body["window"]["phase"] is None and body["permissions"]["can_edit"] is True
    assert signed_in.put(url(created), json={"it_support": "IT"}).status_code == 200


def test_transition_from_an_unpublished_draft_version_locks_nothing(signed_in, monkeypatch):
    created = new_app(signed_in).json
    start_draft(signed_in)
    draft = db.session.scalars(db.select(SccaFormulaVersion).filter_by(code="V4.3")).one()
    for item in draft.list_items:
        if item.code == "new_application":
            item.attrs = {**item.attrs, "availability": "windows"}
    db.session.commit()
    scca_config.forget()
    assert windows.transition(TODAY)["drafts"] == 1
    later(monkeypatch, 1)
    sign_in(signed_in, ALAN)
    assert signed_in.put(url(created), json={"it_support": "IT"}).status_code == 200


def test_a_draft_on_an_older_version_follows_the_live_availability(signed_in):
    app = add_application("ANN", "Annual app")
    give_final(app)
    created = new_app(signed_in).json  # New application, on V4.2
    draft = start_draft(signed_in)
    reasons = [
        {
            **{k: item[k] for k in ("code", "label", "active")},
            "attrs": {
                **item["attrs"],
                **({"availability": "windows"} if item["code"] == "annual_review" else {}),
            },
        }
        for item in draft["lists"]["assessment_reason"]
    ]
    saved = signed_in.put(f"{BASE}/V4.3/lists/assessment_reason", json={"items": reasons})
    assert saved.status_code == 200, saved.json
    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")
    sign_in(signed_in, ALAN, roles=["bcm_admin"])  # BCM: the access scope opens every app
    assert signed_in.get(url(created)).json["formula_version"] == "V4.2"
    moved = signed_in.put(
        url(created), json=header(assessment_reason="annual_review", application_id=app.id)
    )
    assert moved.status_code == 422 and moved.json["error"] == "window_closed", moved.json


def test_manage_rows_say_when_a_draft_is_closed(signed_in, monkeypatch):
    windowed("new_application")
    add_window(["new_application"], TODAY - timedelta(days=5), TODAY)
    created = new_app(signed_in).json
    row = signed_in.get("/api/scca/assessments?mine=1&status=draft").json["items"][0]
    assert (row["window_phase"], row["edit_until"]) == ("open", TODAY.isoformat())
    later(monkeypatch, 2)
    row = signed_in.get("/api/scca/assessments?mine=1&status=draft").json["items"][0]
    assert row["id"] == created["id"] and row["window_phase"] == "closed"


# --- windows that repeat every year ------------------------------------------------------------


def _years_ago(day, years):
    return windows._shift(day, -years)


def test_a_yearly_window_opens_again_every_year(signed_in):
    windowed("new_application")
    row = add_window(
        ["new_application"],
        _years_ago(TODAY - timedelta(days=3), 2),
        _years_ago(TODAY + timedelta(days=3), 2),
        grace_days=2,
        name="New applications yearly",
    )
    row.repeat_yearly = True
    db.session.commit()
    created = new_app(signed_in)
    assert created.status_code == 201, created.json
    state = created.json["window"]
    assert state["edit_until"] == (TODAY + timedelta(days=5)).isoformat()
    assert state["window"]["starts_on"] == (TODAY - timedelta(days=3)).isoformat()
    assert state["window"]["name"].endswith(str((TODAY - timedelta(days=3)).year))
    assert state["window"]["repeat_yearly"] is True

    current = {r["code"]: r for r in signed_in.get("/api/scca/windows/current").json["reasons"]}
    assert current["new_application"]["open"] is True
    # Each year's run has its own email key.
    runs = windows.occurrences(row, TODAY)
    assert len({run.notice_key for run in runs}) == len(runs)


def test_a_yearly_window_is_the_next_one_before_its_first_year(signed_in):
    windowed("new_application")
    row = add_window(["new_application"], TODAY + timedelta(days=400), TODAY + timedelta(days=430))
    row.repeat_yearly = True
    db.session.commit()
    assert new_app(signed_in).status_code == 422
    nxt = windows.next_window("new_application")
    assert nxt is not None and nxt.starts_on == TODAY + timedelta(days=400)


def test_yearly_windows_are_checked_in_every_year(signed_in):
    start_draft(signed_in)
    q1 = {
        "name": "Q1 every year",
        "reasons": ["annual_review"],
        "starts_on": "2027-01-01",
        "ends_on": "2027-03-31",
        "repeat_yearly": True,
    }
    clash = {**q1, "name": "Q1 2029", "starts_on": "2029-02-01", "ends_on": "2029-02-28",
             "repeat_yearly": False}  # fmt: skip
    refused = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [q1, clash]})
    assert refused.status_code == 422, (refused.status_code, refused.json)
    assert "Overlaps Q1 every year" in refused.json["details"]["windows.1.starts_on"]
    too_long = {**q1, "ends_on": "2028-01-01"}  # would overlap its own next run
    refused = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [too_long]})
    assert "shorter than a year" in refused.json["details"]["windows.0.ends_on"]
    # Dates near the end of the calendar are refused (a yearly run or the grace end would pass
    # 9999-12-31): 422 with the field, never a 500.
    far = {**q1, "starts_on": "9999-12-01", "ends_on": "9999-12-31"}
    refused = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [far]})
    assert refused.status_code == 422, refused.status_code
    assert set(refused.json["details"]) >= {"windows.0.starts_on", "windows.0.ends_on"}
    q3 = {**q1, "name": "Q3 every year", "starts_on": "2027-07-01", "ends_on": "2027-09-30"}
    saved = signed_in.put(f"{BASE}/V4.3/windows", json={"windows": [q1, q3]})
    assert saved.status_code == 200, saved.json
    assert [w["repeat_yearly"] for w in saved.json["windows"]] == [True, True]


def test_window_dates_never_overflow_on_older_rows():
    """A row saved before the 2000-2100 check: the next run and the grace end stay on the last
    date instead of raising."""
    from types import SimpleNamespace

    from app.services.scca import windows as svc

    row = SimpleNamespace(
        starts_on=date(9999, 12, 1), ends_on=date(9999, 12, 31), repeat_yearly=True, grace_days=90
    )
    assert svc.spans(row, 9999, 10000)[-1] == (date.max, date.max)
    assert svc.grace_end(row) == date.max
    assert svc._shift(date(2028, 2, 29), 1) == date(2029, 2, 28)
