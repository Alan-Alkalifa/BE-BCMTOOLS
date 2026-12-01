import pytest

from app.extensions import db
from app.models import SccaAssessment, SccaInterdependency
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import (
    SAMPLE_RATINGS,
    add_application,
    finalise_linked,
    give_final,
    interdependency,
    open_scope,
)

SAMPLE_ANSWERS = [
    {"code": code, "rating": rating, "justification": f"Why {code}"}
    for code, rating in SAMPLE_RATINGS.items()
]


APPLICATION = {
    "application_code": "CCOMNI",
    "application_name": "CC Omni",
    "assessment_reason": "new_application",
    "assessment_date": "2026-03-01",
    "application_owner": "Cards",
    "it_support": "IT Support",
    "business_stakeholders": "Retail",
    "deployment_model": "On-premise",
    "customer_facing": True,
    "business_days": "Mon-Fri",
    "business_hours": "08-18",
    "country": "Indonesia",
    "vendor_name": "In-house",
}


def create(client, **fields):
    response = client.post("/api/scca/assessments", json={**APPLICATION, **fields})
    assert response.status_code == 201, response.json
    return response.json


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/scca/formula"),
        ("get", "/api/scca/recovery-standards"),
        ("post", "/api/scca/calculate"),
        ("get", "/api/scca/applications"),
        ("get", "/api/scca/assessments"),
        ("post", "/api/scca/assessments"),
        ("get", "/api/scca/assessments/1"),
        ("put", "/api/scca/assessments/1"),
        ("put", "/api/scca/assessments/1/answers"),
        ("put", "/api/scca/assessments/1/interdependencies"),
    ],
)
def test_requires_login(client, method, path):
    assert getattr(client, method)(path).status_code == 401


def test_formula_and_recovery_standards(signed_in):
    formula = signed_in.get("/api/scca/formula").json
    assert formula["code"] == "V4.2"
    assert len(formula["questions"]) == 18
    c1 = formula["questions"][0]
    assert c1["code"] == "C1"
    assert [o["rating"] for o in c1["options"]] == [5, 3, 1]
    assert c1["options"][0]["label"] == "5.Critical"

    assert len(formula["matrix"]) == 25
    assert formula["matrix"][0] == {"cia_level": 1, "poloss_level": 5, "category": "Important"}
    assert {"kind": "CIA", "level": 5, "min_score": 0.81} in formula["thresholds"]

    standards = signed_in.get("/api/scca/recovery-standards").json["items"]
    assert [s["category"] for s in standards] == [
        "Critical",
        "Very Important",
        "Important",
        "Necessary",
        "Other",
    ]
    assert standards[0]["mtd"] == "(0 - 4 jam)"
    assert standards[0]["rto"] == "(0 - 2 jam)"
    assert standards[0]["uptime"] == "99.5%"
    assert standards[-1]["uptime"] == "Not applicable"


def test_formula_without_active_version(app, client):
    sign_in(client, ALAN)
    assert client.get("/api/scca/formula").status_code == 503


def test_calculate_preview(signed_in):
    response = signed_in.post("/api/scca/calculate", json={"ratings": SAMPLE_RATINGS})
    assert response.json["missing"] == []
    result = response.json["result"]
    assert result["cia_score"] == 0.84
    assert result["poloss_score"] == 0.7
    assert result["category"] == "Critical"

    partial = signed_in.post("/api/scca/calculate", json={"ratings": {"C1": 5}}).json
    assert partial["result"] is None
    assert len(partial["missing"]) == 17


def test_calculate_rejects_disallowed_rating(signed_in):
    response = signed_in.post("/api/scca/calculate", json={"ratings": {"C1": 4}})
    assert response.status_code == 422
    assert response.json["error"] == "validation_failed"
    assert "ratings.C1" in response.json["details"]


def test_create_answer_and_result(signed_in):
    draft = create(signed_in, assessment_date="2026-03-01", answers=SAMPLE_ANSWERS[:5])
    assert draft["formula_version"] == "V4.2"
    assert draft["assessment_date"] == "2026-03-01"
    assert len(draft["answers"]) == 5
    assert draft["result"]["final_category"] is None
    assert draft["result"]["cia_score"] is None
    assert draft["created_by"] == "Alan Alkalifa"

    response = signed_in.put(
        f"/api/scca/assessments/{draft['id']}/answers", json={"answers": SAMPLE_ANSWERS}
    )
    body = response.json
    assert response.status_code == 200
    assert body["missing_answers"] == []
    assert body["result"]["confidentiality_score"] == 0.88
    assert body["result"]["integrity_score"] == 0.64
    assert body["result"]["availability_score"] == 0.96
    assert body["result"]["cia_level"] == 5
    assert body["result"]["poloss_level"] == 4
    assert body["result"]["computed_category"] == "Critical"
    assert body["result"]["final_category"] == "Critical"
    assert body["result"]["calculated_at"].endswith("Z")

    rerated = signed_in.put(
        f"/api/scca/assessments/{draft['id']}/answers",
        json={"answers": [{"code": "C1", "rating": 1}]},
    ).json
    c1 = rerated["answers"][0]
    assert (c1["rating"], c1["justification"]) == (1, "Why C1")


def test_answers_reject_disallowed_rating_and_unknown_code(signed_in):
    draft = create(signed_in)
    response = signed_in.put(
        f"/api/scca/assessments/{draft['id']}/answers",
        json={"answers": [{"code": "C3", "rating": 2}, {"code": "Z1", "rating": 1}]},
    )
    assert response.status_code == 422
    assert set(response.json["details"]) == {"answers.C3", "answers.Z1"}

    response = signed_in.put(
        f"/api/scca/assessments/{draft['id']}/answers",
        json={"answers": [{"code": "C1", "rating": 9}]},
    )
    assert response.status_code == 422
    assert "answers.0.rating" in response.json["details"]


def test_create_requires_application_details(signed_in):
    response = signed_in.post("/api/scca/assessments", json={"application_name": "CC Omni"})
    assert response.status_code == 422
    assert "application_code" in response.json["details"]
    assert "assessment_reason" in response.json["details"]


def test_ref_no_reason_and_renewal_due_date(signed_in):
    created = create(signed_in)
    assert created["ref_no"] == "SCCA-2026-0001"
    assert created["assessor"] == "Alan Alkalifa"
    assert created["due_date"] == "2028-03-01"

    chg = add_application("CHG", "Change app")
    give_final(chg)
    open_scope(make_user(ALAN), chg)
    sooner = create(
        signed_in,
        application_id=chg.id,
        assessment_reason="system_change",
        due_date="2027-03-01",
    )
    assert sooner["ref_no"] == "SCCA-2026-0002"
    assert sooner["due_date"] == "2027-03-01"

    other = add_application("CHG2", "Other change app")
    give_final(other)
    open_scope(make_user(ALAN), other)
    too_late = signed_in.post(
        "/api/scca/assessments",
        json={
            **APPLICATION,
            "application_id": other.id,
            "assessment_reason": "system_change",
            "due_date": "2029-01-01",
        },
    )
    assert too_late.status_code == 422
    assert "due_date" in too_late.json["details"]


def test_user_search(signed_in):
    response = signed_in.get("/api/users?q=alan")
    assert response.status_code == 200
    assert response.json["items"][0]["display_name"] == "Alan Alkalifa"


def test_override_rules(signed_in):
    draft = create(signed_in, answers=SAMPLE_ANSWERS)
    url = f"/api/scca/assessments/{draft['id']}"

    response = signed_in.put(
        url, json={"override_type": "downgrade", "override_category": "Important"}
    )
    assert response.status_code == 422
    assert set(response.json["details"]) == {"justification", "cim_ref_no"}

    response = signed_in.put(
        url,
        json={"override_type": "upgrade", "override_category": "Important", "justification": "x"},
    )
    assert response.status_code == 422
    assert response.json["details"]["cim_ref_no"] == "Required for an upgrade or downgrade."
    assert response.json["details"]["override_category"] == "Must be higher than Critical."

    response = signed_in.put(
        url,
        json={
            "override_type": "upgrade",
            "override_category": "Important",
            "justification": "x",
            "cim_ref_no": "CIM-2026-001",
        },
    )
    assert response.json["details"] == {"override_category": "Must be higher than Critical."}

    response = signed_in.put(
        url,
        json={
            "override_type": "downgrade",
            "override_category": "Very Important",
            "justification": "Compensating controls in place",
            "cim_ref_no": "CIM-2026-001",
        },
    )
    assert response.status_code == 200
    assert response.json["result"]["computed_category"] == "Critical"
    assert response.json["result"]["final_category"] == "Very Important"

    cleared = signed_in.put(url, json={"override_type": None}).json
    assert cleared["override_category"] is None
    assert cleared["result"]["final_category"] == "Critical"


def test_update_header_recovery_values_and_signoffs(signed_in):
    budi = make_user(
        {"email": "budi@example.co.id", "name": "Budi"},
        job_title="Head of Cards",
        department="Cards",
    )
    draft = create(signed_in, application_owner="Cards")
    url = f"/api/scca/assessments/{draft['id']}"
    body = signed_in.put(
        url,
        json={
            "customer_facing": True,
            "recovery_values": [{"kind": "final", "rto": "2", "dr_capacity": "100%"}],
            "signoffs": [{"role": "app_owner_d1", "user_id": budi.id}],
        },
    ).json
    assert body["application_owner"] == "Alan Alkalifa"  # the assessor, whatever was sent
    assert body["customer_facing"] is True
    assert body["recovery_values"][0]["rto"] == "2"
    assert (
        body["signoffs"][0]
        | {
            "role": "app_owner_d1",
            "user_id": budi.id,
            "name": "Budi",
            "designation": "Head of Cards",
            "sub_dir": "Cards",
        }
        == body["signoffs"][0]
    )

    body = signed_in.put(url, json={"recovery_values": [{"kind": "final", "rto": "4"}]}).json
    assert len(body["recovery_values"]) == 1
    assert body["recovery_values"][0] == {
        **body["recovery_values"][0],
        "rto": "4",
        "dr_capacity": None,
    }

    response = signed_in.put(url, json={"signoffs": [{"role": "ceo"}]})
    assert response.status_code == 422
    response = signed_in.put(url, json={"signoffs": [{"role": "app_owner_d1", "name": "Budi"}]})
    assert response.status_code == 422
    response = signed_in.put(url, json={"signoffs": [{"role": "app_owner_d1", "user_id": 999}]})
    assert response.json["details"] == {"signoffs.0.user_id": "Unknown user."}
    response = signed_in.put(url, json={"unknown_field": 1})
    assert response.status_code == 422


def test_interdependencies_are_replaced(signed_in):
    draft = create(signed_in)
    url = f"/api/scca/assessments/{draft['id']}/interdependencies"
    items = [
        interdependency("upstream", "Core Banking", dependency="Full"),
        interdependency("downstream", "Data Warehouse"),
        interdependency("upstream", "ESB", criticality_category="Critical"),
    ]
    finalise_linked(*items)
    body = signed_in.put(url, json={"interdependencies": items}).json
    assert [(i["direction"], i["seq"], i["system_name"]) for i in body["interdependencies"]] == [
        ("upstream", 1, "Core Banking"),
        ("upstream", 2, "ESB"),
        ("downstream", 1, "Data Warehouse"),
    ]

    body = signed_in.put(url, json={"interdependencies": items[1:2]}).json
    assert len(body["interdependencies"]) == 1
    assert db.session.execute(db.select(db.func.count(SccaInterdependency.id))).scalar() == 1


def test_list_filters_and_paginates(signed_in):
    create(
        signed_in,
        application_name="CC Omni Channel",
        application_code="CCOMNI",
        answers=SAMPLE_ANSWERS,
    )
    create(signed_in, application_name="HR Portal", application_code="HR")
    create(signed_in, application_name="Omni Mobile", application_code="MOBILE")

    listing = signed_in.get("/api/scca/assessments?per_page=2").json
    assert (listing["total"], listing["pages"], len(listing["items"])) == (3, 2, 2)

    names = [
        a["application_name"] for a in signed_in.get("/api/scca/assessments?q=omni").json["items"]
    ]
    assert sorted(names) == ["CC Omni Channel", "Omni Mobile"]

    critical = signed_in.get("/api/scca/assessments?category=Critical").json["items"]
    assert [a["application_name"] for a in critical] == ["CC Omni Channel"]
    assert critical[0]["is_complete"] is True


def test_application_search_returns_the_latest_header_per_application(signed_in):
    from datetime import date

    omni = add_application("CCOMNI", "CC Omni", category="Critical", rto_hours="2", rpo="LST")
    give_final(omni, assessment_date=date(2023, 3, 1))
    open_scope(make_user(ALAN), omni)
    review = {"application_id": omni.id, "assessment_reason": "annual_review"}
    old = create(signed_in, **review, assessment_date="2026-01-02", vendor_name="Old vendor")
    row = db.session.get(SccaAssessment, old["id"])
    row.status, row.assessment_date = "final", date(2024, 3, 1)  # reviewed in 2024
    db.session.commit()
    create(
        signed_in, **review, assessment_date="2026-03-01", vendor_name="KPSG", country="Indonesia"
    )
    add_application("HR", "HR Portal")
    add_application("OLITE", "Omni Lite")
    add_application("OLD", "Omni Legacy", is_active=False)

    items = signed_in.get("/api/scca/applications?q=omni").json["items"]
    assert [row["application_name"] for row in items] == ["CC Omni", "Omni Lite"]  # active only
    found = items[0]
    assert found["application_id"] == omni.id
    assert found["application_code"] == "CCOMNI"
    assert found["vendor_name"] == "KPSG"
    assert found["country"] == "Indonesia"
    assert found["deployment_model"] == "On-premise"
    assert found["customer_facing"] is True
    assert found["category"] == "Critical"
    assert found["rto_hours"] == "2" and found["rpo"] == "LST"
    assert found["last_assessment"]["assessment_date"] == "2026-03-01"
    assert found["last_assessment"]["status"] == "draft"
    assert "final_category" not in found
    assert items[1]["last_assessment"] is None  # in the master, no SCCA yet

    by_code = signed_in.get("/api/scca/applications?q=hr").json["items"]
    assert [row["application_code"] for row in by_code] == ["HR"]
    every = {
        row["application_code"] for row in signed_in.get("/api/scca/applications").json["items"]
    }
    assert {"CCOMNI", "HR", "OLITE"} <= every and "OLD" not in every


def test_application_search_covers_assessments_the_user_cannot_open(signed_in):
    from datetime import date

    omni = add_application("CCOMNI", "CC Omni")
    give_final(omni, assessment_date=date(2024, 9, 16))
    open_scope(make_user(ALAN), omni)
    create(signed_in, application_id=omni.id, assessment_reason="annual_review")
    sign_in(signed_in, RINA)
    assert signed_in.get("/api/scca/assessments").json["total"] == 0
    items = signed_in.get("/api/scca/applications?q=CCOMNI").json["items"]
    assert [row["application_name"] for row in items] == ["CC Omni"]
    assert items[0]["last_assessment"]["status"] == "draft"


def test_application_search_loads_sccas_in_a_fixed_number_of_queries(signed_in):
    from datetime import date

    from sqlalchemy import event

    def scca_queries() -> int:
        statements = []

        def count(conn, cursor, statement, *args):
            if "FROM scca_assessments" in statement or "FROM scca_recovery_values" in statement:
                statements.append(statement)

        engine = db.engine
        event.listen(engine, "before_cursor_execute", count)
        try:
            response = signed_in.get("/api/scca/applications?q=NPLUS")
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert response.status_code == 200, response.json
        return len(statements)

    for number in range(2):
        give_final(
            add_application(f"NPLUS{number}", f"Nplus {number}"), assessment_date=date(2024, 3, 1)
        )
    few = scca_queries()
    for number in range(2, 6):
        give_final(
            add_application(f"NPLUS{number}", f"Nplus {number}"), assessment_date=date(2024, 3, 1)
        )
    assert scca_queries() == few


def test_get_missing_assessment(signed_in):
    assert signed_in.get("/api/scca/assessments/999").status_code == 404


def test_no_one_can_delete_an_assessment(app, signed_in):
    draft = create(signed_in, answers=SAMPLE_ANSWERS)
    url = f"/api/scca/assessments/{draft['id']}"
    assert "can_delete" not in draft
    assert "can_delete" not in draft["permissions"]
    assert signed_in.delete(url).status_code == 405

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    assert signed_in.delete(url).status_code == 405
    assert db.session.get(SccaAssessment, draft["id"]) is not None


def _recovery(**values):
    row = {
        "availability_sla": None,
        "mtd": None,
        "rto": None,
        "rpo": None,
        "ha": None,
        "dr_capacity": None,
        "instance_type": None,
        "dr_type": None,
    }
    row.update(values)
    return row


def test_recovery_values_match_frontend_fields(signed_in):
    draft = create(signed_in)
    url = f"/api/scca/assessments/{draft['id']}"
    body = signed_in.put(
        url,
        json={
            "customer_facing": True,
            "recovery_values": [
                _recovery(
                    kind="current_it",
                    availability_sla="99.5",
                    rto="2",
                    rpo="LST",
                    ha="Yes (Prod)",
                    dr_capacity="100",
                    instance_type="Different",
                ),
                _recovery(
                    kind="business",
                    availability_sla="99.5",
                    mtd="4",
                    rto="2",
                    rpo="LST",
                    dr_capacity="100",
                ),
                _recovery(kind="regulatory", mtd="NA", rto="NA", rpo="NA"),
                _recovery(
                    kind="cimbn_standard",
                    availability_sla="99.5",
                    rto="2",
                    rpo="LST",
                    ha="Yes (Prod)",
                    dr_capacity="100",
                    dr_type="Warm DR",
                ),
                _recovery(
                    kind="final",
                    availability_sla="99.5",
                    mtd="4",
                    rto="2",
                    rpo="LST",
                    ha="Active - Active",
                    dr_capacity="50% - 50%",
                ),
            ],
        },
    ).json
    kinds = {row["kind"]: row for row in body["recovery_values"]}
    assert body["customer_facing"] is True
    assert kinds["current_it"]["instance_type"] == "Different"
    assert kinds["current_it"]["mtd"] is None
    assert kinds["current_it"]["dr_type"] is None
    # The CIMBN block is the configured standard (no DR type in the seeded one), not what was sent.
    assert kinds["cimbn_standard"]["dr_type"] is None
    assert kinds["cimbn_standard"]["instance_type"] is None
    assert kinds["final"]["ha"] == "Active - Active"
    assert kinds["final"]["dr_capacity"] == "50% - 50%"
    assert kinds["regulatory"]["rto"] == "NA"

    rejected = signed_in.put(
        url,
        json={"recovery_values": [{"kind": "current_it", "dr_type": "Hot DR", "rto": "2"}]},
    )
    assert rejected.status_code == 422
    assert rejected.json["details"]["recovery_values.0.dr_type"] == (
        "Not used for Current IT committed values."
    )

    too_high = signed_in.put(
        url,
        json={"recovery_values": [{"kind": "current_it", "availability_sla": "150"}]},
    )
    assert too_high.status_code == 422
    assert "0 to 100" in too_high.json["details"]["recovery_values.0.availability_sla"]

    hours = signed_in.put(
        url,
        json={"recovery_values": [{"kind": "current_it", "rto": "2 hours"}]},
    )
    assert hours.status_code == 422
    assert "1 to 24" in hours.json["details"]["recovery_values.0.rto"]

    final_capacity = signed_in.put(
        url,
        json={"recovery_values": [{"kind": "final", "dr_capacity": "80"}]},
    )
    assert final_capacity.status_code == 422
    assert "100%" in final_capacity.json["details"]["recovery_values.0.dr_capacity"]


def test_interdependency_gaps_use_committed_rto(signed_in):
    draft = create(signed_in)
    url = f"/api/scca/assessments/{draft['id']}"
    signed_in.put(url, json={"recovery_values": [{"kind": "current_it", "rto": "6"}]})
    item = interdependency(
        "upstream", "Core Banking", criticality_category="Critical", rto="12", dependency="Full"
    )
    finalise_linked(item)
    body = signed_in.put(f"{url}/interdependencies", json={"interdependencies": [item]}).json
    gaps = body["interdependencies"][0]["gaps"]
    assert "RTO 12 h is longer than the committed RTO of 6 h." in gaps

    updated = signed_in.put(
        url,
        json={"recovery_values": [{"kind": "current_it", "rto": "12"}]},
    ).json
    assert updated["interdependencies"][0]["gaps"] == ""

    bad = signed_in.put(
        f"{url}/interdependencies",
        json={
            "interdependencies": [{"direction": "upstream", "system_name": "X", "rpo": "15 min"}]
        },
    )
    assert bad.status_code == 422
    assert "LDB, NA, LST" in bad.json["details"]["interdependencies.0.rpo"]


@pytest.mark.parametrize("model", ["On-premise", "SaaS", "PaaS", "IaaS"])
def test_deployment_models_match_the_workbook(signed_in, model):
    assert create(signed_in, deployment_model=model)["deployment_model"] == model


def test_deployment_model_outside_the_workbook_is_rejected(signed_in):
    response = signed_in.post(
        "/api/scca/assessments", json={**APPLICATION, "deployment_model": "Cloud"}
    )
    assert response.status_code == 422
    assert "deployment_model" in response.json["details"]


def test_recovery_hours_cover_the_necessary_and_other_bands(signed_in):
    draft = create(signed_in)
    url = f"/api/scca/assessments/{draft['id']}"
    saved = signed_in.put(
        url, json={"recovery_values": [{"kind": "business", "mtd": "48", "rto": "24"}]}
    )
    assert saved.status_code == 200, saved.json
    assert (
        signed_in.put(
            url, json={"recovery_values": [{"kind": "business", "mtd": "72"}]}
        ).status_code
        == 200
    )
    assert (
        signed_in.put(
            url, json={"recovery_values": [{"kind": "business", "mtd": "30"}]}
        ).status_code
        == 422
    )


def test_the_assessment_date_can_be_back_dated_within_this_year_only(signed_in):
    from datetime import timedelta

    from app.services.scca.workdays import local_today

    today = local_today()
    bad = signed_in.post(
        "/api/scca/assessments", json={**APPLICATION, "assessment_date": f"{today.year - 1}-12-31"}
    )
    assert bad.status_code == 422
    assert bad.json["details"]["assessment_date"] == (
        f"The assessment date can be earlier this year, but not before 1 Jan {today.year}."
    )
    future = signed_in.post(
        "/api/scca/assessments",
        json={**APPLICATION, "assessment_date": (today + timedelta(days=1)).isoformat()},
    )
    assert future.status_code == 422
    assert "future" in future.json["details"]["assessment_date"]

    first = create(signed_in, assessment_date=f"{today.year}-01-01")
    url = f"/api/scca/assessments/{first['id']}"
    assert (
        signed_in.put(url, json={"assessment_date": f"{today.year - 1}-06-01"}).status_code == 422
    )
    assert signed_in.put(url, json={"assessment_date": today.isoformat()}).status_code == 200


def test_an_interdependency_takes_its_values_from_the_current_final_scca(signed_in):
    from app.models import Application, SccaRecoveryValue

    draft = create(signed_in)
    core = db.session.scalars(
        db.select(Application).where(Application.application_code == "CBS")
    ).one()
    final = give_final(core, category="Very Important")
    final.recovery_values = [
        SccaRecoveryValue(kind="final", rto="6", rpo="LDB", dr_capacity="100%")
    ]
    db.session.commit()

    url = f"/api/scca/assessments/{draft['id']}/interdependencies"
    sent = interdependency(
        "upstream", "Core Banking", criticality_category="Other", rto="72", rpo="LST"
    )
    body = signed_in.put(url, json={"interdependencies": [sent]}).json
    row = body["interdependencies"][0]
    assert (row["criticality_category"], row["rto"], row["rpo"], row["dr_capacity"]) == (
        "Very Important",
        "6",
        "LDB",
        "100",
    )
    assert row["application_code"] == "CBS"
    assert row["source"]["id"] == final.id and row["source"]["ref_no"] == final.ref_no

    # Kept on the row when the application gets a newer final SCCA.
    final.final_category = "Critical"
    db.session.commit()
    again = signed_in.get(f"/api/scca/assessments/{draft['id']}").json["interdependencies"][0]
    assert again["criticality_category"] == "Very Important"
    # Only an application with a final SCCA can be added.
    plain = interdependency("downstream", "Data Warehouse", criticality_category="Important")
    refused = signed_in.put(url, json={"interdependencies": [sent, plain]})
    assert refused.status_code == 422
    assert refused.json["details"] == {
        "interdependencies.1.application_id": "DWH has no final SCCA yet. Only an application "
        "with a final SCCA can be added."
    }
    # One listed before the rule (no final SCCA) stays, with what the assessor entered.
    warehouse = db.session.scalars(
        db.select(Application).where(Application.application_code == "DWH")
    ).one()
    stored = db.session.get(SccaAssessment, draft["id"])
    stored.interdependencies.append(
        SccaInterdependency(
            direction="downstream", seq=1, application_id=warehouse.id, system_name="DWH"
        )
    )
    db.session.commit()
    body = signed_in.put(url, json={"interdependencies": [sent, plain]}).json
    kept = body["interdependencies"][1]
    assert (kept["system_name"], kept["criticality_category"]) == ("Data Warehouse", "Important")
    assert kept["source"] is None
