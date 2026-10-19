import pytest

from app.extensions import db
from app.models import RaAssessment, RaRating
from tests.conftest import ALAN, RINA, sign_in
from tests.ra_seed import SAMPLE, sample_ratings_body, seed_ra_formula
from tests.test_ra_calculator import GROSS_HEAT_MAP, RESIDUAL_HEAT_MAP

ASSESSMENTS = "/api/ra/assessments"


@pytest.fixture
def ra(signed_in):
    """Signed in as Alan, with the RA 2025-r4 formula seeded."""
    seed_ra_formula()
    return signed_in


def create_location(client, name=SAMPLE["location"]["name"], **fields):
    body = {"name": name, "address": SAMPLE["location"]["address"], **fields}
    response = client.post("/api/ra/locations", json=body)
    assert response.status_code == 201, response.json
    return response.json


def create(client, location_id=None, **fields):
    if location_id is None:
        location_id = create_location(client)["id"]
    body = {"location_id": location_id, "period_year": 2025, "assessment_date": "2025-03-10"}
    response = client.post(ASSESSMENTS, json={**body, **fields})
    assert response.status_code == 201, response.json
    return response.json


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
    assert formula["signoff_statement"].startswith("Saya menyatakan")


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


def test_locations_crud(ra):
    location = create_location(ra)
    assert location["assessment_count"] == 0
    duplicate = ra.post("/api/ra/locations", json={"name": "griya cimb niaga 2"})
    assert duplicate.status_code == 422
    assert "name" in duplicate.json["details"]

    other = create_location(ra, name="Graha CIMB Niaga")
    assert [row["name"] for row in ra.get("/api/ra/locations").json["items"]] == [
        "Graha CIMB Niaga",
        "Griya CIMB Niaga 2",
    ]
    assert len(ra.get("/api/ra/locations?q=graha").json["items"]) == 1

    url = f"/api/ra/locations/{other['id']}"
    updated = ra.put(url, json={"is_active": False}).json
    assert updated["is_active"] is False
    assert [r["name"] for r in ra.get("/api/ra/locations?active=true").json["items"]] == [
        "Griya CIMB Niaga 2"
    ]
    assert ra.put(url, json={"name": "Griya CIMB Niaga 2"}).status_code == 422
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
    assessment = create(ra, lic_name="Legiran", lic_phone="081312262739")
    assert assessment["ref_no"] == "RA-2025-0001"
    assert assessment["due_date"] == "2026-03-10"
    assert assessment["lic_name"] == "Legiran"
    assert assessment["ratings"] == []
    assert assessment["summary"]["rated"] == 0
    assert assessment["summary"]["counts"]["residual"]["unrated"] == 33
    assert len(assessment["summary"]["heat_maps"]["gross"]) == 25
    assert assessment["is_complete"] is False
    assert assessment["can_delete"] is True


def test_create_validation(ra):
    location = create_location(ra)
    missing = ra.post(ASSESSMENTS, json={"location_id": location["id"]})
    assert missing.status_code == 422
    assert {"period_year", "assessment_date"} <= set(missing.json["details"])

    unknown = ra.post(
        ASSESSMENTS, json={"location_id": 999, "period_year": 2025, "assessment_date": "2025-01-01"}
    )
    assert "location_id" in unknown.json["details"]

    create(ra, location_id=location["id"])
    again = ra.post(
        ASSESSMENTS,
        json={"location_id": location["id"], "period_year": 2025, "assessment_date": "2025-06-01"},
    )
    assert again.status_code == 422
    assert "period_year" in again.json["details"]

    early = ra.post(
        ASSESSMENTS,
        json={
            "location_id": location["id"],
            "period_year": 2026,
            "assessment_date": "2026-03-01",
            "due_date": "2026-01-01",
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


def test_high_residual_needs_action_plan_before_complete(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    body = sample_ratings_body()
    hacking = next(row for row in body if row["code"] == "H28")
    hacking.update(residual_monetary=4, action_plan=None)
    saved = ra.put(url, json={"ratings": body}).json
    row = next(r for r in saved["ratings"] if r["code"] == "H28")
    assert row["result"]["residual_level"] == "High"
    assert [issue["field"] for issue in row["issues"]] == ["action_plan"]
    assert saved["is_complete"] is False
    assert saved["summary"]["highest_residual_level"] == "High"

    saved = ra.put(url, json={"ratings": [{"code": "H28", "action_plan": "CIM follow-up"}]}).json
    assert saved["is_complete"] is True


def test_ratings_reject_unknown_and_duplicate_codes(ra):
    url = f"{ASSESSMENTS}/{create(ra)['id']}/ratings"
    assert "ratings.H99" in ra.put(url, json={"ratings": [{"code": "H99"}]}).json["details"]
    duplicate = ra.put(url, json={"ratings": [{"code": "H01"}, {"code": "H01"}]})
    assert duplicate.status_code == 422
    assert ra.put(url, json={"ratings": [{"code": "H01", "human": 0}]}).status_code == 422


def test_update_header_and_signoffs(ra):
    url = f"{ASSESSMENTS}/{create(ra)['id']}"
    signoffs = [
        {"role": "prepared_by", "name": "Legiran", "designation": "LIC", "signed_on": "2025-03-12"},
        {"role": "acknowledged_by_bcm", "name": "Bernard Budidharma"},
    ]
    updated = ra.put(
        url,
        json={"licom_name": "Crispina Arumardi", "signoffs": signoffs, "due_date": "2025-12-31"},
    ).json
    assert updated["licom_name"] == "Crispina Arumardi"
    assert updated["due_date"] == "2025-12-31"
    assert {s["role"]: s["name"] for s in updated["signoffs"]} == {
        "prepared_by": "Legiran",
        "acknowledged_by_bcm": "Bernard Budidharma",
    }
    updated = ra.put(url, json={"signoffs": [{"role": "prepared_by", "name": "Legiran S."}]}).json
    assert len(updated["signoffs"]) == 2
    assert ra.put(url, json={"signoffs": [{"role": "boss"}]}).status_code == 422


def test_copy_from_previous_cycle(ra):
    first = create(ra, lic_name="Legiran")
    ra.put(f"{ASSESSMENTS}/{first['id']}/ratings", json={"ratings": sample_ratings_body()})

    second = create(
        ra,
        location_id=first["location"]["id"],
        period_year=2026,
        assessment_date="2026-03-02",
        copy_from_id=first["id"],
    )
    assert second["ref_no"] == "RA-2026-0001"
    assert second["lic_name"] == "Legiran"
    assert len(second["ratings"]) == 33
    assert second["summary"]["highest_residual_level"] == "Medium"
    assert second["signoffs"] == []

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
    assert ra.get(url).json["can_delete"] is False
    assert ra.delete(url).status_code == 403
    location_url = f"/api/ra/locations/{assessment['location']['id']}"
    assert ra.delete(location_url).status_code == 403

    sign_in(ra, RINA, roles=["BCM.Admin"])
    assert ra.delete(url).status_code == 204
    assert db.session.get(RaAssessment, assessment["id"]) is None

    sign_in(ra, ALAN)
    assert ra.delete(location_url).status_code == 204
