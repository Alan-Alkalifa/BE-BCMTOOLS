from datetime import date

import pytest

from app.extensions import db
from app.models import RaAssessment, RaFormulaVersion, RaLocation, RaRating
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import (
    ADDRESS,
    SAMPLE,
    approve_location,
    sample_ratings_body,
    seed_ra_formula,
)
from tests.ra.test_ra_calculator import GROSS_HEAT_MAP, RESIDUAL_HEAT_MAP

ASSESSMENTS = "/api/ra/assessments"
# The location incident team: users from the directory, with their mobile numbers.
LIC = {"email": "budi.santoso@example.co.id", "name": "Budi Santoso"}
LICOM = {"email": "sari.dewi@example.co.id", "name": "Sari Dewi"}
PHONES = {"lic_phone": "0812-1111-2222", "licom_phone": "0813-3333-4444"}


def team(licom=LICOM) -> dict:
    """The team as the app sends it: the LICOM's users.id and both mobile numbers. The LIC is
    the person who makes the RA."""
    return {"licom_user_id": user_id(licom), **PHONES}


@pytest.fixture
def ra(signed_in):
    """Signed in as Alan, with the RA 2025-r4 formula seeded."""
    seed_ra_formula()
    return signed_in


def create_location(client, name=SAMPLE["location"]["name"], **fields):
    body = {**ADDRESS, "name": name, "address": SAMPLE["location"]["address"], **fields}
    response = client.post("/api/ra/locations", json=body)
    assert response.status_code == 201, response.json
    return approve_location(response.json)


def create(client, location_id=None, **fields):
    if location_id is None:
        location_id = create_location(client)["id"]
    body = {"location_id": location_id, "period_year": 2025, "assessment_date": "2025-03-10"}
    if "copy_from_id" not in fields:  # a copy brings the team of the earlier cycle
        body.update(team())
    response = client.post(ASSESSMENTS, json={**body, **fields})
    assert response.status_code == 201, response.json
    return response.json


def final_ra(client, location_id: int, period_year=2024, due="2027-01-01") -> dict:
    """A final RA of the location from an earlier period, still current (renewal not due):
    what an Annual review or a Structural change follows, as in SCCA. Made as it was then: a New
    building can't be dated in an earlier year today."""
    from app.services.ra import assessments as ra_assessments

    today = ra_assessments.local_today
    ra_assessments.local_today = lambda: date(period_year, 12, 31)
    try:
        made = create(
            client, location_id=location_id, period_year=period_year,
            assessment_date=f"{period_year}-03-10",
        )  # fmt: skip
    finally:
        ra_assessments.local_today = today
    row = db.session.get(RaAssessment, made["id"])
    row.status, row.due_date = "approved", date.fromisoformat(due)
    db.session.commit()
    return made


def heat_map_cells(cells):
    return {(c["probability"], c["impact"]): c["hazards"] for c in cells if c["hazards"]}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/ra/formula"),
        ("post", "/api/ra/calculate"),
        ("get", "/api/ra/locations"),
        ("post", "/api/ra/locations"),
        ("get", "/api/ra/locations/1"),
        ("put", "/api/ra/locations/1"),
        ("delete", "/api/ra/locations/1"),
        ("get", ASSESSMENTS),
        ("post", ASSESSMENTS),
        ("get", f"{ASSESSMENTS}/1"),
        ("put", f"{ASSESSMENTS}/1"),
        ("put", f"{ASSESSMENTS}/1/ratings"),
        ("delete", f"{ASSESSMENTS}/1"),
    ],
)
def test_requires_login(client, method, path):
    assert getattr(client, method)(path).status_code == 401


def test_formula(ra):
    formula = ra.get("/api/ra/formula").json
    assert formula["code"] == "2025-r4"
    assert formula["levels"] == ["Low", "Medium", "High"]
    assert [c["code"] for c in formula["categories"]] == ["NAT", "ENV", "SEC", "INF", "ITD", "MAN"]
    assert sum(len(c["hazards"]) for c in formula["categories"]) == 33
    assert formula["categories"][0]["hazards"][2]["short_name"] == "Gempa Bumi"
    assert [g["rating"] for g in formula["guides"]["probability"]] == [5, 4, 3, 2, 1]
    assert formula["guides"]["probability"][0]["label"] == "Almost certain"
    assert len(formula["matrix"]) == 25
    assert formula["matrix"][0] == {"probability": 5, "impact": 1, "level": "Medium"}
    assert len(formula["mitigation_examples"]) == 6
    assert formula["signoff_statement_en"].startswith("I declare")
    assert "signoff_statement" not in formula and "instructions" not in formula


def test_formula_without_active_version(signed_in):
    assert signed_in.get("/api/ra/formula").status_code == 503


def test_calculate_preview(ra):
    body = {"ratings": [sample_ratings_body()[2]]}  # Gempa Bumi
    preview = ra.post("/api/ra/calculate", json=body).json["results"]["H03"]
    assert preview["result"]["gross_level"] == "High"
    assert preview["result"]["residual_level"] == "Medium"
    assert preview["issues"] == []


def test_calculate_rejects_bad_input(ra):
    assert ra.post("/api/ra/calculate", json={"ratings": [{"code": "H99"}]}).status_code == 422
    bad = ra.post("/api/ra/calculate", json={"ratings": [{"code": "H01", "probability": 6}]})
    assert bad.status_code == 422
    # A hazard's free text holds at most 3,000 characters.
    for field in ("mitigation", "action_plan"):
        long = ra.post("/api/ra/calculate", json={"ratings": [{"code": "H01", field: "x" * 3001}]})
        assert long.status_code == 422, field
        fits = ra.post("/api/ra/calculate", json={"ratings": [{"code": "H01", field: "x" * 3000}]})
        assert fits.status_code == 200, field


def test_locations_crud(ra):
    location = create_location(ra)
    assert location["assessment_count"] == 0
    duplicate = ra.post("/api/ra/locations", json={**ADDRESS, "name": "griya cimb niaga 2"})
    assert duplicate.status_code == 422
    assert "name" in duplicate.json["details"]

    other = create_location(ra, name="Graha CIMB Niaga")
    assert [row["name"] for row in ra.get("/api/ra/locations").json["items"]] == [
        "Graha CIMB Niaga",
        "Griya CIMB Niaga 2",
    ]
    assert len(ra.get("/api/ra/locations?q=graha").json["items"]) == 1

    url = f"/api/ra/locations/{other['id']}"
    # Making it inactive waits for someone else's approval (test_ra_approval); approved here.
    requested = ra.put(url, json={"is_active": False}).json
    assert requested["is_active"] is True
    assert requested["approval"]["status"] == "pending"
    assert requested["approval"]["action"] == "deactivate"
    row = db.session.get(RaLocation, other["id"])
    row.is_active, row.approval_status, row.approval_action = False, "approved", None
    db.session.commit()
    updated = ra.get(url).json
    assert updated["is_active"] is False
    assert [r["name"] for r in ra.get("/api/ra/locations?active=true").json["items"]] == [
        "Griya CIMB Niaga 2"
    ]
    assert ra.put(url, json={**ADDRESS, "name": "Griya CIMB Niaga 2"}).status_code == 422
    assert ra.delete(url).status_code == 204
    assert ra.get(url).status_code == 404


def test_location_in_use_cannot_be_deleted(ra):
    assessment = create(ra)
    url = f"/api/ra/locations/{assessment['location']['id']}"
    detail = ra.get(url).json
    assert detail["assessment_count"] == 1
    assert detail["latest_assessment"]["ref_no"] == "RA-2025-0001"
    assert ra.delete(url).status_code == 409


def test_create_assessment_defaults(ra):
    assessment = create(ra, lic_phone="081312262739")
    assert assessment["ref_no"] == "RA-2025-0001"
    assert assessment["due_date"] == "2026-03-10"
    # The LIC is the assessor: Alan, who makes it.
    assert (assessment["lic_name"], assessment["lic_phone"]) == (ALAN["name"], "081312262739")
    assert assessment["lic_user"]["email"] == ALAN["email"]
    assert assessment["created_by"] == ALAN["name"]
    assert assessment["licom_user"]["name"] == "Sari Dewi"
    assert assessment["ratings"] == []
    assert assessment["summary"]["rated"] == 0
    assert assessment["summary"]["counts"]["residual"]["unrated"] == 33
    assert len(assessment["summary"]["heat_maps"]["gross"]) == 25
    assert assessment["is_complete"] is False
    assert assessment["can_delete"] is True


def test_renewal_period_comes_from_the_assessment_configuration(ra):
    version = db.session.scalar(
        db.select(RaFormulaVersion).filter_by(kind="head_office", is_active=True)
    )
    version.renewal_months = 18
    db.session.commit()

    standard = create(ra, assessment_date="2025-03-10")
    assert standard["due_date"] == "2026-09-10"

    location = create_location(ra, name="Renewal config boundary location")
    final_ra(ra, location["id"], period_year=2024, due="2027-01-01")
    body = {
        "location_id": location["id"],
        "period_year": 2025,
        "assessment_date": "2025-03-10",
        "reason": "structural_change",
        "due_date": "2026-09-11",
        **team(),
    }
    late = ra.post(ASSESSMENTS, json=body)
    assert late.json["details"] == {
        "due_date": "Cannot be later than 18 months after the assessment date."
    }
    body["due_date"] = "2026-09-10"
    custom = ra.post(ASSESSMENTS, json=body)
    assert custom.status_code == 201, custom.json
    assert custom.json["due_date"] == "2026-09-10"


def test_create_validation(ra):
    location = create_location(ra)
    missing = ra.post(ASSESSMENTS, json={"location_id": location["id"]})
    assert missing.status_code == 422
    assert {"period_year", "assessment_date"} <= set(missing.json["details"])

    unknown = ra.post(
        ASSESSMENTS, json={"location_id": 999, "period_year": 2025, "assessment_date": "2025-01-01"}
    )
    assert "location_id" in unknown.json["details"]

    first = create(ra, location_id=location["id"])
    again = ra.post(
        ASSESSMENTS,
        json={
            "location_id": location["id"],
            "period_year": 2025,
            "assessment_date": "2025-06-01",
            **team(),
        },
    )
    assert again.status_code == 422
    assert "period_year" in again.json["details"]

    # A Structural change follows a current final RA (as SCCA's System change).
    row = db.session.get(RaAssessment, first["id"])
    row.status, row.due_date = "approved", date(2027, 1, 1)
    db.session.commit()
    early = ra.post(
        ASSESSMENTS,
        json={
            "location_id": location["id"],
            "period_year": 2026,
            "assessment_date": "2026-03-01",
            "reason": "structural_change",
            "due_date": "2026-01-01",
            **team(),
        },
    )
    assert "due_date" in early.json["details"]


def test_sample_ratings_reproduce_the_workbook(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    saved = ra.put(url, json={"ratings": sample_ratings_body()}).json

    assert len(saved["ratings"]) == 33
    quake = next(row for row in saved["ratings"] if row["code"] == "H03")
    assert quake["result"]["gross_level"] == "High"
    assert quake["result"]["residual_level"] == "Medium"
    landslide = next(row for row in saved["ratings"] if row["code"] == "H02")
    assert landslide["probability"] == "N/A"
    assert landslide["result"]["gross_level"] is None

    summary = saved["summary"]
    assert heat_map_cells(summary["heat_maps"]["gross"]) == GROSS_HEAT_MAP
    assert heat_map_cells(summary["heat_maps"]["residual"]) == RESIDUAL_HEAT_MAP
    assert summary["highest_residual_level"] == "Medium"
    assert summary["complete"] is True
    assert saved["is_complete"] is True

    stored = db.session.scalars(db.select(RaRating).filter_by(assessment_id=assessment["id"]))
    landslide_row = next(row for row in stored if row.hazard.code == "H02")
    assert landslide_row.probability == 0

    listed = ra.get(ASSESSMENTS).json["items"][0]
    assert listed["highest_residual_level"] == "Medium"
    assert listed["rated_count"] == listed["hazard_count"] == 33
    assert listed["is_complete"] is True


def test_partial_save_and_issues(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    saved = ra.put(url, json={"ratings": [{"code": "H01", "probability": 3, "monetary": 4}]}).json
    row = saved["ratings"][0]
    assert row["historical"] is None
    assert row["result"]["is_rated"] is False
    assert {"historical", "human"} <= {issue["field"] for issue in row["issues"]}

    # Only the fields sent change.
    saved = ra.put(url, json={"ratings": [{"code": "H01", "mitigation": "Genset"}]}).json
    assert saved["ratings"][0]["probability"] == 3
    assert saved["ratings"][0]["mitigation"] == "Genset"
    assert saved["is_complete"] is False


def test_a_hazard_without_its_existing_mitigation_is_not_rated_yet(ra):
    """Every rating given but no existing mitigation (where the workbook asks for one): the
    hazard isn't counted as rated, on the RA nor in Manage, until the mitigation is written."""
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    body = sample_ratings_body()
    flood = next(row for row in body if row["code"] == "H01")
    # Rated 3 throughout: probability and impact of 2 or more need existing mitigation.
    for name in flood:
        if name not in ("code", "mitigation", "action_plan") and flood[name] is not None:
            flood[name] = 3
    flood["mitigation"] = "  "
    saved = ra.put(url, json={"ratings": body}).json
    row = next(r for r in saved["ratings"] if r["code"] == "H01")
    assert row["result"]["is_rated"] is True  # the numbers are all there
    assert [issue["field"] for issue in row["issues"]] == ["mitigation"]
    assert saved["summary"]["rated"] == 32 and saved["summary"]["complete"] is False
    assert ra.get(ASSESSMENTS).json["items"][0]["rated_count"] == 32

    saved = ra.put(url, json={"ratings": [{"code": "H01", "mitigation": "Pompa air"}]}).json
    assert saved["summary"]["rated"] == 33 and saved["summary"]["complete"] is True
    assert ra.get(ASSESSMENTS).json["items"][0]["rated_count"] == 33


def test_action_plan_is_optional_even_for_a_high_residual_risk(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    body = sample_ratings_body()
    hacking = next(row for row in body if row["code"] == "H28")
    hacking.update(residual_monetary=4, action_plan=None)
    saved = ra.put(url, json={"ratings": body}).json
    row = next(r for r in saved["ratings"] if r["code"] == "H28")
    assert row["result"]["residual_level"] == "High"
    assert row["issues"] == []
    assert saved["is_complete"] is True
    assert saved["summary"]["highest_residual_level"] == "High"


def test_ratings_reject_unknown_and_duplicate_codes(ra):
    url = f"{ASSESSMENTS}/{create(ra)['id']}/ratings"
    assert "ratings.H99" in ra.put(url, json={"ratings": [{"code": "H99"}]}).json["details"]
    duplicate = ra.put(url, json={"ratings": [{"code": "H01"}, {"code": "H01"}]})
    assert duplicate.status_code == 422
    assert ra.put(url, json={"ratings": [{"code": "H01", "human": 0}]}).status_code == 422


def test_a_hazard_has_no_cim_ref_no(ra):
    """The CIM ref. no. is no longer asked for: refused when sent, never returned."""
    url = f"{ASSESSMENTS}/{create(ra)['id']}/ratings"
    sent = ra.put(url, json={"ratings": [{"code": "H01", "cim_ref_no": "CIM-1"}]})
    assert sent.status_code == 422
    saved = ra.put(url, json={"ratings": [{"code": "H01", "action_plan": "Insurance."}]}).json
    hazard = next(row for row in saved["ratings"] if row["code"] == "H01")
    assert hazard["action_plan"] == "Insurance." and "cim_ref_no" not in hazard


def user_id(person) -> int:
    """The users.id of `person` (a BCM User, created if needed)."""
    return make_user(person).id


def test_update_header_and_signers(ra):
    location = create_location(ra)
    final_ra(ra, location["id"])  # a Structural change follows a final RA
    url = f"{ASSESSMENTS}/{create(ra, location_id=location['id'])['id']}"
    rina = user_id(RINA)
    crispina = make_user(
        {"email": "crispina@example.co.id", "name": "Crispina Arumardi"},
        job_title="Head of General Affairs",
        mobile_phone="0811-0000-9999",
    ).id
    body = {
        "licom_user_id": crispina,
        "signoffs": [{"role": "acknowledged_by_bcm", "signer_id": rina}],
        # A structural change renews sooner than a year (like SCCA's System change).
        "reason": "structural_change",
        "due_date": "2025-12-31",
    }
    updated = ra.put(url, json=body).json
    # The LICOM's name comes from the directory; their number stays as typed.
    assert updated["licom_name"] == "Crispina Arumardi"
    assert updated["licom_phone"] == "0813-3333-4444"
    assert updated["licom_user"]["id"] == crispina
    assert updated["due_date"] == "2025-12-31"
    rows = {s["role"]: s for s in updated["signoffs"]}
    # Prepared by follows the LIC (the assessor) and Reviewed by the LICOM; designations are
    # job titles.
    assert rows["prepared_by"]["signer"]["email"] == ALAN["email"]
    assert (rows["reviewed_by"]["name"], rows["reviewed_by"]["designation"]) == (
        "Crispina Arumardi",
        "Head of General Affairs",
    )
    assert rows["acknowledged_by_bcm"]["signer"]["id"] == rina
    assert rows["acknowledged_by_bcm"]["designation"] is None
    assert rows["acknowledged_by_bcm"]["approved_at"] is None

    # A designation can't be typed, nor a followed role picked; a signer can be cleared.
    typed = ra.put(url, json={"signoffs": [{"role": "acknowledged_by_bcm", "designation": "X"}]})
    assert typed.status_code == 422
    followed = ra.put(url, json={"signoffs": [{"role": "reviewed_by", "signer_id": rina}]})
    assert followed.json["details"] == {
        "signoffs.reviewed_by": "Signed by the LICOM: change the LICOM."
    }
    cleared = [{"role": "acknowledged_by_bcm", "signer_id": None}]
    rows = {s["role"]: s for s in ra.put(url, json={"signoffs": cleared}).json["signoffs"]}
    assert (rows["acknowledged_by_bcm"]["signer"], rows["acknowledged_by_bcm"]["designation"]) == (
        None,
        None,
    )
    assert rows["reviewed_by"]["signer"]["id"] == crispina

    assert ra.put(url, json={"signoffs": [{"role": "boss"}]}).status_code == 422
    unknown = ra.put(url, json={"signoffs": [{"role": "acknowledged_by_unit", "signer_id": 999}]})
    assert unknown.json["details"] == {
        "signoffs.acknowledged_by_unit.signer_id": "Choose a BCM Tools user."
    }
    assert ra.put(url, json={"licom_user_id": 999}).json["details"] == {
        "licom_user_id": "Choose a BCM Tools user."
    }


def test_the_lic_is_always_the_assessor(ra):
    """Whoever makes the RA is its LIC; another LIC is refused, on create and on update."""
    location = create_location(ra)
    body = {"location_id": location["id"], "period_year": 2025, "assessment_date": "2025-03-10"}
    other = ra.post(ASSESSMENTS, json={**body, **team(), "lic_user_id": user_id(LIC)})
    assert other.json["details"] == {
        "lic_user_id": "The LIC is the assessor: the person who makes the RA."
    }
    created = ra.post(ASSESSMENTS, json={**body, **team(), "lic_user_id": user_id(ALAN)})
    assert created.status_code == 201, created.json
    url = f"{ASSESSMENTS}/{created.json['id']}"
    moved = ra.put(url, json={"lic_user_id": user_id(LIC)})
    assert moved.json["details"] == {
        "lic_user_id": "The LIC is the assessor: the person who makes the RA."
    }
    assert ra.put(url, json={"lic_user_id": user_id(ALAN)}).status_code == 200


def test_copy_from_previous_cycle(ra):
    first = create(ra)
    ra.put(f"{ASSESSMENTS}/{first['id']}/ratings", json={"ratings": sample_ratings_body()})

    second = create(
        ra,
        location_id=first["location"]["id"],
        period_year=2026,
        assessment_date="2026-03-02",
        copy_from_id=first["id"],
    )
    assert second["ref_no"] == "RA-2026-0001"
    assert (second["lic_name"], second["lic_user"]["email"]) == (ALAN["name"], ALAN["email"])
    assert len(second["ratings"]) == 33
    assert second["summary"]["highest_residual_level"] == "Medium"
    # The team comes along, and with it the two signers who follow it.
    signers = {row["role"]: row["name"] for row in second["signoffs"]}
    assert signers == {"prepared_by": ALAN["name"], "reviewed_by": "Sari Dewi"}

    other = create_location(ra, name="Graha CIMB Niaga")
    wrong = ra.post(
        ASSESSMENTS,
        json={
            "location_id": other["id"],
            "period_year": 2026,
            "assessment_date": "2026-01-01",
            "copy_from_id": first["id"],
        },
    )
    assert "copy_from_id" in wrong.json["details"]

    # Copied by someone else, the RA is theirs: they are its LIC, with their own number.
    make_user(RINA, roles=None, mobile_phone="0815-5555-6666")
    sign_in(ra, RINA, roles=("bcm_user",))
    third = create(
        ra,
        location_id=first["location"]["id"],
        period_year=2027,
        assessment_date="2027-03-02",
        copy_from_id=first["id"],
    )
    assert (third["lic_name"], third["lic_phone"]) == (RINA["name"], "0815-5555-6666")
    assert third["licom_name"] == "Sari Dewi"


def test_list_filters_and_paginates(ra):
    griya = create_location(ra)
    graha = create_location(ra, name="Graha CIMB Niaga")
    first = create(ra, location_id=griya["id"])
    ra.put(f"{ASSESSMENTS}/{first['id']}/ratings", json={"ratings": sample_ratings_body()})
    create(ra, location_id=griya["id"], period_year=2026, assessment_date="2026-02-01")
    create(ra, location_id=graha["id"])

    assert ra.get(ASSESSMENTS).json["total"] == 3
    assert ra.get(f"{ASSESSMENTS}?q=graha").json["total"] == 1
    assert ra.get(f"{ASSESSMENTS}?q=RA-2026").json["total"] == 1
    assert ra.get(f"{ASSESSMENTS}?location_id={griya['id']}").json["total"] == 2
    assert ra.get(f"{ASSESSMENTS}?year=2025").json["total"] == 2
    assert ra.get(f"{ASSESSMENTS}?level=Medium").json["total"] == 1
    page = ra.get(f"{ASSESSMENTS}?per_page=2&page=2").json
    assert (page["page"], page["pages"], len(page["items"])) == (2, 2, 1)


def test_get_missing_assessment(ra):
    assert ra.get(f"{ASSESSMENTS}/999").status_code == 404


def test_delete_permissions(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}"

    sign_in(ra, RINA)
    # Not hers (as SCCA's): she can't open it, nor delete it.
    assert ra.get(url).status_code == 403
    assert ra.delete(url).status_code == 403
    location_url = f"/api/ra/locations/{assessment['location']['id']}"
    assert ra.delete(location_url).status_code == 403

    sign_in(ra, RINA, roles=("bcm_admin",))
    assert ra.delete(url).status_code == 204
    assert db.session.get(RaAssessment, assessment["id"]) is None

    sign_in(ra, ALAN)
    assert ra.delete(location_url).status_code == 204


def test_location_incident_team_is_required(ra):
    location = create_location(ra)
    body = {"location_id": location["id"], "period_year": 2025, "assessment_date": "2025-03-10"}
    missing = ra.post(ASSESSMENTS, json=body)
    assert missing.status_code == 422
    assert set(missing.json["details"]) == {"lic_phone", "licom_user_id", "licom_phone"}
    blank = ra.post(ASSESSMENTS, json={**body, **team(), "licom_phone": "  "})
    assert set(blank.json["details"]) == {"licom_phone"}
    # A typed name is not accepted: the LIC and LICOM are picked from the directory.
    typed = ra.post(ASSESSMENTS, json={**body, **team(), "lic_name": "Budi"})
    assert typed.status_code == 422
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 0

    # The assessor's mobile number fills in the LIC's number left empty.
    make_user(ALAN, roles=None, mobile_phone="0812-9999-0000")
    no_phone = {key: value for key, value in team().items() if key != "lic_phone"}
    filled = ra.post(ASSESSMENTS, json={**body, **no_phone, "period_year": 2024})
    assert filled.status_code == 201, filled.json
    assert filled.json["lic_phone"] == "0812-9999-0000"

    created = create(ra, location_id=location["id"])
    url = f"{ASSESSMENTS}/{created['id']}"
    for field in PHONES:
        cleared = ra.put(url, json={field: ""})
        assert cleared.status_code == 422
        assert field in cleared.json["details"]
    for field in ("lic_user_id", "licom_user_id"):
        assert ra.put(url, json={field: None}).status_code == 422

    # The mobile numbers are phone numbers, never text (unlike the call tree's).
    for value, message in (
        (
            "Sesuai dokumen BCP",
            "Use digits only, e.g. 0813 1226 2739. Spaces, + ( ) and - are allowed.",
        ),
        ("-", "A phone number has 8 to 15 digits, e.g. 0813 1226 2739."),
        ("0812", "A phone number has 8 to 15 digits, e.g. 0813 1226 2739."),
    ):
        refused = ra.put(url, json={"licom_phone": value})
        assert refused.json["details"] == {"licom_phone": message}, value
    for value in ("0813 1226 2739", "+62 813-1226-2739", "(021) 520 0110", "081312262739"):
        assert ra.put(url, json={"lic_phone": value}).json["lic_phone"] == value
    assert ra.put(url, json=PHONES).status_code == 200
    # A profile mobile that isn't a number ("-") isn't taken: the LIC mobile is asked for.
    make_user(ALAN, roles=None, mobile_phone="-")
    asked = ra.post(ASSESSMENTS, json={**body, **no_phone, "period_year": 2023,
                                       "assessment_date": "2025-03-10"})  # fmt: skip
    assert asked.status_code == 422 and set(asked.json["details"]) == {"lic_phone"}

    # Copying from an earlier cycle brings the team along.
    copied = create(
        ra,
        location_id=location["id"],
        period_year=2026,
        assessment_date="2026-03-10",
        copy_from_id=created["id"],
    )
    assert {field: copied[field] for field in PHONES} == PHONES
    assert (copied["lic_name"], copied["licom_name"]) == (ALAN["name"], "Sari Dewi")


def test_map_settings(ra):
    settings = ra.get("/api/ra/map-settings").json
    assert settings["tile_url"].endswith("{z}/{x}/{y}.png")
    assert "OpenStreetMap" in settings["attribution"]
    assert settings["max_zoom"] == 19


def test_location_pin(ra):
    location = create_location(ra, latitude=-6.271633, longitude=106.719358)
    assert (location["latitude"], location["longitude"]) == (-6.271633, 106.719358)
    url = f"/api/ra/locations/{location['id']}"

    # Moved: both coordinates change together, rounded to six decimals.
    moved = ra.put(url, json={"latitude": -6.2716334, "longitude": 106.7193588}).json
    assert (moved["latitude"], moved["longitude"]) == (-6.271633, 106.719359)
    assessment = create(ra, location_id=location["id"])
    assert assessment["location"]["latitude"] == -6.271633
    listed = ra.get("/api/ra/locations").json["items"][0]
    assert (listed["latitude"], listed["longitude"]) == (-6.271633, 106.719359)

    one = ra.put(url, json={"latitude": -6.3})
    assert one.json["details"] == {"latitude": "Send latitude and longitude together."}
    half = ra.put(url, json={"latitude": -6.3, "longitude": None})
    assert half.json["details"] == {"longitude": "Set both latitude and longitude, or neither."}
    out_of_range = ra.put(url, json={"latitude": -95, "longitude": 106.7})
    assert out_of_range.status_code == 422
    assert "latitude" in out_of_range.json["details"]
    created = ra.post("/api/ra/locations", json={**ADDRESS, "name": "Half", "longitude": 106.7})
    assert created.json["details"] == {"latitude": "Set both latitude and longitude, or neither."}

    cleared = ra.put(url, json={"latitude": None, "longitude": None}).json
    assert (cleared["latitude"], cleared["longitude"]) == (None, None)


@pytest.mark.date_rule
def test_the_assessment_date_is_from_1_january_to_today_for_every_reason(ra, monkeypatch):
    """BCM's rule (Dec 2026), RA and RA Branch: no future date and nothing before 1 January of
    this year (WIB), whatever the reason; the period stays the year of the date."""
    from app.services.ra import signoff as ra_signoff

    monkeypatch.setattr(ra_signoff, "local_today", lambda: date(2026, 11, 6))
    message = "Pick a date from 1 January 2026 to today."
    location = create_location(ra, name="Menara Baru")
    body = {"location_id": location["id"], **team(), "period_year": 2026}
    for refused in ("2025-12-31", "2026-11-07"):
        answer = ra.post(ASSESSMENTS, json={**body, "assessment_date": refused})
        assert answer.status_code == 422 and answer.json["details"] == {"assessment_date": message}
    made = ra.post(ASSESSMENTS, json={**body, "assessment_date": "2026-11-06"})
    assert made.status_code == 201, made.json
    assert made.json["assessment_date_problem"] is None
    url = f"{ASSESSMENTS}/{made.json['id']}"
    assert ra.put(url, json={"assessment_date": "2026-01-01"}).status_code == 200
    moved = ra.put(url, json={"assessment_date": "2027-01-02"})
    assert moved.json["details"] == {"assessment_date": message}

    # An Annual review too.
    renewed = create_location(ra, name="Wisma Lama")
    with monkeypatch.context() as earlier:  # its final RA, made in 2024
        earlier.setattr(ra_signoff, "assessment_date_problem", lambda value, today=None: None)
        final_ra(ra, renewed["id"], period_year=2024)
    annual = {
        "location_id": renewed["id"],
        **team(),
        "period_year": 2025,
        "reason": "annual_review",
    }
    early = ra.post(ASSESSMENTS, json={**annual, "assessment_date": "2025-05-01"})
    assert early.json["details"] == {"assessment_date": message}


@pytest.mark.date_rule
def test_a_draft_dated_outside_the_range_shows_why_and_cannot_be_submitted(ra, monkeypatch):
    """A draft kept from before the rule can still be saved as it is; the date shows the error
    and submitting asks for it to be fixed."""
    from app.services.ra import signoff as ra_signoff

    monkeypatch.setattr(ra_signoff, "local_today", lambda: date(2026, 11, 6))
    assessment = create(ra, period_year=2026, assessment_date="2026-03-10")
    row = db.session.get(RaAssessment, assessment["id"])
    row.assessment_date = date(2025, 12, 31)
    db.session.commit()
    url = f"{ASSESSMENTS}/{assessment['id']}"
    opened = ra.get(url).json
    assert opened["assessment_date_problem"] == "Pick a date from 1 January 2026 to today."
    assert ra.put(url, json={"lic_phone": "0812-9999-0000"}).status_code == 200
    submitted = ra.post(f"{url}/submit")
    assert submitted.status_code == 422
    assert submitted.json["details"]["assessment_date"] == (
        "Pick a date from 1 January 2026 to today."
    )
