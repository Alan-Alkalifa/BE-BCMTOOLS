"""RA configuration: versions per kind with a four-eyes publish, the texts and sign-off titles
the assessment pages show, the division list, building address fields and the reminders."""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaFormulaVersion, RaNotice
from app.services.ra import notifications as ra_notifications
from app.services.ra import reminders
from app.services.scca.workdays import local_today
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create, create_location
from tests.ra.test_ra_signoff import (
    BUDI,
    DEWI,
    act,
    as_user,
    assign,
    complete_assessment,
    ho_signers,
)

BASE = "/api/admin/ra-config"
VERSIONS = f"{BASE}/versions"
BCM_ADMIN = ("bcm_admin",)


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


@pytest.fixture
def admin(ra):
    return as_user(ra, ALAN, BCM_ADMIN)


def draft(client, kind="head_office", **body):
    response = client.post(VERSIONS, json={"kind": kind, **body})
    assert response.status_code == 201, response.json
    return response.json


def hazards_body(version, **changes):
    """The version's hazard groups and hazards as a PUT body, with `changes` applied."""
    return {
        "categories": [
            {
                "code": category["code"],
                "name": category["name"],
                "label": category["label"],
                "hazards": [
                    {
                        "code": h["code"],
                        "short_name": changes.get(h["code"], h["short_name"]),
                        "name": h["name"],
                    }
                    for h in category["hazards"]
                ],
            }
            for category in version["categories"]
        ]
    }


def publish(client, version):
    """Alan requests, Rina (another BCM admin) approves."""
    url, query = f"{VERSIONS}/{version['code']}", f"?kind={version['kind']}"
    requested = as_user(client, ALAN, BCM_ADMIN).post(f"{url}/request-publish{query}")
    assert requested.status_code == 200, requested.json
    response = as_user(client, RINA, BCM_ADMIN).post(f"{url}/publish{query}")
    assert response.status_code == 200, response.json
    as_user(client, ALAN, BCM_ADMIN)
    return response.json  # fmt: skip


def test_formula_carries_the_texts_and_role_titles(ra):
    data = ra.get("/api/ra/formula").json
    assert data["status"] == "active"
    assert data["renewal_months"] == 12
    assert data["signoff_steps"][1] == {
        "code": "prepared_by",
        "role": "prepared_by",
        "label": "Prepared by Location Incident Coordinator (LIC)",
        "title": "LIC",
        "mandatory": True,
        "signer_mode": "lic",
        "signer_roles": [],
        "report_box": 1,
        "condition": "always",
        # The step's own *Comments on every tab* (off unless set in RA configuration).
        "comments_all_tabs": False,
    }
    assert [row["signer_mode"] for row in data["signoff_steps"]] == [
        "default",
        "lic",
        "chosen",
        "licom",
        "chosen",
    ]
    # The building approver signs first, and only an RA of a new building waiting for approval.
    assert data["signoff_steps"][0] == {
        "code": "building_approval",
        "role": "building_approval",
        "label": "Building approved by BCM Administrator",
        "title": "Building Approver",
        "mandatory": True,
        "signer_mode": "default",
        "signer_roles": [],
        "report_box": None,
        "condition": "building_pending",
        "comments_all_tabs": False,
    }
    assert data["hazard_intro"].startswith("Identify all threats relevant to the location.")
    assert data["signoff_statement_en"].startswith("I declare that the Risk Assessment")
    assert "risk_summary_note" not in data and "signoff_statement" not in data
    assert data["risk_summary_note_en"].startswith("All threats with a Residual")
    assert data["building_pending_note_en"].startswith("This building is waiting for approval")
    branch = ra.get("/api/ra/formula?kind=branch").json
    assert [row["title"] for row in branch["signoff_steps"]] == [
        "Building Approver",
        "BOSM",
        "Branch Manager",
        "NRSOH",
    ]
    assert ra.get("/api/ra/formula?version=nope").status_code == 404


def test_building_types(ra):
    items = ra.get("/api/ra/building-types").json["items"]
    assert [(row["kind"], row["description"]) for row in items] == [
        ("head_office", "The building or work location that is assessed each RA cycle."),
        ("branch", "The branch that is assessed each RA cycle."),
    ]


def test_configuration_needs_its_permissions(ra):
    assert ra.get(VERSIONS).status_code == 403
    assert as_user(ra, ALAN, ("bcm_management",)).get(VERSIONS).status_code == 200
    assert ra.post(VERSIONS, json={"kind": "branch"}).status_code == 403


def test_draft_edit_and_four_eyes_publish(admin):
    listing = admin.get(VERSIONS).json
    assert {row["code"]: row["status"] for row in listing["items"]} == {
        "2025-r4": "active",
        "branch-2025-r4": "active",
    }
    assert listing["can_start_draft"] == {"head_office": True, "branch": True}

    version = draft(admin, notes="Clearer names")
    code = version["code"]
    assert code == "2025-r5"
    assert version["status"] == "draft" and version["based_on"] == "2025-r4"
    assert version["renewal_months"] == 12
    assert admin.post(VERSIONS, json={"kind": "head_office"}).status_code == 409
    assert admin.get(VERSIONS).json["can_start_draft"] == {"head_office": False, "branch": True}
    period = admin.patch(f"{VERSIONS}/{code}", json={"renewal_months": 18})
    assert period.json["renewal_months"] == 18
    assert admin.get(f"/api/ra/formula?version={code}").json["renewal_months"] == 18
    assert admin.patch(f"{VERSIONS}/{code}", json={"renewal_months": 0}).status_code == 422

    # Rename one hazard, drop the last one and add a new one to the first group.
    body = hazards_body(version, H01="Banjir")
    removed = body["categories"][-1]["hazards"].pop()
    body["categories"][0]["hazards"].append({"short_name": "Kekeringan", "name": "Kekeringan"})
    edited = admin.put(f"{VERSIONS}/{code}/hazards", json=body)
    assert edited.status_code == 200, edited.json
    first = edited.json["categories"][0]["hazards"]
    assert first[0]["short_name"] == "Banjir"
    added = first[-1]
    assert added["code"] not in {h["code"] for c in version["categories"] for h in c["hazards"]}
    codes = {h["code"] for c in edited.json["categories"] for h in c["hazards"]}
    assert removed["code"] not in codes
    numbers = [h["no"] for c in edited.json["categories"] for h in c["hazards"]]
    assert numbers == list(range(1, len(numbers) + 1))

    unknown = hazards_body(version)
    unknown["categories"][0]["hazards"][0]["code"] = "H99"
    assert admin.put(f"{VERSIONS}/{code}/hazards", json=unknown).status_code == 422

    steps = [
        {**row, "label": "Prepared by Building coordinator (LIC)"}
        if row["code"] == "prepared_by"
        else row
        for row in version["signoff_steps"]
    ]
    steps = [{key: value for key, value in row.items() if key != "role"} for row in steps]
    assert admin.put(f"{VERSIONS}/{code}/steps", json={"steps": steps}).status_code == 200

    texts = admin.put(
        f"{VERSIONS}/{code}/texts",
        json={"hazard_intro": "Rate every hazard.", "signoff_statement_en": "  "},
    )
    assert texts.json["hazard_intro"] == "Rate every hazard."
    assert texts.json["stored_texts"]["signoff_statement_en"] is None
    assert texts.json["signoff_statement_en"].startswith("I declare")
    # The card on an RA the building approver signs first has its own text.
    note = admin.put(f"{VERSIONS}/{code}/texts", json={"building_pending_note_en": "Ask Rina."})
    assert note.json["building_pending_note_en"] == "Ask Rina."
    cleared = admin.put(f"{VERSIONS}/{code}/texts", json={"building_pending_note_en": ""})
    assert cleared.json["building_pending_note_en"].startswith("This building is waiting")

    guides = {"historical": [{"rating": r, "guidance": f"Level {r}"} for r in range(1, 6)]}
    assert admin.put(f"{VERSIONS}/{code}/guides", json={"guides": guides}).status_code == 200
    short = {"historical": [{"rating": 1, "guidance": "Only one"}]}
    assert admin.put(f"{VERSIONS}/{code}/guides", json={"guides": short}).status_code == 422

    changes = admin.get(f"{VERSIONS}/{code}/diff").json
    assert changes["against"] == "2025-r4"
    parts = {(row["part"], row["item"], row["field"]) for row in changes["changes"]}
    assert ("Hazards", "H01", "Type of hazard") in parts
    assert ("Version", "", "Renewal months") in parts
    assert ("Sign-off steps", "prepared_by", "Title") in parts
    assert ("Statements and notes", "hazard_intro", "Text") in parts

    # Four eyes: the requester can't approve; another BCM admin can.
    assert admin.post(f"{VERSIONS}/{code}/publish").status_code == 409
    assert admin.post(f"{VERSIONS}/{code}/request-publish").status_code == 200
    assert admin.post(f"{VERSIONS}/{code}/publish").status_code == 403
    # Any edit withdraws the request.
    admin.patch(f"{VERSIONS}/{code}", json={"name": "HO RA 2025 r5"})
    assert admin.get(f"{VERSIONS}/{code}").json["requested_by"] is None
    published = publish(admin, admin.get(f"{VERSIONS}/{code}").json)
    assert published["status"] == "active"
    statuses = {row["code"]: row["status"] for row in admin.get(VERSIONS).json["items"]}
    assert statuses == {"2025-r5": "active", "2025-r4": "retired", "branch-2025-r4": "active"}
    assert admin.put(f"{VERSIONS}/{code}/texts", json={"hazard_intro": "x"}).status_code == 409


def test_assessments_keep_their_version(admin):
    before = create(admin)
    version = draft(admin)
    edited = admin.put(
        f"{VERSIONS}/{version['code']}/hazards", json=hazards_body(version, H01="Banjir")
    )
    assert edited.status_code == 200
    publish(admin, edited.json)

    after = create(admin, location_id=create_location(admin, name="Menara")["id"])
    assert before["formula_version"] == "2025-r4"
    assert after["formula_version"] == "2025-r5"
    old = admin.get("/api/ra/formula?version=2025-r4").json
    assert old["categories"][0]["hazards"][0]["short_name"] != "Banjir"
    assert (
        admin.get("/api/ra/formula").json["categories"][0]["hazards"][0]["short_name"] == "Banjir"
    )
    assert admin.delete(f"{VERSIONS}/2025-r4").status_code == 409


def test_draft_is_hidden_from_assessment_users(admin):
    code = draft(admin, kind="branch")["code"]
    assert admin.get(f"/api/ra/formula?version={code}").status_code == 200
    reader = as_user(admin, RINA)
    assert reader.get(f"/api/ra/formula?version={code}").status_code == 404
    assert as_user(admin, ALAN, BCM_ADMIN).delete(f"{VERSIONS}/{code}").status_code == 204
    assert db.session.scalar(db.select(RaFormulaVersion).filter_by(code=code)) is None


def test_monitoring_shows_the_step_titles(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    assert act(ra, assessment, "submit").status_code == 200
    rows = ra.get("/api/ra/monitoring/bottlenecks").json["items"]
    assert rows[0]["step"] == "prepared_by"
    assert rows[0]["step_title"] == "Prepared by Location Incident Coordinator (LIC)"
    register = ra.get("/api/ra/monitoring/register").json["items"]
    assert register[0]["open"]["current_step_title"] == (
        "Prepared by Location Incident Coordinator (LIC)"
    )
    # The tables name the step by its short name, like SCCA's.
    assert rows[0]["step_short"] == "LIC"
    assert register[0]["open"]["current_step_short"] == "LIC"
    averages = ra.get("/api/ra/monitoring/bottlenecks/step-averages").json["items"]
    assert averages[1]["step_title"] == "Acknowledged by Unit Critical Business Function"
    assert [row["step_short"] for row in averages] == [
        "LIC",
        "Unit Critical Business Function",
        "LICOM",
        "BCM Head",
    ]


def test_divisions(ra):
    location = create_location(ra, province="DKI Jakarta", city="Jakarta Selatan",
                               district="Setiabudi", zip_code="12920")  # fmt: skip
    assert (location["province"], location["city"], location["district"], location["zip_code"]) == (
        "DKI Jakarta",
        "Jakarta Selatan",
        "Setiabudi",
        "12920",
    )  # fmt: skip
    cash = {"name": "Cash Operations", "directorate": "Operations", "mtd": "0-4 hours",
            "critical_rating": "Critical"}  # fmt: skip
    # Divisions are added in a draft version: the former routes only read.
    old = ra.post("/api/ra/divisions", json=cash)
    assert old.status_code == 409
    assert "This setting is now changed in a draft version." in old.get_data(as_text=True)
    admin = as_user(ra, ALAN, BCM_ADMIN)
    assert admin.post(f"{BASE}/divisions", json=cash).status_code == 409
    version = draft(admin)
    rows = f"{VERSIONS}/{version['code']}/divisions"
    created = admin.post(f"{rows}?kind=head_office", json=cash)
    assert created.status_code == 201, created.json
    division = created.json
    duplicate = admin.post(f"{rows}?kind=head_office", json={**cash, "name": "cash operations"})
    assert duplicate.status_code == 422
    # Nothing changes until the draft is published.
    assert admin.get("/api/ra/divisions").json["items"] == []
    publish(admin, version)
    assert [row["name"] for row in ra.get("/api/ra/divisions").json["items"]] == ["Cash Operations"]
    assert ra.get("/api/ra/divisions?kind=branch").json["items"] == []

    saved = ra.put(
        f"/api/ra/locations/{location['id']}/occupants",
        json={"occupants": [{"division_id": division["id"], "unit_name": "x", "mtd": "1 week"},
                            {"unit_name": "Legacy unit", "mtd": "4 hours"}]},
    )  # fmt: skip
    assert saved.status_code == 200, saved.json
    first, legacy = saved.json["occupants"]
    assert (first["unit_name"], first["mtd"], first["critical_rating"]) == (
        "Cash Operations",
        "0-4 hours",
        "Critical",
    )
    assert (legacy["unit_name"], legacy["critical_rating"]) == ("Legacy unit", None)
    missing = ra.put(f"/api/ra/locations/{location['id']}/occupants",
                     json={"occupants": [{"division_id": 999}]})  # fmt: skip
    assert missing.status_code == 422
    blank = ra.put(f"/api/ra/locations/{location['id']}/occupants",
                   json={"occupants": [{"floor": "3"}]})  # fmt: skip
    assert blank.status_code == 422

    # BCM changes the division in a draft; the building's unit follows once it is published.
    version = draft(admin)
    one = f"{VERSIONS}/{version['code']}/divisions/{division['id']}?kind=head_office"
    changed = admin.patch(one, json={"name": "Cash & Payment Operations", "mtd": "4-12 hours"})
    assert changed.status_code == 200 and changed.json["used_by"] == 1, changed.json
    unit = admin.get(f"/api/ra/locations/{location['id']}").json["occupants"][0]
    assert (unit["unit_name"], unit["mtd"]) == ("Cash Operations", "0-4 hours")
    changes = admin.get(f"{VERSIONS}/{version['code']}/diff?kind=head_office").json["changes"]
    changes = [row for row in changes if row["part"] != "Version"]
    assert {(row["part"], row["item"], row["field"], row["to"]) for row in changes} == {
        ("Divisions", "Cash & Payment Operations", "Name", "Cash & Payment Operations"),
        ("Divisions", "Cash & Payment Operations", "MTD", "4-12 hours"),
    }
    assert admin.delete(one).status_code == 409
    admin.patch(one, json={"is_active": False})
    publish(admin, version)
    unit = admin.get(f"/api/ra/locations/{location['id']}").json["occupants"][0]
    assert (unit["unit_name"], unit["mtd"]) == ("Cash & Payment Operations", "4-12 hours")
    assert admin.get("/api/ra/divisions").json["items"] == []
    # The former read route answers from RA HO's active version.
    assert len(admin.get(f"{BASE}/divisions").json["items"]) == 1


MONDAY = datetime(2026, 10, 5, 2, 0)  # 09:00 WIB


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        ra_notifications.mail,
        "send",
        lambda to, subject, html, **kw: sent.append({"to": to, "subject": subject}) or True,
    )
    return sent


def test_reminder_settings_like_scca(ra):
    admin = as_user(ra, ALAN, BCM_ADMIN)
    current = admin.get(f"{BASE}/settings").json
    assert current["escalate_after_days"] == 7 and current["renewal_notice_days"] == [90, 30, 7]
    assert (current["window_start_hour"], current["window_end_hour"]) == (8, 17)
    body = {k: current[k] for k in current if k not in {"updated_at", "updated_by"}}
    saved = admin.put(
        f"{BASE}/settings",
        json={**body, "extra_escalation_emails": ["bcm@example.co.id"],
              "renewal_notice_days": [7, 60, 7]},
    )  # fmt: skip
    assert saved.status_code == 200, saved.json
    assert saved.json["renewal_notice_days"] == [60, 7]
    assert saved.json["updated_by"] == ALAN["name"]
    assert admin.put(f"{BASE}/settings", json={**body, "escalate_after_days": 2}).status_code == 422
    late = {**body, "window_start_hour": 17, "window_end_hour": 9}
    assert admin.put(f"{BASE}/settings", json=late).status_code == 422
    assert as_user(ra, RINA).put(f"{BASE}/settings", json=body).status_code == 403
    admin = as_user(ra, ALAN, BCM_ADMIN)
    admin.put(f"{BASE}/settings", json={**body, "reminders_enabled": False})
    assert reminders.run(MONDAY).skipped == "Reminders are off in RA configuration."


def test_reminders_then_escalation_once(ra, mails):
    bcm = make_user({"email": "bcm@example.co.id", "name": "BCM Head"}, roles=("bcm_admin",))
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    assert act(ra, assessment, "submit").status_code == 200
    row = db.session.get(RaAssessment, assessment["id"])
    row.submitted_at = MONDAY
    db.session.commit()

    assert reminders.run(MONDAY + timedelta(days=2, hours=1)).reminded == 0  # Wednesday
    thursday = MONDAY + timedelta(days=3, hours=1)
    assert reminders.run(thursday).reminded == 1
    assert reminders.run(thursday).reminded == 0  # nothing twice
    assert mails[-1]["subject"].startswith("Reminder:")
    saturday = MONDAY + timedelta(days=5, hours=1)
    assert reminders.run(saturday).skipped == "Outside the sending window."
    assert reminders.run(MONDAY + timedelta(days=7, hours=1)).reminded == 1  # Monday: day 5

    wednesday = MONDAY + timedelta(days=9, hours=1)  # 7 working days
    result = reminders.run(wednesday)
    assert result.escalated == 1 and result.reminded == 1
    escalation = next(m for m in mails if m["subject"].startswith("Escalation"))
    assert bcm.email in escalation["to"]
    assert reminders.run(wednesday + timedelta(hours=2)).escalated == 0

    board = as_user(ra, RINA, BCM_ADMIN).get("/api/ra/approvals/board").json["items"]
    assert board[0]["escalated_at"] and board[0]["reminders_sent"] == 3
    nudged = ra.post(f"/api/ra/assessments/{assessment['id']}/nudge")
    assert nudged.status_code == 200 and nudged.json["sent"] is True
    assert mails[-1]["subject"].startswith("Reminder from BCM:")
    assert (
        as_user(ra, ALAN).post(f"/api/ra/assessments/{assessment['id']}/nudge").status_code == 403
    )

    # Returned and submitted again: the reminder clock starts over.
    admin = as_user(ra, RINA, BCM_ADMIN)
    assert act(admin, assessment, "return", comment="Fix it").status_code == 200
    as_user(ra, ALAN)
    assert act(ra, assessment, "submit").status_code == 200
    step = next(s for s in db.session.get(RaAssessment, assessment["id"]).signoffs
                if s.role == "prepared_by")  # fmt: skip
    assert (step.reminders_sent, step.escalated_at) == (0, None)


def test_need_revision_reminds_the_assessor_each_working_day_until_a_change_is_saved(ra, mails):
    """A rejection emails the assessor at once; until a change is saved they are reminded once
    each working day (from the next one, inside the sending window), then never again."""
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    assert act(ra, assessment, "submit").status_code == 200
    admin = as_user(ra, RINA, BCM_ADMIN)
    assert act(admin, assessment, "return", comment="Fix H05.").status_code == 200
    returned = mails[-1]
    assert returned["subject"].startswith("Rejected:")
    assert returned["to"] == [ALAN["email"]]  # the assessor
    row = db.session.get(RaAssessment, assessment["id"])
    row.returned_at = MONDAY
    db.session.commit()

    def revision_reminders(when):
        return reminders.run(when).revision_reminders

    assert revision_reminders(MONDAY + timedelta(hours=3)) == 0  # the day of the return
    tuesday = MONDAY + timedelta(days=1, hours=1)
    assert revision_reminders(tuesday) == 1
    assert mails[-1]["subject"].startswith("Reminder: revise")
    assert mails[-1]["to"] == [ALAN["email"]]
    assert revision_reminders(tuesday + timedelta(hours=4)) == 0  # once a day
    assert reminders.run(MONDAY + timedelta(days=5, hours=1)).skipped  # Saturday: none
    assert revision_reminders(MONDAY + timedelta(days=2, hours=1)) == 1  # Wednesday

    as_user(ra, ALAN)
    url = f"/api/ra/assessments/{assessment['id']}"
    assert ra.put(url, json={"lic_phone": "0812-7777-8888"}).status_code == 200
    assert revision_reminders(MONDAY + timedelta(days=3, hours=1)) == 0  # changed: no more
    event = db.session.query(AuditEvent).filter_by(event="ra.revision_started").one()
    assert event.detail["ref_no"] == assessment["ref_no"]


def test_renewal_notices_go_once_and_stop_with_a_renewal(ra, mails):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")
    for person in (ALAN, RINA, BUDI, DEWI):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    as_user(ra, ALAN)
    row = db.session.get(RaAssessment, assessment["id"])
    row.due_date = local_today() + timedelta(days=25)
    db.session.commit()
    noon = datetime.combine(local_today(), datetime.min.time()) + timedelta(hours=5)
    while noon.weekday() >= 5:
        noon += timedelta(days=1)

    assert reminders.run(noon).renewal_notices == 1
    assert mails[-1]["subject"].startswith("RA renewal due in")
    assert reminders.run(noon).renewal_notices == 0
    assert db.session.scalars(db.select(RaNotice.kind)).all() == ["renewal_30"]

    row.due_date = local_today() - timedelta(days=2)
    db.session.commit()
    assert reminders.run(noon).overdue_notices == 1
    assert mails[-1]["subject"].startswith("RA renewal overdue")
    assert reminders.run(noon).overdue_notices == 0
    assert reminders.run(noon + timedelta(days=35)).overdue_notices == 1

    row.due_date = local_today() + timedelta(days=5)
    db.session.commit()
    create(ra, location_id=assessment["location"]["id"], period_year=2026)
    assert reminders.run(noon).renewal_notices == 0  # a renewal is being worked on


def test_version_codes_are_numbered_per_kind_like_sccas(admin):
    """Codes like V.4 are unique per kind and given when the draft starts (V.5), with the name
    after the tool, as SCCA's. The draft's name and notes change, its code doesn't."""
    for row in db.session.scalars(db.select(RaFormulaVersion)):
        row.code = "V.4"
        row.name = f"{'RA Branch Tools' if row.kind == 'branch' else 'RA HO Tools'} V.4"
    db.session.commit()
    created = draft(admin)
    assert (created["code"], created["name"]) == ("V.5", "RA HO Tools V.5")
    # Both kinds have V.4: the kind picks one.
    assert admin.get(f"{VERSIONS}/V.4").status_code == 422
    assert admin.get(f"{VERSIONS}/V.4?kind=branch").json["kind"] == "branch"
    branch = admin.get("/api/ra/formula?version=V.4&kind=branch").json
    assert branch["kind"] == "branch"
    url = f"{VERSIONS}/V.5?kind=head_office"
    renamed = admin.patch(url, json={"name": "RA HO Tools V.5 for CIMB Niaga"}).json
    assert (renamed["code"], renamed["name"]) == ("V.5", "RA HO Tools V.5 for CIMB Niaga")
    # The code isn't edited any more.
    assert admin.patch(url, json={"code": "V.6"}).status_code == 422
    other = draft(admin, kind="branch")
    assert (other["code"], other["name"]) == ("V.5", "RA Branch Tools V.5")


def test_a_draft_without_the_code_in_its_name_is_named_after_the_tool(admin):
    for row in db.session.scalars(db.select(RaFormulaVersion)):
        row.code, row.name = "V.04", "HO Risk Assessment Location Version 2025 r4"
    db.session.commit()
    assert draft(admin)["code"] == "V.5"
    assert admin.get(f"{VERSIONS}/V.5?kind=head_office").json["name"] == "RA HO Tools V.5"


def test_a_draft_moves_to_the_active_version_like_sccas(admin):
    """A draft on an older version moves to the active one: ratings of hazards the new version
    still has stay, those of a hazard it dropped are cleared and listed."""
    before = create(admin)
    url = f"/api/ra/assessments/{before['id']}"
    rated = admin.put(
        f"{url}/ratings",
        json={
            "ratings": [
                {"code": "H01", "historical": 2, "probability": 3, "mitigation": "Pompa"},
                {"code": "H33", "historical": 1, "probability": 1, "mitigation": "CCTV"},
            ]
        },
    )
    assert rated.status_code == 200, rated.json
    assert admin.get(url).json["can_move_version"] is False  # already on the active one

    version = draft(admin)
    body = hazards_body(version)
    body["categories"][0]["hazards"][0]["name"] = "Heavy rainfall or overflowing water."
    for category in body["categories"]:
        category["hazards"] = [h for h in category["hazards"] if h["code"] != "H33"]
    body["categories"] = [c for c in body["categories"] if c["hazards"]]
    edited = admin.put(f"{VERSIONS}/{version['code']}/hazards", json=body)
    assert edited.status_code == 200, edited.json
    publish(admin, edited.json)

    waiting = admin.get(url).json
    assert (waiting["formula_version"], waiting["latest_version"]) == ("2025-r4", "2025-r5")
    assert waiting["can_move_version"] is True
    moved = admin.post(f"{url}/move-version")
    assert moved.status_code == 200, moved.json
    assert moved.json["formula_version"] == "2025-r5"
    assert moved.json["can_move_version"] is False
    assert [row["code"] for row in moved.json["ratings"]] == ["H01"]
    assert moved.json["ratings"][0]["mitigation"] == "Pompa"
    assert len(moved.json["cleared"]) == 1 and moved.json["cleared"][0].startswith("Ratings of H33")
    # Its hazard pages now read the new version (the description of H01).
    formula = admin.get("/api/ra/formula?version=2025-r5").json
    assert formula["categories"][0]["hazards"][0]["name"] == "Heavy rainfall or overflowing water."
    assert admin.post(f"{url}/move-version").status_code == 409
    event = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.version_moved")).one()
    assert event.detail["to_version"] == "2025-r5"

    # Only a draft moves, and only by its assessor or LICOM. Rina can't even open it.
    sign_in(admin, RINA, roles=("bcm_user",))
    assert admin.get(url).status_code == 403
    assert admin.post(f"{url}/move-version").status_code == 403


# --- Hazards: one name per group, and disaster or incident live -------------------------------


def test_a_group_has_one_name_shown_where_its_english_label_was(admin):
    version = draft(admin)
    first = version["categories"][0]
    assert first["label"] == first["name"]  # the former English label is no longer shown
    body = hazards_body(version)
    for category in body["categories"]:
        category.pop("label")  # the new screen sends no label
    body["categories"][0]["name"] = "Bencana alam (renamed)"
    saved = admin.put(f"{VERSIONS}/{version['code']}/hazards?kind=head_office", json=body)
    assert saved.status_code == 200, saved.json
    renamed = saved.json["categories"][0]
    assert renamed["name"] == renamed["label"] == "Bencana alam (renamed)"
    formula = admin.get(f"/api/ra/formula?version={version['code']}&kind=head_office").json
    assert formula["categories"][0]["label"] == "Bencana alam (renamed)"


def test_the_type_of_event_of_a_hazard_is_live_and_audited(admin):
    active = admin.get(f"{VERSIONS}/2025-r4?kind=head_office").json
    assert active["hazard_types"]["H01"] == "disaster"  # natural disasters by default
    assert active["can"]["set_hazard_type"] is True and active["can"]["edit"] is False

    # Saved at once, also on the active version.
    changed = admin.put(f"{BASE}/hazard-types/H01", json={"type": "incident"})
    assert changed.status_code == 200 and changed.json == {"code": "H01", "type": "incident"}
    assert admin.get(f"{VERSIONS}/2025-r4?kind=head_office").json["hazard_types"]["H01"] == (
        "incident"
    )
    types = {row["code"]: row["type"] for row in admin.get("/api/ra/hazard-types").json["items"]}
    assert types["H01"] == "incident"
    events = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "ra.hazard_types_updated")
    ).all()
    assert [event.detail for event in events] == [
        {"changed": {"H01": {"from": "disaster", "to": "incident"}}}
    ]
    # The same type again changes nothing and isn't audited again.
    admin.put(f"{BASE}/hazard-types/H01", json={"type": "incident"})
    assert db.session.query(AuditEvent).filter_by(event="ra.hazard_types_updated").count() == 1

    # A hazard new in a draft has its group's default type, and can be changed too.
    version = draft(admin)
    body = hazards_body(version)
    body["categories"][0]["hazards"].append({"short_name": "Kekeringan", "name": "Kekeringan"})
    saved = admin.put(f"{VERSIONS}/{version['code']}/hazards?kind=head_office", json=body).json
    added = saved["categories"][0]["hazards"][-1]["code"]
    assert saved["hazard_types"][added] == "disaster"
    assert admin.put(f"{BASE}/hazard-types/{added}", json={"type": "incident"}).status_code == 200

    assert admin.put(f"{BASE}/hazard-types/H99", json={"type": "incident"}).status_code == 422
    assert admin.put(f"{BASE}/hazard-types/H01", json={"type": "outbreak"}).status_code == 422


def test_changing_the_type_of_event_needs_the_manage_permission(ra):
    as_user(ra, RINA, ("viewer",))
    assert ra.put(f"{BASE}/hazard-types/H01", json={"type": "incident"}).status_code == 403
