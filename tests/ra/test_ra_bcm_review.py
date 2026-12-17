"""BCM's review of RA HO (Dec 2026), for RA and RA Branch: the LICOM is never the assessor and
only the assessor picks them; an emergency contact stays linked to its nearby place only while it
is the place's own; occupants no longer keep disabled or pregnant employees; a division has a
directorate; a rejected RA is Need revision, rejected at its step."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import RaAssessment, RaEmergencyPlace, RaLocation
from tests.conftest import ALAN, RINA
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, LICOM, create, create_location, team, user_id
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft, publish
from tests.ra.test_ra_signoff import act, as_user, assign, complete_assessment, ho_signers

LICOM_MESSAGE = "The LICOM must be someone other than the assessor."


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


# --- the LICOM ------------------------------------------------------------------------------


def test_the_assessor_cannot_be_the_licom(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    refused = ra.put(url, json={"licom_user_id": user_id(ALAN)})
    assert refused.status_code == 422
    assert refused.json["details"] == {"licom_user_id": LICOM_MESSAGE}
    made = ra.post(
        ASSESSMENTS,
        json={
            "location_id": create_location(ra, name="Wisma")["id"],
            "period_year": 2025,
            "assessment_date": "2025-03-10",
            **team(licom=ALAN),
        },
    )
    assert made.json["details"] == {"licom_user_id": LICOM_MESSAGE}


def test_a_draft_with_the_assessor_as_licom_shows_it_and_cannot_be_submitted(ra):
    """A draft from before the rule: the error on the LICOM field and on the LICOM step."""
    assessment = complete_assessment(ra)
    assign(ra, assessment, {**ho_signers(), "reviewed_by": user_id(RINA)})
    row = db.session.get(RaAssessment, assessment["id"])
    row.licom_user_id = row.created_by_id
    db.session.commit()
    opened = ra.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert opened["licom_problem"] == LICOM_MESSAGE
    submitted = act(ra, assessment, "submit")
    assert submitted.status_code == 422
    assert submitted.json["details"]["licom_user_id"] == LICOM_MESSAGE
    assert submitted.json["details"]["signoffs.reviewed_by"] == LICOM_MESSAGE


def test_a_licom_step_picked_on_sign_off_never_takes_the_assessor(ra, monkeypatch):
    """When RA configuration lets the assessor pick the LICOM step's signer (chosen), the
    assessor is refused there too."""
    from dataclasses import replace

    from app.services.ra import signoff

    original = signoff.steps_of

    def chosen(assessment):
        return [
            replace(step, signer_mode="chosen") if step.code == "reviewed_by" else step
            for step in original(assessment)
        ]

    monkeypatch.setattr(signoff, "steps_of", chosen)
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    mine = [{"role": "reviewed_by", "signer_id": user_id(ALAN)}]
    refused = ra.put(url, json={"signoffs": mine})
    assert refused.json["details"] == {"signoffs.reviewed_by.signer_id": LICOM_MESSAGE}
    other = [{"role": "reviewed_by", "signer_id": user_id(RINA)}]
    picked = ra.put(url, json={"signoffs": other})
    assert picked.status_code == 200
    # The step and Details are one person: the LICOM on Details is now Rina.
    assert picked.json["licom_user"]["id"] == user_id(RINA)
    # Only the assessor picks it: the LICOM can't change it through the sign-off steps either.
    licom = as_user(ra, RINA)
    back = [{"role": "reviewed_by", "signer_id": user_id(LICOM)}]
    refused_licom = licom.put(url, json={"signoffs": back})
    assert refused_licom.status_code == 403
    assert "Only the assessor can change the LICOM." in refused_licom.get_data(as_text=True)
    # Sent unchanged (the screen sends every step), it is not a change.
    assert licom.put(url, json={"signoffs": other}).status_code == 200


def test_only_the_assessor_changes_the_licom_the_licom_edits_their_own_mobile(ra):
    assessment = create(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    licom = as_user(ra, LICOM)
    refused = licom.put(url, json={"licom_user_id": user_id(RINA)})
    assert refused.status_code == 403
    assert "Only the assessor can change the LICOM." in refused.get_data(as_text=True)
    own = licom.put(url, json={"licom_phone": "0813-9999-0000"})
    assert own.status_code == 200, own.json
    assert own.json["licom_phone"] == "0813-9999-0000"
    assert own.json["is_assessor"] is False
    alan = as_user(ra, ALAN)
    assert alan.get(url).json["is_assessor"] is True
    assert alan.put(url, json={"licom_user_id": user_id(RINA)}).status_code == 200


# --- emergency contacts and nearby places -----------------------------------------------------


def _place() -> RaEmergencyPlace:
    place = RaEmergencyPlace(
        osm_ref="osm:node/42",
        category="hospital",
        src_name="RS Pondok Indah",
        src_address="Jl. Metro Duta Kav. UE, Jakarta Selatan",
        src_phone=None,
        latitude=-6.28,
        longitude=106.78,
        first_seen_at=datetime(2026, 1, 1),
    )
    db.session.add(place)
    db.session.commit()
    return place


def _contacts(client, location_id: int, **hospital) -> dict:
    body = {
        "kind": "hospital",
        "name": "RS Pondok Indah",
        "address": "Jl. Metro Duta Kav. UE, Jakarta Selatan",
        "osm_ref": "osm:node/42",
        "phone": "021 000",
        **hospital,
    }
    answer = client.put(f"/api/ra/locations/{location_id}/contacts", json={"contacts": [body]})
    assert answer.status_code == 200, answer.json
    return answer.json["contacts"][0]


def test_a_contact_stays_linked_only_while_it_is_the_places_own(ra):
    _place()
    location = create_location(ra)["id"]
    # Taken from the place, with spaces and case of its own: still the place.
    linked = _contacts(ra, location, name="  rs  pondok INDAH ")
    assert linked["osm_ref"] == "osm:node/42"
    # A phone number added keeps the link.
    assert _contacts(ra, location, phone="021 765 7525")["osm_ref"] == "osm:node/42"
    # The name changed: the user's own contact, the place no longer counts as used.
    renamed = _contacts(ra, location, name="RS Pondok Indah (IGD)")
    assert renamed["osm_ref"] is None
    stored = db.session.get(RaLocation, location).contacts[0]
    assert stored.osm_ref is None
    # Changing it back doesn't relink: it is added again from Nearby places.
    back = ra.put(
        f"/api/ra/locations/{location}/contacts",
        json={"contacts": [{"kind": "hospital", "name": "RS Pondok Indah",
                            "address": "Jl. Metro Duta Kav. UE, Jakarta Selatan",
                            "phone": "021 000"}]},
    )  # fmt: skip
    assert back.json["contacts"][0]["osm_ref"] is None


def test_a_contact_whose_address_changed_is_unlinked(ra):
    _place()
    location = create_location(ra)["id"]
    moved = _contacts(ra, location, address="Jl. Sudirman 1, Jakarta Pusat")
    assert moved["osm_ref"] is None


# --- occupants and divisions -----------------------------------------------------------------


def _division(client, kind="head_office", **fields) -> dict:
    admin = as_user(client, ALAN, BCM_ADMIN)
    version = draft(admin, kind)
    rows = f"{VERSIONS}/{version['code']}/divisions?kind={kind}"
    body = {"name": "BCM", "directorate": "Risk Management", "mtd": "0-4 hours",
            "critical_rating": "Critical", **fields}  # fmt: skip
    created = admin.post(rows, json=body)
    assert created.status_code == 201, created.json
    return {"version": version, "division": created.json}


def test_occupants_no_longer_keep_disabled_or_pregnant_employees(ra):
    location = create_location(ra)["id"]
    unit = {"unit_name": "Legacy unit", "mtd": "4 hours", "employee_count": 10}
    # A frontend deployed before still sends them: accepted, never stored or answered.
    saved = ra.put(
        f"/api/ra/locations/{location}/occupants",
        json={"occupants": [{**unit, "disabled_count": 20, "pregnant_count": 1,
                             "pregnant_due_dates": "Mar 2026"}]},
    )  # fmt: skip
    assert saved.status_code == 200, saved.json
    answered = saved.json["occupants"][0]
    assert not {"disabled_count", "pregnant_count", "pregnant_due_dates"} & set(answered)
    stored = db.session.get(RaLocation, location).occupants[0]
    assert (stored.disabled_count, stored.pregnant_count, stored.pregnant_due_dates) == (
        None,
        None,
        None,
    )
    summary = ra.get(f"/api/ra/locations/{location}").json["occupant_summary"]
    assert "disabled" not in summary and "pregnant" not in summary


def test_a_division_has_a_directorate_its_units_take(ra):
    made = _division(ra)
    admin = as_user(ra, ALAN, BCM_ADMIN)
    assert made["division"]["directorate"] == "Risk Management"
    publish(admin, made["version"])
    listed = ra.get("/api/ra/divisions").json["items"]
    assert [(row["name"], row["directorate"]) for row in listed] == [("BCM", "Risk Management")]

    location = create_location(ra)["id"]
    url = f"/api/ra/locations/{location}/occupants"
    picked = {"division_id": made["division"]["id"], "directorate": "Typed by hand"}
    unit = ra.put(url, json={"occupants": [picked]}).json["occupants"][0]
    assert unit["directorate"] == "Risk Management"
    # A unit saved before keeps its stored directorate until the division is chosen again.
    row = db.session.get(RaLocation, location).occupants[0]
    row.directorate = "Operations"
    db.session.commit()
    kept = ra.put(url, json={"occupants": [{**picked, "directorate": "Operations"}]}).json
    assert kept["occupants"][0]["directorate"] == "Operations"
    again = ra.put(url, json={"occupants": [{**picked, "directorate": "Risk Management"}]}).json
    assert again["occupants"][0]["directorate"] == "Risk Management"


def test_a_division_without_a_directorate_needs_one_and_stops_publishing(ra):
    made = _division(ra, directorate=None)
    admin = as_user(ra, ALAN, BCM_ADMIN)
    version, division = made["version"], made["division"]
    assert division["directorate"] is None
    url = f"{VERSIONS}/{version['code']}"
    refused = admin.post(f"{url}/request-publish?kind=head_office")
    assert refused.status_code == 422
    assert refused.json["details"]["version"] == "Choose the directorate of these divisions: BCM."
    one = f"{url}/divisions/{division['id']}?kind=head_office"
    edited = admin.patch(one, json={"mtd": "4-12 hours"})
    assert edited.json["details"] == {"directorate": "Choose the directorate."}
    fixed = admin.patch(one, json={"mtd": "4-12 hours", "directorate": "Risk Management"})
    assert fixed.status_code == 200 and fixed.json["directorate"] == "Risk Management"
    changes = admin.get(f"{url}/diff?kind=head_office").json["changes"]
    assert ("Divisions", "BCM", "Directorate") in {
        (row["part"], row["item"], row["field"]) for row in changes
    }
    publish(admin, version)


# --- Manage: Need revision ---------------------------------------------------------------------


def test_a_rejected_ra_is_need_revision_rejected_at_its_step(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    other = create(ra, location_id=create_location(ra, name="Wisma Lain")["id"])
    act(ra, assessment, "submit")
    act(ra, assessment, "approve")  # Alan prepared it
    rina = as_user(ra, RINA)
    act(rina, assessment, "return", comment="Floor wardens are out of date.")
    alan = as_user(ra, ALAN)

    def listed(state, status="draft"):
        # Manage sends status=draft (every draft, as the deployed screen) and the Status filter.
        query = {"mine": 1, "status": status, "state": state}
        rows = alan.get(ASSESSMENTS, query_string=query).json["items"]
        return {row["id"]: row for row in rows}

    rejected = listed("need_revision")
    assert list(rejected) == [assessment["id"]]
    row = rejected[assessment["id"]]
    assert row["revision_state"] == "need_revision"
    step = row["next_step"]
    assert step.startswith("Rejected at ") and step.endswith(": fix and resubmit")
    # The Status filter's Draft is the drafts never rejected; status=draft alone keeps them all.
    assert list(listed("draft")) == [other["id"]]
    assert set(listed(None)) == {assessment["id"], other["id"]}
    assert list(listed(None, status="need_revision")) == [assessment["id"]]
    alan.put(f"{ASSESSMENTS}/{assessment['id']}", json={"lic_phone": "0812-5555-6666"})
    assert list(listed("in_revision")) == [assessment["id"]]
    assert listed("need_revision") == {}
    export = alan.get(f"{ASSESSMENTS}/export.xlsx", query_string={"mine": 1})
    assert export.status_code == 200


# --- the same rules on RA Branch ----------------------------------------------------------------


def test_a_branch_division_has_a_directorate_its_units_take(ra):
    from tests.ra.test_ra_branch import create_branch

    made = _division(ra, "branch")
    admin = as_user(ra, ALAN, BCM_ADMIN)
    assert made["division"]["directorate"] == "Risk Management"
    publish(admin, made["version"])
    listed = ra.get("/api/ra/divisions?kind=branch").json["items"]
    assert [(row["name"], row["directorate"]) for row in listed] == [("BCM", "Risk Management")]
    # RA's divisions are its own: the branch division is not offered to head offices.
    assert ra.get("/api/ra/divisions").json["items"] == [] or all(
        row["name"] != "BCM" for row in ra.get("/api/ra/divisions").json["items"]
    )

    branch = create_branch(ra)["id"]
    url = f"/api/ra/locations/{branch}/occupants"
    picked = {"division_id": made["division"]["id"], "directorate": "Typed by hand"}
    unit = ra.put(url, json={"occupants": [picked]})
    assert unit.status_code == 200, unit.json
    assert unit.json["occupants"][0]["directorate"] == "Risk Management"


def test_a_branch_division_without_a_directorate_needs_one_and_stops_publishing(ra):
    made = _division(ra, "branch", directorate=None)
    admin = as_user(ra, ALAN, BCM_ADMIN)
    version, division = made["version"], made["division"]
    url = f"{VERSIONS}/{version['code']}"
    refused = admin.post(f"{url}/request-publish?kind=branch")
    assert refused.status_code == 422
    assert refused.json["details"]["version"] == "Choose the directorate of these divisions: BCM."
    one = f"{url}/divisions/{division['id']}?kind=branch"
    edited = admin.patch(one, json={"mtd": "4-12 hours"})
    assert edited.json["details"] == {"directorate": "Choose the directorate."}
    fixed = admin.patch(one, json={"mtd": "4-12 hours", "directorate": "Risk Management"})
    assert fixed.status_code == 200 and fixed.json["directorate"] == "Risk Management"
    publish(admin, version)
