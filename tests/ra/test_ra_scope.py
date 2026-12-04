"""RA access scope and Monitoring like SCCA's: the rules (RA configuration > Access scope), who
may pick a location for an Annual review, what Monitoring shows outside BCM, the organization
filters, List > RA(s) and Renewals > Generate annual review."""

import io
from datetime import timedelta

import openpyxl
import pytest

from app.extensions import db
from app.models import AuditEvent, RaAccessRule, RaAssessment, User
from app.services.scca.workdays import local_today
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import ADDRESS, open_ra_scope, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, LICOM, create, create_location
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers
from tests.ra.test_ra_workflow import approve_all, set_due, watching

MONITORING = "/api/ra/monitoring"
RULES = "/api/admin/ra-config/access-rules"
OUT_OF_SCOPE = "is outside your access scope (RA configuration > Access scope)."
# Takes part in no test RA (Rina signs them all, see ho_signers).
NINA = {"email": "nina@example.co.id", "name": "Nina"}
# A D-2, picked as the LICOM of generated annual reviews.
DEDE = {"email": "dede@example.co.id", "name": "Dede"}


def licom_id() -> int:
    return make_user(DEDE, org_level="D-2", mobile_phone="0817-7777-8888").id


def alan_id() -> int:
    return db.session.scalars(db.select(User.id).filter_by(username=ALAN["email"])).one()


@pytest.fixture
def ra(signed_in, monkeypatch):
    from app.services.ra import notifications

    monkeypatch.setattr(notifications.mail, "send", lambda *args, **kw: True)
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def final_ra(client, name="Griya", due_in=20, **location):
    """A building with a final RA due in `due_in` days, made by Alan (its LIC)."""
    building = create_location(client, name=name, **location)
    assessment = complete_assessment(client, location_id=building["id"])
    assign(client, assessment, ho_signers())
    act(client, assessment, "submit")
    approve_all(client, assessment)
    set_due(assessment["id"], local_today() + timedelta(days=due_in))
    return building, assessment


def test_access_rules_are_managed_like_sccas(ra):
    sign_in(ra, ALAN, roles=("bcm_admin",))
    data = ra.get(RULES).json
    assert [rule["name"] for rule in data["items"]] == ["Directorate heads"]
    default = data["items"][0]
    assert (default["levels"], default["kinds"], default["can_generate"]) == (
        ["D-1", "D-2"], [], True
    )  # fmt: skip
    assert [item["code"] for item in data["options"]["reasons"]] == [
        "annual_review", "structural_change"
    ]  # fmt: skip
    assert {"code": "branch", "label": "Branches"} in data["options"]["kinds"]
    assert "OPS" in data["options"]["directorates"]

    rina = make_user(RINA, roles=("bcm_user",))
    body = {"name": "Stand-in", "reasons": ["annual_review"], "user_ids": [rina.id]}
    assert ra.post(RULES, json=body).json["details"] == {
        "valid_until": "A rule for named users needs a Valid until date."
    }
    created = ra.post(RULES, json={**body, "valid_until": "2026-12-31", "kinds": ["branch"]})
    assert created.status_code == 201, created.json
    rule = created.json
    assert rule["users"] == [{"id": rina.id, "name": RINA["name"]}]
    wrong = ra.post(RULES, json={**body, "reasons": ["new_building"], "valid_until": "2026-12-31"})
    assert "reasons" in wrong.json["details"]

    updated = ra.put(f"{RULES}/{rule['id']}", json={**body, "valid_until": "2027-01-31"})
    assert updated.json["valid_until"] == "2027-01-31"
    events = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.access_rule_changed"))
    assert [event.detail["action"] for event in events] == ["created", "updated"]

    # The last active rule stays.
    assert ra.delete(f"{RULES}/{rule['id']}").status_code == 204
    only = data["items"][0]["id"]
    assert ra.delete(f"{RULES}/{only}").json["details"] == {
        "rule": "Keep at least one active rule."
    }

    # Check a user: Alan (D-2 of OPS) is in the default rule.
    checked = ra.get(f"{RULES}/check", query_string={"user_id": alan_id()}).json
    assert [item["name"] for item in checked["rules"]] == ["Directorate heads"]
    assert checked["can_generate"] is True

    # A BCM user reads nothing here.
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get(RULES).status_code == 403


def test_the_reason_rules_follow_sccas(ra):
    """As SCCA's update: an Annual review renews any final RA (not only one near its renewal)
    while no other RA of the building is open; a Structural change too, but not when the
    renewal is overdue. New assessment's picker gets the reasons (scope `problems`)."""
    watching(ra)  # BCM: every building is in scope, so only the reason rules decide
    later, _ = final_ra(ra, name="Griya", due_in=300)  # renewal far off
    late, _ = final_ra(ra, name="Graha", due_in=-5)  # renewal overdue
    body = {"period_year": 2026, "assessment_date": "2026-03-02", "licom_user_id": alan_id(),
            "lic_phone": "0812-1111-2222", "licom_phone": "0813-3333-4444"}  # fmt: skip

    def scope(reason):
        found = ra.get("/api/ra/locations/scope", query_string={"reason": reason}).json
        return found["problems"]

    assert scope("annual_review") == {}
    assert scope("structural_change") == {
        str(late["id"]): "Graha's renewal is overdue: start an Annual review instead of a"
        " Structural change."
    }
    overdue = ra.post(
        ASSESSMENTS,
        json={**body, "location_id": late["id"], "reason": "structural_change",
              "due_date": "2026-09-01"},
    )  # fmt: skip
    assert overdue.json["details"] == {"location_id": scope("structural_change")[str(late["id"])]}

    # An Annual review of a final RA whose renewal is far off is fine; it is then open.
    review = ra.post(
        ASSESSMENTS, json={**body, "location_id": later["id"], "reason": "annual_review"}
    )
    assert review.status_code == 201, review.json
    busy = f"{review.json['ref_no']} is already open for Griya."
    assert scope("annual_review")[str(later["id"])] == busy
    assert scope("structural_change")[str(later["id"])] == busy
    for reason in ("annual_review", "structural_change"):
        again = ra.post(
            ASSESSMENTS,
            json={**body, "period_year": 2027, "assessment_date": "2027-01-04",
                  "location_id": later["id"], "reason": reason, "due_date": "2027-06-01"},
        )  # fmt: skip
        assert again.json["details"] == {"location_id": busy}, reason
    # The open RA itself may change its reason: it doesn't count against itself.
    url = f"{ASSESSMENTS}/{review.json['id']}"
    changed = ra.put(url, json={"reason": "structural_change", "due_date": "2026-12-01"})
    assert changed.json["reason"] == "structural_change", changed.json
    mine = ra.get(
        "/api/ra/locations/scope",
        query_string={"reason": "annual_review", "assessment_id": review.json["id"]},
    ).json["problems"]
    assert str(later["id"]) not in mine


def test_an_annual_review_picks_a_location_the_scope_opens(ra):
    building, final = final_ra(ra)
    rina_id = make_user(RINA, roles=("bcm_user",)).id
    body = {
        "location_id": building["id"],
        "period_year": 2026,
        "assessment_date": "2026-03-02",
        "reason": "annual_review",
        "licom_user_id": rina_id,
        "lic_phone": "0812-1111-2222",
        "licom_phone": "0813-3333-4444",
    }
    # Rina has no organization level: no rule opens the building to her.
    sign_in(ra, RINA, roles=("bcm_user",))
    refused = ra.post(ASSESSMENTS, json=body)
    assert refused.json["details"] == {"location_id": f"Griya {OUT_OF_SCOPE}"}
    scoped = ra.get("/api/ra/locations/scope", query_string={"reason": "annual_review"}).json
    assert scoped == {"all": False, "ids": [], "problems": {}}
    # New building is not scoped.
    assert (
        ra.get("/api/ra/locations/scope", query_string={"reason": "new_building"}).json["all"]
        is True
    )

    # A D-2 of another directorate is still out; of the building's directorate, in.
    open_ra_scope(RINA, directorate="FIN")
    assert ra.post(ASSESSMENTS, json=body).status_code == 422
    open_ra_scope(RINA)
    scoped = ra.get("/api/ra/locations/scope", query_string={"reason": "annual_review"}).json
    assert scoped["ids"] == [building["id"]]
    made = ra.post(ASSESSMENTS, json=body)
    assert made.status_code == 201, made.json

    # BCM (ra.monitor) works on every location.
    db.session.delete(db.session.get(RaAssessment, made.json["id"]))
    db.session.get(User, rina_id).org_level = None
    db.session.commit()
    sign_in(ra, RINA, roles=("bcm_user", "bcm_management"))
    assert (
        ra.get("/api/ra/locations/scope", query_string={"reason": "annual_review"}).json["all"]
        is True
    )
    assert ra.post(ASSESSMENTS, json=body).status_code == 201


def test_monitoring_outside_bcm_shows_my_ras_and_my_scope(ra):
    final_ra(ra, name="Griya")
    other, _ = final_ra(ra, name="Graha", directorate="FIN")
    create_location(ra, name="Sentraya")
    nina = make_user(NINA, roles=("bcm_user",))

    # BCM sees every building.
    names = [
        row["location"]["name"] for row in watching(ra).get(f"{MONITORING}/register").json["items"]
    ]  # noqa: E501
    assert names == ["Graha", "Griya", "Sentraya"]

    # Nina takes part in no RA: nothing in the List; Renewals shows what her scope opens.
    sign_in(ra, NINA, roles=("bcm_user",))
    assert ra.get(f"{MONITORING}/register").json["total"] == 0
    assert ra.get(f"{MONITORING}/renewals").json["total"] == 0
    open_ra_scope(NINA)
    rows = ra.get(f"{MONITORING}/renewals").json["items"]
    assert [row["location"]["name"] for row in rows] == ["Griya"]
    assert ra.get(f"{MONITORING}/register").json["total"] == 0

    # She signs Graha's RA: it is hers to see in the List and in Approval.
    signoff = db.session.scalars(db.select(RaAssessment).filter_by(location_id=other["id"])).first()
    signoff.signoffs[0].signer_id = nina.id
    db.session.commit()
    names = [row["location"]["name"] for row in ra.get(f"{MONITORING}/register").json["items"]]
    assert names == ["Graha"]


def test_organization_on_buildings_and_in_the_filters(ra):
    building = create_location(
        ra,
        name="Griya",
        sub_directorate="Ops Support",
        org_group="Building Management",
        org_level="D-2",
        division="GA",
        department="Facilities",
    )
    assert (building["org_group"], building["org_level"]) == ("Building Management", "D-2")
    assert (building["directorate"], building["division"], building["department"]) == (
        "OPS", "GA", "Facilities"
    )  # fmt: skip
    create_location(ra, name="Graha", directorate="FIN", division="Treasury", org_group="Liquidity")
    # A branch's Sub Directorate is its region and its Group its area.
    branch = ra.post(
        "/api/ra/locations",
        json={
            **ADDRESS,
            "kind": "branch",
            "name": "KCP Bogor",
            "region": "Region Jabar",
            "area": "Area Bogor",
        },
    ).json
    assert (branch["sub_directorate"], branch["org_group"]) == ("Region Jabar", "Area Bogor")
    # With no region directory, the form picks the Sub Directorate and Group instead, and the
    # region and area follow them.
    picked = ra.post(
        "/api/ra/locations",
        json={
            **ADDRESS,
            "kind": "branch",
            "name": "KCP Depok",
            "sub_directorate": "Region Jabar",
            "org_group": "Area Depok",
            "org_level": "D-3",
        },
    ).json
    assert (picked["region"], picked["area"], picked["org_level"]) == (
        "Region Jabar", "Area Depok", "D-3"
    )  # fmt: skip
    moved = ra.put(f"/api/ra/locations/{picked['id']}", json={"org_group": "Area Bekasi"}).json
    assert (moved["region"], moved["area"]) == ("Region Jabar", "Area Bekasi")

    client = watching(ra)
    values = client.get(f"{MONITORING}/org-values").json
    assert values["directorates"] == ["FIN", "OPS"]
    assert values["divisions"] == ["GA", "Treasury"]
    rows = client.get(f"{MONITORING}/register", query_string={"directorate": "FIN"}).json
    assert [row["location"]["name"] for row in rows["items"]] == ["Graha"]
    assert rows["items"][0]["location"]["division"] == "Treasury"
    rows = client.get(f"{MONITORING}/register", query_string={"department": "Facilities"}).json
    assert [row["location"]["name"] for row in rows["items"]] == ["Griya"]
    assert values["groups"] == ["Building Management", "Liquidity"]
    rows = client.get(
        f"{MONITORING}/register", query_string={"org_group": "Building Management"}
    ).json
    assert [row["location"]["org_group"] for row in rows["items"]] == ["Building Management"]
    sheet = openpyxl.load_workbook(
        io.BytesIO(client.get(f"{MONITORING}/register.xlsx?directorate=FIN").data)
    ).active
    assert sheet["A2"].value == "Filters: Directorate FIN"
    # The building form's lists: the user master's values and the buildings'.
    form = ra.get("/api/ra/org-values").json
    assert {"OPS", "FIN"} <= set(form["directorates"]) and "Facilities" in form["departments"]
    assert "Building Management" in form["groups"]
    assert {"D-2", "D-3"} <= set(form["levels"])


def test_location_ras_lists_every_ra_with_the_current_one(ra):
    building, final = final_ra(ra)
    draft = ra.post(
        ASSESSMENTS,
        json={
            "location_id": building["id"],
            "period_year": 2026,
            "assessment_date": "2026-03-02",
            "reason": "annual_review",
            "copy_from_id": final["id"],
        },
    ).json
    client = watching(ra)
    data = client.get(f"{MONITORING}/location-ras", query_string={"location_id": building["id"]})
    rows = data.json["items"]
    assert [(row["id"], row["mark"]) for row in rows] == [
        (draft["id"], None),
        (final["id"], "current"),
    ]  # noqa: E501
    assert rows[1]["assessor"] == ALAN["name"] and rows[1]["licom"]
    exported = client.get(f"{MONITORING}/location-ras.xlsx?location_id={building['id']}")
    assert exported.status_code == 200
    assert f"{building['code']}-RA-history.xlsx" in exported.headers["Content-Disposition"]
    sheet = openpyxl.load_workbook(io.BytesIO(exported.data)).active
    assert [sheet.cell(6, 1).value, sheet.cell(7, 10).value] == [draft["ref_no"], "Current"]
    assert client.get(f"{MONITORING}/location-ras").status_code == 422


def test_generate_annual_reviews_from_renewals(ra):
    griya, griya_final = final_ra(ra, name="Griya")
    graha, graha_final = final_ra(ra, name="Graha", directorate="FIN")
    rows = {row["location"]["name"]: row for row in ra.get(f"{MONITORING}/renewals").json["items"]}
    # Alan made both final RAs, so he may renew both, his scope or not.
    assert rows["Griya"]["can_generate"] is True and rows["Graha"]["can_generate"] is True
    assert rows["Griya"]["renewal_status"] == "not_started"
    assert rows["Griya"]["licom"] and rows["Griya"]["location"]["directorate"] == "OPS"

    # Nina, a D-2 of OPS, may generate Griya's (her scope) but not Graha's.
    make_user(NINA, roles=("bcm_user",), mobile_phone="0815-5555-6666")
    open_ra_scope(NINA)
    sign_in(ra, NINA, roles=("bcm_user",))
    rows = {row["location"]["name"]: row for row in ra.get(f"{MONITORING}/renewals").json["items"]}
    assert set(rows) == {"Griya"} and rows["Griya"]["can_generate"] is True
    assert ra.get(f"{MONITORING}/renewals").json["contributor_levels"] == ["D-2"]
    # The LICOM is picked, as SCCA's contributor: a D-2 with RA access, not Nina herself.
    ids = [griya_final["id"], graha_final["id"], 999]
    generate = f"{MONITORING}/renewals/generate"
    assert ra.post(generate, json={"assessment_ids": ids}).json["details"] == {
        "licom_user_id": "Pick the LICOM."
    }
    nina_id = db.session.scalars(db.select(User.id).filter_by(username=NINA["email"])).one()
    herself = ra.post(generate, json={"assessment_ids": ids, "licom_user_id": nina_id})
    assert herself.json["details"] == {
        "licom_user_id": "Pick someone else. You are the assessor and LIC."
    }
    rina_id = make_user(RINA, roles=("bcm_user",)).id
    wrong = ra.post(generate, json={"assessment_ids": ids, "licom_user_id": rina_id})
    assert wrong.json["details"] == {"licom_user_id": "The LICOM must be a D-2 user."}
    dede = licom_id()
    picker = ra.get(f"{MONITORING}/renewals/contributors?kind=head_office").json
    assert dede in [row["id"] for row in picker["items"]]
    assert nina_id not in [row["id"] for row in picker["items"]]
    result = ra.post(generate, json={"assessment_ids": ids, "licom_user_id": dede}).json
    assert [row["renews"] for row in result["created"]] == [griya_final["ref_no"]]
    assert [row["reason"] for row in result["refused"]] == [
        "Outside your access scope (RA configuration > Access scope).",
        "Not a final RA.",
    ]
    draft = ra.get(f"{ASSESSMENTS}/{result['created'][0]['id']}").json
    # Nina generated it: she is its assessor and LIC, Dede its LICOM. An annual review starts
    # unrated: the earlier cycle's ratings don't come along.
    assert (draft["created_by"], draft["lic_name"], draft["lic_phone"]) == (
        NINA["name"], NINA["name"], "0815-5555-6666"
    )  # fmt: skip
    assert (draft["reason"], draft["status"]) == ("annual_review", "draft")
    assert (draft["licom_user"]["id"], draft["licom_phone"]) == (dede, "0817-7777-8888")
    assert draft["renewal_of"]["id"] == griya_final["id"]
    assert draft["ratings"] == []
    assert (
        db.session.scalars(db.select(AuditEvent).filter_by(event="ra.renewal_generated"))
        .one()
        .detail["renews"]
        == griya_final["ref_no"]
    )

    # Generated once: the next try skips it (an RA is open), and the row can't generate.
    again = ra.post(generate, json={"assessment_ids": [griya_final["id"]], "licom_user_id": dede})
    assert again.json["skipped"][0]["open_ref_no"] == draft["ref_no"]
    row = ra.get(f"{MONITORING}/renewals").json["items"][0]
    assert (row["renewal_status"], row["can_generate"]) == ("draft", False)

    # Without a mobile number, the new LIC can't be set: refused, saying why.
    sign_in(ra, ALAN, roles=("bcm_admin",))
    db.session.get(User, alan_id()).mobile_phone = None
    db.session.get(RaAssessment, graha_final["id"]).lic_user_id = make_user(NINA, roles=None).id
    db.session.commit()
    refused = ra.post(generate, json={"assessment_ids": [graha_final["id"]], "licom_user_id": dede})
    assert "no mobile number" in refused.json["refused"][0]["reason"]
    # Viewers can't generate.
    sign_in(ra, NINA, roles=("viewer",))
    assert (
        ra.post(f"{MONITORING}/renewals/generate", json={"assessment_ids": [1]}).status_code == 403
    )


def test_who_opens_and_edits_an_ra_like_sccas(ra):
    """As SCCA's: BCM of the side, its assessor (LIC), LICOM and signers open an RA. Only the
    assessor and the LICOM edit a draft. Anyone else gets a 403 and doesn't see it listed."""
    building = create_location(ra, name="Griya")
    draft = create(ra, location_id=building["id"])
    url = f"{ASSESSMENTS}/{draft['id']}"

    sign_in(ra, NINA, roles=("bcm_user",))
    assert ra.get(url).status_code == 403
    assert ra.get(url).json["message"].startswith("This RA opens for its assessor")
    assert draft["id"] not in [row["id"] for row in ra.get(ASSESSMENTS).json["items"]]

    sign_in(ra, LICOM, roles=("bcm_user",))
    detail = ra.get(url).json
    assert (detail["can_edit"], detail["can_submit"]) == (True, True)
    assert ra.put(url, json={"licom_phone": "0813-0000-1111"}).status_code == 200
    mine = ra.get(f"{ASSESSMENTS}?mine=1").json["items"]
    assert [(row["id"], row["my_role"]) for row in mine] == [(draft["id"], "licom")]
    assert mine[0]["next_step"] == "Rate all 33 hazards"

    # BCM opens every RA of the side, but only the assessor and the LICOM change it.
    sign_in(ra, RINA, roles=("bcm_admin",))
    assert ra.get(url).json["can_edit"] is False
    assert ra.put(url, json={"licom_phone": "0813-2222-3333"}).json["message"] == (
        "Only the assessor and the LICOM of this RA can change it."
    )
    assert ra.get(f"{ASSESSMENTS}?mine=1").json["total"] == 0


def test_a_generated_annual_review_shows_read_only_to_the_directorate(ra):
    """As SCCA's directorate view: who an access rule covers sees a generated annual review of
    a location the rule opens in Manage, read-only. A rule can open only the locations whose
    last final RA has a highest residual it names."""
    griya, griya_final = final_ra(ra, name="Griya")
    created = ra.post(
        f"{MONITORING}/renewals/generate",
        json={"assessment_ids": [griya_final["id"]], "licom_user_id": licom_id()},
    ).json["created"]
    draft_id = created[0]["id"]
    make_user(NINA, roles=("bcm_user",))
    open_ra_scope(NINA)

    sign_in(ra, NINA, roles=("bcm_user",))
    mine = ra.get(f"{ASSESSMENTS}?mine=1").json["items"]
    assert [(row["id"], row["my_role"]) for row in mine] == [(draft_id, "directorate")]
    assert mine[0]["renewal_of"]["ref_no"] == griya_final["ref_no"]
    url = f"{ASSESSMENTS}/{draft_id}"
    assert ra.get(url).json["can_edit"] is False
    assert ra.put(url, json={"licom_phone": "0813-0000-1111"}).status_code == 403

    # A rule for another highest residual no longer opens Griya.
    level = db.session.get(RaAssessment, griya_final["id"]).highest_residual_level
    rule = db.session.scalars(db.select(RaAccessRule)).one()
    rule.risk_levels = [other for other in ("Low", "Medium", "High") if other != level][:1]
    db.session.commit()
    assert ra.get(f"{ASSESSMENTS}?mine=1").json["total"] == 0
    assert ra.get(url).status_code == 403


def test_the_default_rule_is_seeded(ra):
    rule = db.session.scalars(db.select(RaAccessRule)).one()
    assert rule.reasons == ["annual_review", "structural_change"] and rule.can_generate


def test_the_scope_loads_assessments_in_one_query_whatever_the_number_of_locations(ra):
    """The building picker's scope loads every location's RAs in a batch, not one query per
    location (N+1)."""
    from sqlalchemy import event

    watching(ra)
    final_ra(ra, name="Griya", due_in=300)
    final_ra(ra, name="Graha", due_in=-5)
    create_location(ra, name="Wisma")
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        found = ra.get("/api/ra/locations/scope", query_string={"reason": "structural_change"})
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert found.status_code == 200, found.json
    loads = [sql for sql in statements if sql.lstrip().startswith("SELECT ra_assessments.")]
    # One batched load per location_states() call (scope ids and reason problems), never one
    # per location.
    assert len(loads) <= 2, loads
    assert all("ra_assessments.location_id IN" in sql for sql in loads), loads
