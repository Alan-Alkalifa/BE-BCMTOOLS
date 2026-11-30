"""SCCA configuration versions: choice lists, questions and guides, sign-off steps (order,
mandatory, chosen/default/fixed signer), the formula, rating notes, four-eyes publish, the
calculator, impact and diff, live signers and moving a draft SCCA to the active version."""

import pytest

from app.extensions import db
from app.models import Application, AuditEvent, SccaAssessment, SccaFormulaVersion
from app.models.scca import SIGNOFF_ROLES
from app.services.scca import reports
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import SAMPLE_RATINGS, create_signers, signer_claims
from tests.scca.test_scca_approval import (  # noqa: F401
    ANSWERS,
    as_signer,
    create,
    mails,
    ready,
    url,
)

BOB = {"email": "bob@example.co.id", "name": "Bob Publisher"}
BASE = "/api/admin/scca-config/versions"


def as_admin(client, person=RINA):
    return sign_in(client, person, roles=["bcm_admin"])


def events(name: str) -> list[AuditEvent]:
    return list(db.session.scalars(db.select(AuditEvent).filter_by(event=name)))


def start_draft(client) -> dict:
    as_admin(client)
    response = client.post(BASE, json={})
    assert response.status_code == 201, response.json
    return response.json


def publish(client, code: str) -> dict:
    as_admin(client)
    response = client.post(f"{BASE}/{code}/request-publish")
    assert response.status_code == 200, response.json
    as_admin(client, BOB)
    response = client.post(f"{BASE}/{code}/publish")
    assert response.status_code == 200, response.json
    return response.json


def steps_payload(draft: dict, **changes) -> list[dict]:
    keys = (
        "code",
        "title",
        "short",
        "mandatory",
        "signer_mode",
        "signer_roles",
        "excel_box",
        "comments_all_tabs",
    )
    rows = [{key: step[key] for key in keys} for step in draft["steps"]]
    for row in rows:
        row.update(changes.get(row["code"], {}))
    return rows


# --- reading ----------------------------------------------------------------------------------


def test_every_scca_user_reads_the_active_configuration(signed_in):
    body = signed_in.get("/api/scca/config").json
    assert body["code"] == "V4.2"
    assert body["status"] == "active"
    assert body["renewal_months"] == 24
    assert [item["code"] for item in body["lists"]["deployment_model"]] == [
        "On-premise",
        "SaaS",
        "PaaS",
        "IaaS",
    ]
    assert body["lists"]["deployment_model"][0]["label"] == "On Premises"
    assert [step["code"] for step in body["steps"]] == list(SIGNOFF_ROLES)
    assert all(step["mandatory"] and step["signer_mode"] == "chosen" for step in body["steps"])
    assert {note["kind"] for note in body["rating_notes"]} == {"follows", "a3", "i4"}
    critical = body["recovery_standards"][0]
    assert (critical["rto_to_h"], critical["mtd_to_h"], critical["uptime_min_pct"]) == (
        2,
        4,
        99.5,
    )
    assert len(body["questions"]) == 18
    assert {w["scope"] for w in body["weights"]} >= {"CIA", "C:TYPE0", "P:P3=5"}

    # The admin page and drafts are not for an assessor.
    assert signed_in.get(BASE).status_code == 403
    start_draft(signed_in)
    sign_in(signed_in, ALAN)
    assert signed_in.get("/api/scca/config?version=V4.3").status_code == 404
    as_admin(signed_in)
    assert signed_in.get("/api/scca/config?version=V4.3").json["status"] == "draft"


def test_bcm_management_reads_but_does_not_edit(signed_in):
    sign_in(signed_in, RINA, roles=["bcm_management"])
    listing = signed_in.get(BASE)
    assert listing.status_code == 200
    assert listing.json["can_start_draft"] is False
    assert signed_in.post(BASE, json={}).status_code == 403


# --- the draft --------------------------------------------------------------------------------


def test_a_draft_is_a_copy_of_the_active_version(signed_in):
    draft = start_draft(signed_in)
    assert (draft["code"], draft["status"], draft["based_on"]) == ("V4.3", "draft", "V4.2")
    assert draft["name"].endswith("V4.3 for CIMB Niaga")
    active = signed_in.get(f"{BASE}/V4.2").json
    for key in ("questions", "weights", "thresholds", "matrix", "recovery_standards", "lists"):
        assert draft[key] == active[key], key
    assert draft["can"]["edit"] and not active["can"]["edit"]
    assert signed_in.post(BASE, json={}).status_code == 409  # one draft at a time
    assert events("scca.config_draft_started")[0].detail == {
        "version": "V4.3",
        "copied_from": "V4.2",
    }
    # Only the draft changes.
    put = signed_in.put(f"{BASE}/V4.2/steps", json={"steps": steps_payload(active)})
    assert put.status_code == 409


def test_lists_keep_their_codes_and_rules(signed_in):
    draft = start_draft(signed_in)
    items = [dict(item) for item in draft["lists"]["deployment_model"]]
    items.append({"code": "Hybrid", "label": "Hybrid cloud", "report_text": "Hybrid", "attrs": {}})
    response = signed_in.put(f"{BASE}/V4.3/lists/deployment_model", json={"items": items})
    assert response.status_code == 200, response.json
    assert response.json["lists"]["deployment_model"][-1]["code"] == "Hybrid"
    assert events("scca.config_changed")[0].detail["part"] == "list:deployment_model"

    # A published code is retired, never deleted.
    gone = [item for item in items if item["code"] != "SaaS"]
    refused = signed_in.put(f"{BASE}/V4.3/lists/deployment_model", json={"items": gone})
    assert refused.status_code == 422
    assert "inactive" in refused.json["details"]["items"]

    categories = [dict(item) for item in draft["lists"]["category"]]
    categories[0]["code"] = "Super critical"
    refused = signed_in.put(f"{BASE}/V4.3/lists/category", json={"items": categories})
    assert "fixed" in refused.json["details"]["items"]
    categories = [dict(item) for item in draft["lists"]["category"]]
    categories[1]["label"] = "Very important (VI)"
    categories[1]["attrs"]["color"] = "primary"
    assert (
        signed_in.put(f"{BASE}/V4.3/lists/category", json={"items": categories}).status_code == 200
    )

    reasons = [dict(item) for item in draft["lists"]["assessment_reason"]]
    reasons[1]["attrs"] = {}
    refused = signed_in.put(f"{BASE}/V4.3/lists/assessment_reason", json={"items": reasons})
    assert "renewal" in refused.json["details"]["items"]
    bad = [dict(item) for item in draft["lists"]["hours"]]
    bad[1]["attrs"] = {"hours": "one"}
    refused = signed_in.put(f"{BASE}/V4.3/lists/hours", json={"items": bad})
    assert refused.json["details"]["items.1.attrs.hours"] == "Must be a float."


def test_questions_and_guides_change_but_not_their_codes(signed_in):
    draft = start_draft(signed_in)
    questions = [
        {key: q[key] for key in ("code", "component", "label", "question", "options")}
        for q in draft["questions"]
    ]
    questions[0]["question"] = "Seberapa rahasia data nasabah yang diproses?"
    questions[0]["options"][0]["guidance"] = "Data nasabah sangat rahasia."
    response = signed_in.put(f"{BASE}/V4.3/questions", json={"questions": questions})
    assert response.status_code == 200, response.json
    assert response.json["questions"][0]["question"].startswith("Seberapa rahasia")
    assert (
        signed_in.get("/api/scca/config").json["questions"][0]["question"]
        != (questions[0]["question"])
    )  # the active version is untouched
    refused = signed_in.put(f"{BASE}/V4.3/questions", json={"questions": questions[1:]})
    assert refused.status_code == 422


def test_formula_checks_weights_thresholds_and_matrix(signed_in):
    draft = start_draft(signed_in)
    weights = [dict(w) for w in draft["weights"]]
    for w in weights:
        if w["scope"] == "CIA":
            w["weight"] = 0.5
    refused = signed_in.put(f"{BASE}/V4.3/formula", json={"weights": weights})
    assert "not 1" in refused.json["details"]["weights.CIA"]

    for w in weights:
        if w["scope"] == "CIA":
            w["weight"] = {"C": 0.25, "I": 0.25, "A": 0.5}[w["key"]]
    thresholds = [dict(t) for t in draft["thresholds"]]
    for t in thresholds:
        if t["kind"] == "CIA" and t["level"] == 5:
            t["min_score"] = 0.9
    response = signed_in.put(
        f"{BASE}/V4.3/formula", json={"weights": weights, "thresholds": thresholds}
    )
    assert response.status_code == 200, response.json
    change = events("scca.config_changed")[-1].detail
    assert change["parts"] == ["thresholds", "weights"]

    broken = [dict(t) for t in thresholds]
    broken[0]["min_score"] = 0.1
    refused = signed_in.put(f"{BASE}/V4.3/formula", json={"thresholds": broken})
    assert refused.status_code == 422
    refused = signed_in.put(f"{BASE}/V4.3/formula", json={"matrix": draft["matrix"][:24]})
    assert refused.json["details"]["matrix"] == "Fill each of the 25 cells once."

    # The calculator and the impact preview use the draft's formula.
    calc = signed_in.post(f"{BASE}/V4.3/calculate", json={"ratings": SAMPLE_RATINGS}).json
    active = signed_in.post("/api/scca/calculate", json={"ratings": SAMPLE_RATINGS}).json
    assert calc["result"]["cia_score"] != active["result"]["cia_score"]
    diff = signed_in.get(f"{BASE}/V4.3/diff").json
    assert diff["compared_with"] == "V4.2"
    assert {"Weights", "Thresholds"} <= {change["section"] for change in diff["changes"]}


def test_impact_lists_the_sccas_whose_category_would_change(signed_in):
    create(signed_in)
    draft = start_draft(signed_in)
    matrix = [dict(m, category="Other") for m in draft["matrix"]]
    signed_in.put(f"{BASE}/V4.3/formula", json={"matrix": matrix})
    impact = signed_in.get(f"{BASE}/V4.3/impact").json
    assert (impact["compared_with"], impact["checked"], impact["changed"]) == ("V4.2", 1, 1)
    assert impact["items"][0]["category_new"] == "Other"


# --- publish ----------------------------------------------------------------------------------


def test_publish_needs_a_second_person(signed_in):
    old = create(signed_in)
    start_draft(signed_in)
    make_user(BOB, roles=["bcm_admin"])
    assert signed_in.post(f"{BASE}/V4.3/publish").status_code == 409  # not requested
    assert signed_in.post(f"{BASE}/V4.3/request-publish").status_code == 200
    mine = signed_in.get(f"{BASE}/V4.3").json
    assert mine["can"]["publish"] is False
    assert signed_in.post(f"{BASE}/V4.3/publish").status_code == 403

    # An edit withdraws the request, so the approver sees the final content.
    signed_in.patch(f"{BASE}/V4.3", json={"notes": "Sign-off defaults"})
    assert signed_in.get(f"{BASE}/V4.3").json["requested_by"] is None
    signed_in.post(f"{BASE}/V4.3/request-publish")

    as_admin(signed_in, BOB)
    assert signed_in.get(f"{BASE}/V4.3").json["can"]["publish"] is True
    published = signed_in.post(f"{BASE}/V4.3/publish").json
    assert (published["status"], published["published_by"]) == ("active", "Bob Publisher")
    assert signed_in.get(f"{BASE}/V4.2").json["status"] == "retired"
    assert events("scca.config_published")[0].detail["retired"] == "V4.2"

    sign_in(signed_in, ALAN)
    new = create(signed_in, application_code="HRP", application_name="HR Portal")
    assert (new["formula_version"], signed_in.get(url(old)).json["formula_version"]) == (
        "V4.3",
        "V4.2",
    )
    moved = signed_in.get(url(old)).json
    assert moved["can_move_version"] is True and moved["latest_version"] == "V4.3"


def test_discard_a_draft(signed_in):
    start_draft(signed_in)
    assert signed_in.delete(f"{BASE}/V4.3").status_code == 204
    assert db.session.scalar(db.select(SccaFormulaVersion).filter_by(code="V4.3")) is None
    assert events("scca.config_discarded")


# --- choices from the SCCA's version ----------------------------------------------------------


def test_new_choices_reach_the_forms_and_the_report(signed_in):
    draft = start_draft(signed_in)
    items = [dict(item) for item in draft["lists"]["deployment_model"]]
    items.append({"code": "Hybrid", "label": "Hybrid cloud", "report_text": "Hybrid"})
    items[1]["active"] = False  # SaaS retires
    signed_in.put(f"{BASE}/V4.3/lists/deployment_model", json={"items": items})
    sign_in(signed_in, ALAN)
    saas = create(signed_in, deployment_model="SaaS")  # V4.2 still active
    refused = signed_in.post(
        "/api/scca/assessments",
        json={**{"application_name": "X", "deployment_model": "Hybrid"}},
    )
    assert "deployment_model" in refused.json["details"]

    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")
    sign_in(signed_in, ALAN)
    hybrid = create(
        signed_in, application_code="HRP", application_name="HR", deployment_model="Hybrid"
    )
    assessment = db.session.get(SccaAssessment, hybrid["id"])
    assert reports.build_report_data(assessment).deployment_model == "Hybrid"
    refused = signed_in.post(
        "/api/scca/assessments",
        json={"application_name": "Y", "application_code": "Y", "deployment_model": "SaaS"},
    )
    assert "deployment_model" in refused.json["details"]
    # The V4.2 SCCA keeps SaaS.
    assert signed_in.put(url(saas), json={"deployment_model": "SaaS"}).status_code == 200


def test_the_renewal_period_comes_from_the_version(signed_in):
    start_draft(signed_in)
    signed_in.patch(f"{BASE}/V4.3", json={"renewal_months": 12})
    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")
    sign_in(signed_in, ALAN)
    body = create(signed_in, assessment_date="2026-10-01")
    assert body["due_date"] == "2027-10-01"
    from tests.scca.scca_seed import give_final, open_scope

    cbs = db.session.scalars(db.select(Application).filter_by(application_code="CBS")).one()
    give_final(cbs)
    open_scope(make_user(ALAN), cbs)
    late = signed_in.post(
        "/api/scca/assessments",
        json={
            **{k: v for k, v in body.items() if k in {"application_owner"}},
            "application_id": db.session.scalars(
                db.select(Application).filter_by(application_code="CBS")
            )
            .one()
            .id,
            "application_name": "Core Banking",
            "assessment_reason": "system_change",
            "assessment_date": "2026-10-01",
            "due_date": "2028-01-01",
            "business_stakeholders": "Ops",
            "country": "Indonesia",
            "vendor_name": "In-house",
            "deployment_model": "SaaS",
            "customer_facing": True,
            "business_days": "Mon-Fri",
            "business_hours": "08-18",
        },
    )
    assert (
        late.json["details"]["due_date"] == "Cannot be later than 1 year after the assessment date."
    )


# --- sign-off steps ---------------------------------------------------------------------------


def configure_v43(client, **changes) -> dict:
    draft = start_draft(client)
    response = client.put(f"{BASE}/V4.3/steps", json={"steps": steps_payload(draft, **changes)})
    assert response.status_code == 200, response.json
    make_user(BOB, roles=["bcm_admin"])
    publish(client, "V4.3")
    return response.json


def test_the_last_step_stays_required_and_roles_must_exist(signed_in):
    draft = start_draft(signed_in)
    refused = signed_in.put(
        f"{BASE}/V4.3/steps",
        json={"steps": steps_payload(draft, bcm_acknowledgement={"mandatory": False})},
    )
    assert refused.json["details"]["steps.8.mandatory"] == "The last step is always required."
    refused = signed_in.put(
        f"{BASE}/V4.3/steps",
        json={"steps": steps_payload(draft, bcm_reviewer={"signer_roles": ["nobody"]})},
    )
    assert "Unknown roles" in refused.json["details"]["steps.2.signer_roles"]


def test_an_optional_step_without_a_signer_is_skipped(signed_in, mails):  # noqa: F811
    configure_v43(signed_in, enterprise_architecture={"mandatory": False})
    sign_in(signed_in, ALAN)
    draft = create(signed_in)
    signoffs = [row for row in create_signers() if row["role"] != "enterprise_architecture"]
    signed_in.put(url(draft), json={"signoffs": signoffs})
    assert signed_in.post(url(draft, "submit")).status_code == 200
    for role in SIGNOFF_ROLES:
        if role == "enterprise_architecture":
            continue
        as_signer(signed_in, role)
        response = signed_in.post(url(draft, "approve"))
        assert response.status_code == 200, (role, response.json)
    sign_in(signed_in, ALAN)
    body = signed_in.get(url(draft)).json
    assert body["status"] == "final"
    skipped = next(row for row in body["signoffs"] if row["role"] == "enterprise_architecture")
    assert skipped["skipped"] is True
    data = reports.build_report_data(db.session.get(SccaAssessment, draft["id"]))
    stamp = next(s for s in data.signoffs if s.role == "enterprise_architecture").stamp
    assert stamp == "Not required"


def test_default_and_fixed_signers_are_live_settings(signed_in, mails):  # noqa: F811
    configure_v43(
        signed_in,
        service_level_mgmt={"signer_mode": "default"},
        bcm_acknowledgement={"signer_mode": "fixed", "signer_roles": ["bcm_admin", "bcm_user"]},
    )
    payload = create_signers()
    by_role = {row["role"]: row["user_id"] for row in payload}
    head = make_user(signer_claims("bcm_acknowledgement"), roles=("bcm_admin",))
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    steps = {
        row["code"]: row for row in signed_in.get("/api/admin/settings/scca/signers").json["items"]
    }
    assert set(steps) == {"service_level_mgmt", "bcm_acknowledgement"}
    viewer = by_role["it_support_pic"]
    refused = signed_in.put(
        "/api/admin/settings/scca/signers/bcm_acknowledgement", json={"user_id": viewer}
    )
    assert "role" in refused.json["details"]["user_id"]
    for code, user_id in (
        ("bcm_acknowledgement", head.id),
        ("service_level_mgmt", by_role["service_level_mgmt"]),
    ):
        response = signed_in.put(
            f"/api/admin/settings/scca/signers/{code}", json={"user_id": user_id}
        )
        assert response.status_code == 200, response.json
    assert len(events("scca.signer_changed")) == 2

    sign_in(signed_in, ALAN)
    draft = create(signed_in)
    signoffs = {row["role"]: row for row in draft["signoffs"]}
    assert signoffs["service_level_mgmt"]["user_id"] == by_role["service_level_mgmt"]
    assert signoffs["bcm_acknowledgement"]["user_id"] == head.id
    # The fixed signer can't be changed on the SCCA.
    others = [row for row in payload if row["role"] != "bcm_acknowledgement"]
    refused = signed_in.put(
        url(draft),
        json={"signoffs": [*others, {"role": "bcm_acknowledgement", "user_id": viewer}]},
    )
    assert "fixed signer" in refused.json["details"]["signoffs.8.user_id"]
    assert signed_in.put(url(draft), json={"signoffs": others}).status_code == 200

    # The setting is live: a change reaches the draft at Submit.
    other = make_user({"email": "x@example.co.id", "name": "New BCM Head"}, roles=("bcm_user",))
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    signed_in.put(
        "/api/admin/settings/scca/signers/bcm_acknowledgement", json={"user_id": other.id}
    )
    sign_in(signed_in, ALAN)
    assert signed_in.post(url(draft, "submit")).status_code == 200
    body = signed_in.get(url(draft)).json
    fixed = next(row for row in body["signoffs"] if row["role"] == "bcm_acknowledgement")
    assert fixed["name"] == "New BCM Head"


def test_submit_stops_without_a_fixed_signer(signed_in, mails):  # noqa: F811
    configure_v43(signed_in, bcm_acknowledgement={"signer_mode": "fixed"})
    sign_in(signed_in, ALAN)
    draft = create(signed_in)
    others = [row for row in create_signers() if row["role"] != "bcm_acknowledgement"]
    signed_in.put(url(draft), json={"signoffs": others})
    refused = signed_in.post(url(draft, "submit"))
    assert refused.status_code == 422
    assert "Acknowledged by BCM" in refused.json["details"]["fixed_signers"]


# --- moving a draft to the active version -----------------------------------------------------


def test_a_draft_moves_to_the_active_version(signed_in):
    old = ready(signed_in)
    draft = start_draft(signed_in)
    questions = [
        {key: q[key] for key in ("code", "component", "label", "question", "options")}
        for q in draft["questions"]
    ]
    c1 = next(q for q in questions if q["code"] == "C1")
    c1["options"] = [o for o in c1["options"] if o["rating"] != SAMPLE_RATINGS["C1"]]
    signed_in.put(f"{BASE}/V4.3/questions", json={"questions": questions})
    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")

    sign_in(signed_in, ALAN)
    response = signed_in.post(url(old, "move-version"))
    assert response.status_code == 200, response.json
    body = response.json
    assert body["formula_version"] == "V4.3"
    assert body["cleared"] == ["Rating C1"]
    assert "C1" in body["missing_answers"]
    assert len(body["answers"]) == 17
    assert signed_in.post(url(old, "move-version")).status_code == 409
    assert events("scca.version_moved")[0].detail["to_version"] == "V4.3"


@pytest.mark.parametrize("person", [ALAN])
def test_only_an_editor_moves_a_draft(signed_in, person):
    old = create(signed_in)
    start_draft(signed_in)
    make_user(BOB, roles=["bcm_admin"])
    publish(signed_in, "V4.3")
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    assert signed_in.post(url(old, "move-version")).status_code == 403


def test_the_standard_sets_rpo_ha_dr_capacity_and_dr_type_per_category(signed_in):
    draft = start_draft(signed_in)
    standards = [dict(s) for s in draft["recovery_standards"]]
    standards[0].update(rpo="Nope", ha="Not a choice", dr_capacity=50, dr_type="Hot DR")
    refused = signed_in.put(f"{BASE}/V4.3/formula", json={"recovery_standards": standards})
    assert refused.status_code == 422
    assert "HA (Prod / DR)" in refused.json["details"]["recovery_standards.0.ha"]
    assert "RPO" in refused.json["details"]["recovery_standards.0.rpo"]

    standards[0].update(rpo="LST", ha="Yes (Prod)")
    saved = signed_in.put(f"{BASE}/V4.3/formula", json={"recovery_standards": standards}).json
    critical = next(s for s in saved["recovery_standards"] if s["category"] == "Critical")
    assert (critical["rpo"], critical["ha"], critical["dr_capacity"], critical["dr_type"]) == (
        "LST",
        "Yes (Prod)",
        50,
        "Hot DR",
    )
    other = next(s for s in saved["recovery_standards"] if s["category"] == "Other")
    assert other["ha"] is None  # every category is listed, Other included


def test_the_configuration_loads_question_options_in_one_query(signed_in):
    from sqlalchemy import event

    from app.extensions import db

    statements = []

    def count(conn, cursor, statement, *args):
        if "FROM scca_question_options" in statement:
            statements.append(statement)

    engine = db.engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        db.session.expire_all()
        body = signed_in.get("/api/scca/config").json
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert body["questions"] and body["questions"][0]["options"]
    assert len(statements) <= 1
