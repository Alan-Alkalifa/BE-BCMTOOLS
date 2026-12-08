"""SCCA in three menus: Manage (mine, renewal), Monitoring, Approval (inbox, history, BCM
board: nudge, reassign, approve on behalf), reminders/escalation/renewal notices, settings."""

import io
from datetime import datetime, timedelta

import openpyxl
import pytest
from pypdf import PdfReader

from app.extensions import db
from app.models import Application, AuditEvent, SccaAssessment, SccaNotice, SccaSignoff
from app.models.scca import SIGNOFF_ROLES
from app.services.scca import reminders
from app.services.scca.workdays import local_today, working_days_between
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import SAMPLE_APPLICATION, open_scope, signer_claims
from tests.scca.test_scca_approval import (  # noqa: F401
    ANSWERS,
    as_signer,
    create,
    mails,
    ready,
    url,
)

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
CSRF = {"X-CSRF-Token": "csrf-test"}
OWNER = {"email": "desy@example.co.id", "name": SAMPLE_APPLICATION["application_owner"]}


def step(assessment_id: int, role: str) -> SccaSignoff:
    return db.session.scalars(
        db.select(SccaSignoff).filter_by(assessment_id=assessment_id, role=role)
    ).one()


def final_scca(client, **fields) -> dict:
    draft = ready(client) if not fields else None
    if draft is None:
        created = create(client, **fields)
        from tests.scca.scca_seed import create_signers

        draft = client.put(url(created), json={"signoffs": create_signers()}).json
    sign_in(client, ALAN)
    client.post(url(draft, "submit"))
    for role in SIGNOFF_ROLES:
        as_signer(client, role)
        client.post(url(draft, "approve"))
    sign_in(client, ALAN)
    body = client.get(url(draft)).json
    assert body["status"] == "final"
    return body


def as_bcm(client):
    return sign_in(client, RINA, roles=["bcm_admin"])


# --- Manage ---------------------------------------------------------------------------------


def test_manage_lists_my_sccas_with_the_next_step(signed_in, mails):  # noqa: F811
    rina = make_user(RINA)
    mine = create(signed_in, answers=ANSWERS[:3], application_code="MINE")
    shared = create(signed_in, application_code="HRP", application_name="HR Portal")
    signed_in.put(url(shared), json={"contributor_id": rina.id})
    sign_in(signed_in, RINA)
    rows = signed_in.get("/api/scca/assessments?mine=1").json["items"]
    assert [(row["id"], row["my_role"]) for row in rows] == [(shared["id"], "contributor")]

    sign_in(signed_in, ALAN)
    rows = {row["id"]: row for row in signed_in.get("/api/scca/assessments?mine=1").json["items"]}
    assert rows[mine["id"]]["my_role"] == "assessor"
    assert rows[mine["id"]]["next_step"] == "Rate all 18 questions"
    assert rows[shared["id"]]["next_step"] == "Assign sign-off users"

    final = final_scca(signed_in)
    rows = signed_in.get("/api/scca/assessments?mine=1&needs_action=1").json["items"]
    assert final["id"] not in [row["id"] for row in rows]  # renewal not due yet
    assert {mine["id"], shared["id"]} <= {row["id"] for row in rows}


def test_the_assessor_is_the_owner_and_the_contributor_the_it_support(signed_in):
    alan = make_user(ALAN, department="DBCC", sub_directorate="Digital Banking")
    draft = create(signed_in)
    row = db.session.get(SccaAssessment, draft["id"])
    assert row.application_owner_user_id == alan.id
    assert draft["application_owner"] == "Digital Banking - Alan Alkalifa"
    assert draft["it_support"] == "IT Application - Ika IT Support"
    # Typed values are ignored: both follow the people.
    body = signed_in.put(url(draft), json={"application_owner": "Somebody Else"}).json
    assert body["application_owner"] == "Digital Banking - Alan Alkalifa"
    rina = make_user(RINA, department="Risk")
    body = signed_in.put(url(draft), json={"contributor_id": rina.id}).json
    assert body["it_support"] == "Risk - Rina"


def test_start_renewal_copies_the_final_scca(signed_in, mails):  # noqa: F811
    final = final_scca(signed_in)
    # An Annual review can start at any time, long before the renewal date.
    assert final["can_renew"] is True and final["renewal_opens_on"] is None

    renewal = signed_in.post(url(final, "renew"))
    assert renewal.status_code == 201, renewal.json
    new = renewal.json
    assert new["status"] == "draft" and new["ref_no"] != final["ref_no"]
    assert new["renewal_of"]["id"] == final["id"]
    assert new["assessment_reason"] == "annual_review"
    assert new["application_code"] == final["application_code"]
    assert len(new["answers"]) == 18 and new["missing_answers"] == []
    assert [s["user_id"] for s in new["signoffs"]] == [s["user_id"] for s in final["signoffs"]]
    assert all(s["status"] is None for s in new["signoffs"])
    assert new["override_type"] is None

    again = signed_in.post(url(final, "renew"))
    assert again.status_code == 409 and again.json["open_id"] == new["id"]
    assert signed_in.get(url(final)).json["renewal"]["id"] == new["id"]
    event = db.session.scalars(db.select(AuditEvent).filter_by(event="scca.renewal_started")).one()
    assert event.target_id == new["id"] and event.detail["renewal_of"] == final["ref_no"]

    sign_in(signed_in, RINA)
    assert signed_in.post(url(final, "renew")).status_code == 403


# --- Monitoring -----------------------------------------------------------------------------


def test_monitoring_counts_applications_and_agrees_with_its_views(signed_in, mails):  # noqa: F811
    make_user(ALAN, department="DBCC")
    final = final_scca(signed_in)
    open_scope(make_user(ALAN), db.session.get(Application, final["application_id"]))
    # A second SCCA of the same application: counted once.
    create(signed_in, application_id=final["application_id"], assessment_reason="annual_review")
    create(
        signed_in,
        application_code="HRP",
        application_name="HR Portal",
        application_owner="HR Head",
        answers=ANSWERS[:3],
    )
    in_approval = ready(signed_in, application_code="PAY", application_name="Pay")
    signed_in.post(url(in_approval, "submit"))
    row = db.session.get(SccaAssessment, final["id"])
    row.due_date = local_today() - timedelta(days=3)
    db.session.commit()

    # Without scca.monitor, Monitoring shows only the SCCAs you assess, contribute to or sign.
    mine = signed_in.get("/api/scca/monitoring/register").json
    assert mine["total"] == 3  # the assessor of all of them
    sign_in(signed_in, {"email": "stranger@example.co.id", "name": "Stranger"})
    assert signed_in.get("/api/scca/monitoring/register").json["total"] == 0
    assert signed_in.get("/api/scca/monitoring/overview").json["cards"]["drafts"] == 0
    assert signed_in.get("/api/scca/monitoring/departments").json["items"] == []

    sign_in(signed_in, RINA, roles=["bcm_management"])
    overview = signed_in.get("/api/scca/monitoring/overview").json
    register = signed_in.get("/api/scca/monitoring/register").json
    assert register["total"] == 3
    omni = next(r for r in register["items"] if r["application_code"] == "CCOMNI")
    assert omni["scca_count"] == 2 and omni["open"]["status"] == "draft"
    assert omni["latest_final"]["id"] == final["id"] and omni["department"] == "DBCC"

    cards = overview["cards"]
    finals = signed_in.get("/api/scca/monitoring/register?status=final").json["total"]
    drafts = signed_in.get("/api/scca/monitoring/register?status=draft").json["total"]
    renewals = signed_in.get("/api/scca/monitoring/renewals").json
    bottlenecks = signed_in.get("/api/scca/monitoring/bottlenecks").json
    assert cards["applications_assessed"] == finals == 1  # CCOMNI has a final SCCA
    assert drafts == cards["drafts"] == 2  # CCOMNI's renewal draft and HR Portal
    assert cards["overdue_renewals"] == renewals["counts"]["overdue"] == 1
    assert renewals["items"][0]["days_left"] == -3
    assert renewals["items"][0]["renewal_status"] == "draft"
    assert cards["in_approval"] == bottlenecks["total"] == 1
    assert bottlenecks["items"][0]["step"] == "system_user_lead"
    assert len(bottlenecks["step_averages"]) == 9
    assert sum(r["applications"] for r in overview["by_category"]) == 1

    # The overview panels: each card is the row count of its filter, and the Draft parts add
    # up to the Draft total.
    def count(status):
        return signed_in.get(f"/api/scca/monitoring/register?status={status}").json["total"]

    for status in ("waiting_submission", "need_revision", "in_revision", "in_approval"):
        assert cards[status] == count(status), status
    parts = cards["waiting_submission"] + cards["need_revision"] + cards["in_revision"]
    assert parts == cards["drafts"]
    assert cards["waiting_submission"] == 2
    assert cards["escalated"] == count("escalated") == 0
    assert cards["overdue"] == count("overdue") == 1
    assert cards["due_30"] == count("due_30") == 0
    assert cards["due_90"] == count("due_90") == 0
    assert cards["active"] == count("final") == 1
    # Categories in the active configuration's order, with their labels.
    assert [row["category"] for row in overview["by_category"]] == [
        item["code"] for item in signed_in.get("/api/scca/monitoring/org-values").json["categories"]
    ]
    assert all(row["label"] for row in overview["by_category"])

    assert "sub_directorate" in omni and "sub_directorate" in renewals["items"][0]
    by_name = signed_in.get("/api/scca/monitoring/register?sort=application_name&dir=desc").json
    names = [r["application_name"] for r in by_name["items"]]
    assert names == sorted(names, key=str.lower, reverse=True)
    by_step = signed_in.get("/api/scca/monitoring/register?sort=current_step&dir=asc").json
    assert len(by_step["items"]) == register["total"]  # empty values sort last, none dropped
    hr = signed_in.get("/api/scca/monitoring/register?q=portal").json["items"]
    assert [r["application_name"] for r in hr] == ["HR Portal"]
    assert (
        signed_in.get("/api/scca/monitoring/register?department=DBCC").json["total"] == 3
    )  # the assessor (owner) of all three
    assert signed_in.get("/api/scca/monitoring/departments").json["items"] == ["DBCC"]

    export = signed_in.get("/api/scca/monitoring/renewals.xlsx")
    assert export.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(export.data)).active
    assert sheet["A1"].value == "SCCA Renewals due"
    headers = [cell.value for cell in sheet[5]]
    assert headers[2:5] == ["Directorate", "Sub directorate", "Department"]
    assert (
        sheet["A5"].value == "Application name" and sheet["A6"].value == final["application_name"]
    )
    exported = db.session.scalars(
        db.select(AuditEvent).filter_by(event="scca.monitoring_exported")
    ).one()
    assert exported.detail["view"] == "renewals" and exported.detail["rows"] == 1


# --- Approval -------------------------------------------------------------------------------


def test_inbox_coming_up_and_history(signed_in, mails):  # noqa: F811
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    as_signer(signed_in, "system_user_lead")
    page = signed_in.get("/api/scca/approvals/inbox").json
    assert (page["page"], page["per_page"], page["total"], page["pages"]) == (1, 20, 1, 1)
    inbox = page["items"]
    assert [row["id"] for row in inbox] == [draft["id"]]
    assert signed_in.get("/api/scca/approvals/inbox?page=2").json["items"] == []
    assert inbox[0]["step"] == "system_user_lead" and inbox[0]["working_days_waiting"] == 0

    as_signer(signed_in, "bcm_reviewer")
    assert signed_in.get("/api/scca/approvals/inbox").json["items"] == []
    coming = signed_in.get("/api/scca/approvals/upcoming").json
    assert coming["per_page"] == 10 and coming["total"] == 1
    upcoming = coming["items"]
    assert upcoming[0]["my_step"] == "bcm_reviewer" and upcoming[0]["steps_before_mine"] == 2

    as_signer(signed_in, "system_user_lead")
    signed_in.post(url(draft, "approve"), json={"note": "Fine"})
    as_signer(signed_in, "it_support_pic")
    signed_in.post(url(draft, "comments"), json={"tab": "result", "body": "RTO?"})
    signed_in.post(url(draft, "reject"), json={"note": "RTO is wrong"})
    history = signed_in.get("/api/scca/approvals/history").json["items"]
    assert [row["kind"] for row in history] == ["rejected", "comment"]
    assert history[0]["note"] == "RTO is wrong" and history[0]["status_now"] == "draft"
    only = signed_in.get("/api/scca/approvals/history?decision=comment").json["items"]
    assert [row["kind"] for row in only] == ["comment"]


def test_bcm_nudges_reassigns_and_approves_on_behalf(signed_in, mails):  # noqa: F811
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    assert signed_in.get("/api/scca/approvals/board").status_code == 403

    as_bcm(signed_in)
    board = signed_in.get("/api/scca/approvals/board").json["items"]
    assert board[0]["id"] == draft["id"] and board[0]["can_act"] is True

    nudged = signed_in.post(url(draft, "nudge"))
    assert nudged.status_code == 200 and nudged.json["email_sent"] is True
    assert mails[-1]["subject"].startswith("Reminder from BCM")
    assert signed_in.post(url(draft, "nudge")).status_code == 409
    assert step(draft["id"], "system_user_lead").reminders_sent == 1

    stand_in = make_user({"email": "stand.in@example.co.id", "name": "Stand In"}, roles=("viewer",))
    no_reason = signed_in.post(url(draft, "reassign"), json={"user_id": stand_in.id})
    assert no_reason.status_code == 422
    alan = make_user(ALAN)
    own = signed_in.post(url(draft, "reassign"), json={"user_id": alan.id, "reason": "x"})
    assert own.status_code == 422
    moved = signed_in.post(
        url(draft, "reassign"), json={"user_id": stand_in.id, "reason": "Kurniawati on leave"}
    ).json
    assert moved["signoffs"][0]["user_id"] == stand_in.id
    assert moved["signoffs"][0]["name"] == "Stand In"
    assert step(draft["id"], "system_user_lead").reminders_sent == 0
    assert any(m["to"] == ["stand.in@example.co.id"] for m in mails)

    missing = signed_in.post(url(draft, "approve-on-behalf"), data={"reason": "By email"})
    assert missing.status_code == 422 and "file" in missing.json["details"]
    wrong = signed_in.post(
        url(draft, "approve-on-behalf"),
        data={"reason": "By email", "file": (io.BytesIO(b"MZ\x90"), "virus.pdf")},
        content_type="multipart/form-data",
    )
    assert wrong.status_code == 422
    done = signed_in.post(
        url(draft, "approve-on-behalf"),
        data={"reason": "Approved by email on 12 Oct", "file": (io.BytesIO(PDF), "email.pdf")},
        content_type="multipart/form-data",
    ).json
    first = done["signoffs"][0]
    assert first["status"] == "approved" and first["on_behalf_by"] == "Rina"
    assert first["attachment"]["filename"] == "email.pdf"
    assert done["pending_role"] == "it_support_pic"
    assert signed_in.get(first["attachment"]["url"]).data == PDF
    assert [e["action"] for e in done["events"]][-3:] == [
        "nudged",
        "reassigned",
        "approved_on_behalf",
    ]
    audit = db.session.scalars(
        db.select(AuditEvent).filter_by(event="scca.approved_on_behalf")
    ).one()
    assert audit.detail["attachment_name"] == "email.pdf"
    assert len(audit.detail["attachment_sha256"]) == 64

    # Nobody acts on the approval of an SCCA they assess.
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    blocked = signed_in.post(url(draft, "reassign"), json={"user_id": stand_in.id, "reason": "x"})
    assert blocked.status_code == 403 and "assess or contribute" in blocked.json["message"]
    assert signed_in.get("/api/scca/approvals/board").json["items"][0]["can_act"] is False


def test_on_behalf_approval_is_printed_on_the_report(signed_in, mails):  # noqa: F811
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    as_bcm(signed_in)
    signed_in.post(
        url(draft, "approve-on-behalf"),
        data={"reason": "By email", "file": (io.BytesIO(PDF), "email.pdf")},
        content_type="multipart/form-data",
    )
    for role in SIGNOFF_ROLES[1:]:
        as_signer(signed_in, role)
        signed_in.post(url(draft, "approve"))
    sign_in(signed_in, ALAN)
    pdf = PdfReader(io.BytesIO(signed_in.get(url(draft, "report.pdf")).data))
    text = " ".join(page.extract_text() for page in pdf.pages)
    assert "on behalf, by Rina" in text


# --- Reminders, escalation, renewal notices ---------------------------------------------------

MONDAY = datetime(2026, 10, 5, 2, 0)  # 09:00 WIB


def test_working_days_skip_weekends():
    assert working_days_between(MONDAY, MONDAY + timedelta(days=3)) == 3  # Thursday
    friday = datetime(2026, 10, 9, 2, 0)
    assert working_days_between(friday, friday + timedelta(days=1)) == 0  # Saturday
    assert working_days_between(friday, friday + timedelta(days=3)) == 1  # Monday
    assert working_days_between(MONDAY, MONDAY + timedelta(days=21)) == 15


def test_reminders_then_escalation_once(signed_in, mails):  # noqa: F811
    bcm = make_user(RINA, roles=("bcm_admin",))
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    first = step(draft["id"], "system_user_lead")
    first.pending_since = MONDAY
    db.session.commit()
    before = len(mails)

    assert reminders.run(MONDAY + timedelta(days=2, hours=1)).reminded == 0  # Wednesday
    thursday = MONDAY + timedelta(days=3, hours=1)
    assert reminders.run(thursday).reminded == 1
    assert reminders.run(thursday).reminded == 0  # nothing twice
    assert mails[-1]["subject"].startswith("Reminder:") and len(mails) == before + 1
    saturday = MONDAY + timedelta(days=5, hours=1)
    assert reminders.run(saturday).skipped == "Outside the sending window."
    assert reminders.run(MONDAY + timedelta(days=7, hours=1)).reminded == 1  # Monday: day 5

    wednesday = MONDAY + timedelta(days=9, hours=1)  # 7 working days
    result = reminders.run(wednesday)
    assert result.escalated == 1 and result.reminded == 1
    escalation = next(m for m in mails if m["subject"].startswith("Escalation"))
    assert bcm.email in escalation["to"]
    assert reminders.run(wednesday + timedelta(hours=2)).escalated == 0
    assert step(draft["id"], "system_user_lead").reminders_sent == 3

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    board = signed_in.get("/api/scca/approvals/board").json["items"]
    assert board[0]["escalated_at"] and board[0]["reminders_sent"] == 3


def test_renewal_notices_go_once_and_stop_with_a_renewal(signed_in, mails):  # noqa: F811
    final = final_scca(signed_in)
    row = db.session.get(SccaAssessment, final["id"])
    row.due_date = local_today() + timedelta(days=25)
    db.session.commit()
    noon = datetime.combine(local_today(), datetime.min.time()) + timedelta(hours=5)
    while noon.weekday() >= 5:
        noon += timedelta(days=1)

    assert reminders.run(noon).renewal_notices == 1
    assert mails[-1]["subject"].startswith("SCCA renewal due in")
    assert reminders.run(noon).renewal_notices == 0
    kinds = db.session.scalars(db.select(SccaNotice.kind)).all()
    assert kinds == ["renewal_30"]

    row.due_date = local_today() - timedelta(days=2)
    db.session.commit()
    assert reminders.run(noon).overdue_notices == 1
    assert reminders.run(noon).overdue_notices == 0
    # Five weeks on: past the 30-day repeat and still a weekday (+31 days can be a weekend).
    assert reminders.run(noon + timedelta(days=35)).overdue_notices == 1

    row.due_date = local_today() + timedelta(days=5)
    db.session.commit()
    signed_in.post(url(final, "renew"))
    assert reminders.run(noon).renewal_notices == 0  # a renewal exists


def test_reminders_can_be_turned_off_in_settings(signed_in):
    sign_in(signed_in, RINA, roles=["bcm_user"])
    assert signed_in.get("/api/admin/settings/scca").status_code == 403
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    current = signed_in.get("/api/admin/settings/scca").json
    assert current["reminder_after_days"] == 3 and current["renewal_notice_days"] == [90, 30, 7]
    body = {k: current[k] for k in current if k not in {"updated_at", "updated_by"}}
    bad = signed_in.put("/api/admin/settings/scca", json={**body, "escalate_after_days": 2})
    assert bad.status_code == 422
    saved = signed_in.put(
        "/api/admin/settings/scca",
        json={
            **body,
            "reminders_enabled": False,
            "extra_escalation_emails": ["bcm@cimbniaga.co.id"],
            "renewal_notice_days": [7, 60, 7],
        },
    ).json
    assert saved["renewal_notice_days"] == [60, 7]
    assert reminders.run(MONDAY).skipped == "Reminders are off in SCCA settings."
    changed = db.session.scalars(
        db.select(AuditEvent).filter_by(event="scca.settings_updated")
    ).one()
    assert set(changed.detail["changed"]) == {
        "reminders_enabled",
        "extra_escalation_emails",
        "renewal_notice_days",
    }


@pytest.mark.parametrize(
    ("data", "name", "ok"),
    [
        (PDF, "a.pdf", True),
        (b"\x89PNG\r\n\x1a\n....", "a.png", True),
        (b"\xff\xd8\xff\xe0..", "a.jpg", True),
        (b"From: a@b.c\nSubject: OK\n\nApproved", "a.eml", True),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1....", "a.msg", True),
        (b"<html>", "a.pdf", False),
        (b"hello", "a.eml", False),
    ],
)
def test_evidence_files_are_checked_by_content(data, name, ok):
    from app.services.scca.approval import sniff

    assert (sniff(data, name) is not None) is ok


def test_signer_claims_helper_is_stable():
    assert signer_claims("bcm_reviewer")["name"] == "Bima Reviewer"
    assert CSRF


def test_step_averages_count_working_time_to_the_second(signed_in, mails):  # noqa: F811
    from app.models import SccaApprovalEvent
    from app.services.scca.workdays import working_time

    # Tuesday 09:00 to 14:00 WIB (02:00 to 07:00 UTC) is 5 hours; a weekend doesn't count.
    assert working_time(datetime(2026, 10, 20, 2), datetime(2026, 10, 20, 7)) == 5 / 24
    friday_evening, monday_morning = datetime(2026, 10, 23, 11), datetime(2026, 10, 26, 2)
    assert working_time(friday_evening, monday_morning) == (6 + 9) / 24

    final = final_scca(signed_in)  # every step approved within seconds
    events = db.session.scalars(
        db.select(SccaApprovalEvent)
        .filter_by(assessment_id=final["id"])
        .order_by(SccaApprovalEvent.id)
    ).all()
    # Spread the approvals: each step takes one more working hour than the one before.
    moment = datetime(2026, 10, 19, 2)  # Monday 09:00 WIB
    for index, event in enumerate(events):
        moment += timedelta(hours=index)
        event.created_at = moment
    db.session.commit()

    as_bcm(signed_in)
    body = signed_in.get("/api/scca/monitoring/bottlenecks?from=2026-10-01&to=2026-10-31").json
    averages = {row["step"]: row for row in body["step_averages"]}
    assert all(row["approvals"] == 1 for row in averages.values())
    first, last = SIGNOFF_ROLES[0], SIGNOFF_ROLES[-1]
    assert averages[first]["average_working_days"] == round(1 / 24, 2)
    assert averages[last]["average_working_days"] == round(len(SIGNOFF_ROLES) / 24, 2)
    assert averages[last]["average_working_days"] > averages[first]["average_working_days"] > 0


def test_history_and_board_filters(signed_in, mails):  # noqa: F811
    final = final_scca(signed_in)
    other = ready(signed_in, application_code="PAY2", application_name="Payments")
    signed_in.post(url(other, "submit"))

    role = SIGNOFF_ROLES[0]
    as_signer(signed_in, role)
    every = signed_in.get("/api/scca/approvals/history").json["items"]
    assert [row["ref_no"] for row in every] == [final["ref_no"]]
    category = final["result"]["final_category"]
    assert every[0]["category"] == category and every[0]["reason"] == final["assessment_reason"]
    for query, count in (
        (f"step={role}", 1),
        (f"step={SIGNOFF_ROLES[1]}", 0),
        (f"category={category}", 1),
        ("category=Other" if category != "Other" else "category=Critical", 0),
        (f"reason={final['assessment_reason']}", 1),
        ("reason=system_change", 0),
        (f"q={final['application_code'].lower()}", 1),
        ("q=nothing-like-it", 0),
    ):
        assert signed_in.get(f"/api/scca/approvals/history?{query}").json["total"] == count, query

    as_bcm(signed_in)
    board = signed_in.get("/api/scca/approvals/board").json
    assert board["total"] == 1 and board["items"][0]["reason"] == "new_application"
    assert signed_in.get("/api/scca/approvals/board?level=ok").json["total"] == 1
    assert signed_in.get("/api/scca/approvals/board?level=escalated").json["total"] == 0
    assert signed_in.get("/api/scca/approvals/board?reason=annual_review").json["total"] == 0
    assert signed_in.get("/api/scca/approvals/board?q=pay2").json["total"] == 1
