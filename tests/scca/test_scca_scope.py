"""Directorate scope and reason rules (services/scca/scope.py), Access scope rules, Generate
annual review, the BCM board's bulk reminder, and Import from HR file."""

import io
from datetime import date, timedelta

import openpyxl

from app.extensions import db
from app.models import AuditEvent, SccaAccessRule, SccaAssessment, User
from app.services.scca import scope
from app.services.scca.workdays import local_today
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import SAMPLE_APPLICATION, add_application, give_final, open_scope
from tests.scca.test_scca_approval import mails, url  # noqa: F401
from tests.scca.test_scca_workflow import final_scca

OTAAI = "Operations, Technology, Analytics & AI"
CEBB = "Consumer & Emerging Business Banking"
DINA = {"email": "dina@example.co.id", "name": "Dina D-2 OTAAI"}
DIMAS = {"email": "dimas@example.co.id", "name": "Dimas D-1 OTAAI"}
CITRA = {"email": "citra@example.co.id", "name": "Citra D-2 CEBB"}
STAFF = {"email": "staff@example.co.id", "name": "Staff D-4 OTAAI"}
RULES = "/api/admin/settings/scca/access-rules"


def header(**fields) -> dict:
    return {**SAMPLE_APPLICATION, **fields}


def people():
    """D-2 and D-1 of OTAAI, D-2 of CEBB, a D-4 of OTAAI; the default rule."""
    dina = make_user(DINA, directorate=OTAAI, org_level="D-2")
    dimas = make_user(DIMAS, directorate=OTAAI, org_level="D-1")
    citra = make_user(CITRA, directorate=CEBB, org_level="D-2")
    staff = make_user(STAFF, directorate=OTAAI, org_level="D-4")
    open_scope(dina, directorate=OTAAI)
    return dina, dimas, citra, staff


def apps():
    """Two OTAAI applications (one overdue, one active) and one CEBB application, each final."""
    overdue = add_application("OVR", "Overdue app", directorate=OTAAI)
    active = add_application("ACT", "Active app", directorate=OTAAI)
    other = add_application("CEB", "CEBB app", directorate=CEBB)
    give_final(overdue, due_date=local_today() - timedelta(days=5))
    give_final(active)
    give_final(other, due_date=local_today() + timedelta(days=20))
    return overdue, active, other


def picker(client, reason: str) -> dict:
    return client.get(f"/api/scca/applications?reason={reason}").json


# --- reason rules and the picker -------------------------------------------------------------


def test_renewal_status_buckets():
    today = date(2026, 11, 2)
    assert scope.renewal_status(None, today) is None
    assert scope.renewal_status(today - timedelta(days=1), today) == "overdue"
    assert scope.renewal_status(today + timedelta(days=30), today) == "due_30"
    assert scope.renewal_status(today + timedelta(days=31), today) == "due_90"
    assert scope.renewal_status(today + timedelta(days=91), today) == "active"


def test_picker_shows_the_directorate_and_marks_what_the_reason_refuses(signed_in):
    people()
    overdue, active, other = apps()
    add_application("NEW", "No final yet", directorate=OTAAI)
    sign_in(signed_in, DINA)

    annual = {row["application_code"]: row for row in picker(signed_in, "annual_review")["items"]}
    assert set(annual) == {"OVR", "ACT", "NEW"}  # CEBB is another directorate
    assert annual["NEW"]["available"] is False and "no final" in annual["NEW"]["problem"]
    assert annual["OVR"]["available"] and annual["OVR"]["renewal_status"] == "overdue"
    assert annual["ACT"]["last_final"]["ref_no"].startswith("SCCA-FIX-")

    change = {row["application_code"]: row for row in picker(signed_in, "system_change")["items"]}
    assert change["ACT"]["available"] is True
    assert change["OVR"]["available"] is False
    assert "start an Annual review" in change["OVR"]["problem"]

    # The server refuses the same: a System change while the renewal is overdue.
    refused = signed_in.post(
        "/api/scca/assessments",
        json=header(assessment_reason="system_change", application_id=overdue.id),
    )
    assert refused.status_code == 422 and "overdue" in refused.json["details"]["application_id"]
    # An Annual review at any time, linked to the latest final.
    review = signed_in.post(
        "/api/scca/assessments",
        json=header(assessment_reason="annual_review", application_id=active.id),
    )
    assert review.status_code == 201, review.json
    assert review.json["renewal_of"]["ref_no"].startswith("SCCA-FIX-")
    # A second one while the first is open is refused.
    again = signed_in.post(
        "/api/scca/assessments",
        json=header(assessment_reason="annual_review", application_id=active.id),
    )
    assert "already open" in again.json["details"]["application_id"]
    # Another directorate's application is outside the scope.
    outside = signed_in.post(
        "/api/scca/assessments",
        json=header(assessment_reason="annual_review", application_id=other.id),
    )
    assert "outside your access scope" in outside.json["details"]["application_id"]


def test_lower_levels_get_no_applications_and_bcm_gets_all(signed_in):
    people()
    apps()
    sign_in(signed_in, STAFF)
    body = picker(signed_in, "annual_review")
    assert body["items"] == [] and "Access scope" in body["scope_message"]
    # New application doesn't look one up: no scope.
    assert picker(signed_in, "new_application")["scope_message"] is None

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    codes = {row["application_code"] for row in picker(signed_in, "annual_review")["items"]}
    assert {"OVR", "ACT", "CEB"} <= codes


def test_a_rule_for_d3_with_conditions(signed_in):
    people()
    apps()
    person = {"email": "d3@example.co.id", "name": "D-3 OTAAI"}
    d3 = make_user(person, directorate=OTAAI, org_level="D-3")
    sign_in(signed_in, person)
    assert picker(signed_in, "annual_review")["items"] == []
    db.session.add(
        SccaAccessRule(
            name="D-3 overdue reviews",
            levels=["D-3"],
            directorates=[],
            reasons=["annual_review"],
            categories=["Normal", "Important"],
            renewal_statuses=["overdue", "due_30"],
            contributor_levels=["D-2"],
            user_ids=[],
            can_generate=False,
            is_active=True,
            sort_order=1,
        )
    )
    db.session.commit()
    codes = {row["application_code"] for row in picker(signed_in, "annual_review")["items"]}
    assert codes == {"OVR"}  # ACT is Active, not overdue or due in 30 days
    assert picker(signed_in, "system_change")["items"] == []
    check = scope.check_user(d3)
    assert check["can_generate"] is False and check["applications"] == {"annual_review": 1}


# --- Generate annual review ----------------------------------------------------------------


def _final_ids(*applications) -> list[int]:
    return [scope.app_states([a.id])[a.id].final_id for a in applications]


def test_generate_makes_the_generator_assessor_with_a_d2_contributor(signed_in, mails):  # noqa: F811
    dina, dimas, citra, staff = people()
    overdue, active, other = apps()
    sign_in(signed_in, DINA)
    rows = signed_in.get("/api/scca/monitoring/renewals").json
    by_code = {row["application_code"]: row for row in rows["items"]}
    assert set(by_code) == {"OVR"}  # CEB is due but another directorate; ACT not due
    assert by_code["OVR"]["can_generate"] is True and rows["contributor_levels"] == ["D-2"]

    names = signed_in.get("/api/scca/monitoring/renewals/contributors").json
    assert {row["display_name"] for row in names["items"]} == {CITRA["name"]}  # not myself
    wrong = signed_in.post(
        "/api/scca/monitoring/renewals/generate",
        json={"assessment_ids": _final_ids(overdue), "contributor_id": staff.id},
    )
    assert wrong.status_code == 422 and "D-2" in wrong.json["details"]["contributor_id"]

    response = signed_in.post(
        "/api/scca/monitoring/renewals/generate",
        json={"assessment_ids": _final_ids(overdue, active, other), "contributor_id": citra.id},
    )
    result = response.json
    assert [row["renews"] for row in result["created"]] == [
        _ref(overdue),
        _ref(active),
    ]
    assert [row["id"] for row in result["refused"]] == _final_ids(other)
    draft = db.session.get(SccaAssessment, result["created"][0]["id"])
    assert draft.created_by_id == dina.id and draft.contributor_id == citra.id
    assert draft.assessment_reason == "annual_review" and draft.status == "draft"
    assert any(citra.email in mail["to"] for mail in mails)
    events = db.session.scalars(db.select(AuditEvent).filter_by(event="scca.renewal_generated"))
    assert len(list(events)) == 2

    again = signed_in.post(
        "/api/scca/monitoring/renewals/generate",
        json={"assessment_ids": _final_ids(overdue), "contributor_id": citra.id},
    ).json
    assert again["created"] == [] and again["skipped"][0]["open_id"] == draft.id

    # The D-1 of the directorate sees the generated drafts in Manage, read-only.
    sign_in(signed_in, DIMAS)
    mine = {row["id"]: row for row in signed_in.get("/api/scca/assessments?mine=1").json["items"]}
    assert mine[draft.id]["my_role"] == "directorate"
    opened = signed_in.get(url({"id": draft.id})).json
    assert opened["permissions"]["can_view"] and not opened["permissions"]["can_edit"]
    assert signed_in.put(url({"id": draft.id}), json={"vendor_name": "X"}).status_code == 403
    # A lower level of the same directorate does not.
    sign_in(signed_in, STAFF)
    assert signed_in.get(url({"id": draft.id})).status_code == 403


def test_generate_does_not_need_a_contributor(signed_in, mails):  # noqa: F811
    dina, dimas, citra, staff = people()
    overdue, active, other = apps()
    sign_in(signed_in, DINA)
    generate = "/api/scca/monitoring/renewals/generate"

    # An id nobody has is still refused, so a wrong pick is not silently dropped.
    unknown = signed_in.post(
        generate, json={"assessment_ids": _final_ids(overdue), "contributor_id": 999999}
    )
    assert unknown.status_code == 422 and "contributor_id" in unknown.json["details"]

    # Left out (or null): the generator is the assessor and the draft has no contributor yet.
    mails.clear()
    response = signed_in.post(generate, json={"assessment_ids": _final_ids(overdue)})
    assert response.status_code == 200, response.json
    created = response.json["created"]
    assert [row["renews"] for row in created] == [_ref(overdue)]
    draft = db.session.get(SccaAssessment, created[0]["id"])
    assert draft.created_by_id == dina.id and draft.contributor_id is None
    assert draft.it_support is None and draft.status == "draft"
    assert all(citra.email not in mail["to"] for mail in mails)

    # The contributor is picked later in the draft, like on any SCCA.
    picked = signed_in.put(url({"id": draft.id}), json={"contributor_id": citra.id})
    assert picked.status_code == 200, picked.json
    assert db.session.get(SccaAssessment, draft.id).contributor_id == citra.id

    # null is the same as leaving it out.
    again = signed_in.post(
        generate, json={"assessment_ids": _final_ids(active), "contributor_id": None}
    )
    assert again.status_code == 200 and len(again.json["created"]) == 1
    assert db.session.get(SccaAssessment, again.json["created"][0]["id"]).contributor_id is None


def _ref(application) -> str:
    return scope.app_states([application.id])[application.id].final_ref_no


# --- Manage ------------------------------------------------------------------------------------


def test_start_renewal_has_no_window_and_detail_shows_the_previous_final(signed_in, mails):  # noqa: F811
    final = final_scca(signed_in)
    assert final["can_renew"] is True
    renewal = signed_in.post(url(final, "renew")).json
    assert renewal["previous_final"]["id"] == final["id"]
    assert renewal["previous_final"]["finalised_at"]
    assert signed_in.get(url(final)).json["previous_final"] is None  # not itself
    rows = signed_in.get("/api/scca/assessments?mine=1").json
    assert rows["per_page"] == 20
    row = next(item for item in rows["items"] if item["id"] == renewal["id"])
    assert row["assessor"] == ALAN["name"] and row["renewal_of"]["id"] == final["id"]


# --- BCM board: Send reminder (n) ----------------------------------------------------------


def test_bulk_reminder_sends_and_skips_those_reminded_today(signed_in, mails):  # noqa: F811
    from tests.scca.test_scca_approval import ready

    first = ready(signed_in)
    second = ready(signed_in, application_code="PAY", application_name="Pay")
    draft = ready(signed_in, application_code="DRF", application_name="Draft")
    for row in (first, second):
        signed_in.post(url(row, "submit"))
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    ids = [first["id"], second["id"], draft["id"]]
    body = signed_in.post("/api/scca/approvals/nudge", json={"assessment_ids": ids}).json
    assert [row["id"] for row in body["sent"]] == [first["id"], second["id"]]
    assert [row["id"] for row in body["skipped"]] == [draft["id"]]
    again = signed_in.post("/api/scca/approvals/nudge", json={"assessment_ids": ids[:1]}).json
    assert again["sent"] == [] and "already reminded" in again["skipped"][0]["reason"]
    sign_in(signed_in, ALAN)
    assert (
        signed_in.post("/api/scca/approvals/nudge", json={"assessment_ids": ids}).status_code == 403
    )


# --- SCCA configuration > Access scope ------------------------------------------------------


def test_access_rules_keep_one_active_and_named_users_need_an_end_date(signed_in):
    dina, *_ = people()
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    body = signed_in.get(RULES).json
    (default,) = body["items"]
    assert {"D-1", "D-2", "D-3"} <= set(body["options"]["levels"])
    assert [row["code"] for row in body["options"]["renewal_statuses"]] == [
        "overdue",
        "due_30",
        "due_90",
        "active",
    ]
    rule = {k: default[k] for k in ("name", "levels", "reasons", "can_generate")}
    off = signed_in.put(f"{RULES}/{default['id']}", json={**rule, "is_active": False})
    assert off.status_code == 422 and "is_active" in off.json["details"]
    assert signed_in.delete(f"{RULES}/{default['id']}").status_code == 422

    named = {"name": "Dina only", "reasons": ["annual_review"], "user_ids": [dina.id]}
    assert "valid_until" in signed_in.post(RULES, json=named).json["details"]
    until = (local_today() + timedelta(days=30)).isoformat()
    created = signed_in.post(RULES, json={**named, "valid_until": until})
    assert created.status_code == 201, created.json
    assert created.json["users"] == [{"id": dina.id, "name": DINA["name"]}]
    bad = signed_in.post(
        RULES, json={"name": "x", "levels": ["D-3"], "reasons": ["new_application"]}
    )
    assert "reasons" in bad.json["details"]
    assert signed_in.delete(f"{RULES}/{default['id']}").status_code == 204
    events = db.session.scalars(db.select(AuditEvent).filter_by(event="scca.access_rule_changed"))
    assert [e.detail["action"] for e in events] == ["created", "deleted"]

    check = signed_in.get(f"{RULES}/check?user_id={dina.id}").json
    assert [row["name"] for row in check["rules"]] == ["Dina only"]
    sign_in(signed_in, ALAN)
    assert signed_in.post(RULES, json=named).status_code == 403


# --- Import from HR file -----------------------------------------------------------------------

HR_HEADER = [
    "No",
    "NIP",
    "Emp Name",
    "Directorate",
    "Sub Directorate",
    "Group",
    "Division",
    "Department",
    "Job Name",
    "Organization Level",
    "Location",
    "Town or City",
    "Province",
    "Email Address",
    "DS NIP",
    "DS Name",
    "Email DS",
    "Remark",
]


def _hr_file(rows) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(HR_HEADER)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _row(no, nip, name, email, level, ds_nip=None, ds_name=None, ds_email=None):
    return [
        no,
        nip,
        name,
        OTAAI,
        "Technology",
        "IT",
        "IT Infrastructure",
        "Data Center",
        "Head of Data Center",
        level,
        "Graha Niaga",
        "Jakarta",
        "DKI Jakarta",
        email,
        ds_nip,
        ds_name,
        ds_email,
        None,
    ]


def test_hr_import_previews_then_applies_and_links_supervisors(signed_in):
    alan = make_user(ALAN)
    roles_before = {role.code for role in alan.roles}
    data = _hr_file(
        [
            _row(1, 1001, "Alan Alkalifa", ALAN["email"], "D-4", "2002", "Head", "head@x.co.id"),
            _row(2, 1002, "No Mail", None, "D-5"),
            _row(3, 2002, "Head Person", "head@x.co.id", "D-2"),
        ]
    )
    sign_in(signed_in, RINA, roles=["administrator"])

    def send(dry_run):
        return signed_in.post(
            "/api/admin/users/import" + ("?dry_run=1" if dry_run else ""),
            data={"file": (io.BytesIO(data), "hr.xlsx")},
            content_type="multipart/form-data",
        )

    preview = send(True).json
    assert preview["counts"] == {"create": 1, "update": 1, "unchanged": 0, "skip": 1, "error": 0}
    assert db.session.scalars(db.select(User).filter_by(email="head@x.co.id")).first() is None
    assert [row["remark"] for row in preview["rows"]][1] == "No email"

    applied = send(False).json
    assert applied["dry_run"] is False and applied["counts"]["create"] == 1
    alan = db.session.get(User, alan.id)
    head = db.session.scalars(db.select(User).filter_by(email="head@x.co.id")).one()
    assert (alan.employee_id, alan.org_level, alan.directorate) == ("1001", "D-4", OTAAI)
    assert alan.supervisor_id == head.id and alan.job_title == "Head of Data Center"
    assert {role.code for role in alan.roles} == roles_before  # roles never change
    assert head.roles == [] and head.password_hash is None
    event = db.session.scalars(db.select(AuditEvent).filter_by(event="admin.users_imported")).one()
    assert event.detail["create"] == 1

    listed = signed_in.get(
        "/api/admin/users", query_string={"directorate": OTAAI, "org_level": "D-2"}
    ).json["items"]
    assert [row["email"] for row in listed] == ["head@x.co.id"]
    assert send(False).json["counts"]["unchanged"] == 2
