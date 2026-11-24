"""Four-eyes approval of buildings (a new one, and making one inactive), like publishing an
RA configuration version: someone else with sites.approve approves or rejects. The
Administrator and BCM admin (ra.manage) may also decide on their own requests."""

import pytest

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaFormulaVersion
from app.services.ra import texts
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, team, user_id
from tests.ra.test_ra_signoff import (
    BUDI,
    DEWI,
    act,
    as_user,
    assign,
    complete_assessment,
    ho_signers,
)

LOCATIONS = "/api/ra/locations"


@pytest.fixture
def ra(signed_in):
    """Alan is a BCM user: he adds buildings, someone else approves them."""
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_user",))
    return signed_in


def as_rina(client, roles=("bcm_management",)):
    sign_in(client, RINA, roles=roles)
    return client


def test_a_new_building_waits_for_someone_elses_approval(ra):
    created = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"})
    assert created.status_code == 201
    building = created.json
    url = f"{LOCATIONS}/{building['id']}"
    assert building["approval"] == {
        **building["approval"],
        "status": "pending",
        "action": "register",
        "requested_by": ALAN["name"],
    }
    assert building["approval_can"] == {
        "approve": False,
        "reject": False,
        "withdraw": False,
        "resubmit": False,
        "own": True,
    }
    assert ra.post(f"{url}/approve", json={}).status_code == 403  # Alan asked for it
    listed = ra.get(f"{LOCATIONS}?kind=all&approval=pending&page=1").json
    assert [row["name"] for row in listed["items"]] == ["Menara Sentraya"]
    assert ra.get(f"{LOCATIONS}?approval=maybe").status_code == 422

    # Its RA can be drafted and rated; submitted now, the building approver signs it too.
    assessment = complete_assessment(ra, location_id=building["id"])
    assert assessment["location_approved"] is True
    assert assessment["building_pending"] is True
    assert assessment["signoff_step_codes"][0] == "building_approval"
    assign(ra, assessment, ho_signers())

    # A BCM user can't approve; BCM management (Rina) can.
    assert as_rina(ra, ("bcm_user",)).post(f"{url}/approve", json={}).status_code == 403
    rina = as_rina(ra)
    assert rina.get(url).json["approval_can"]["approve"] is True
    # The register carries it, so Rina can approve from the Buildings list.
    row = rina.get(f"{LOCATIONS}?kind=all&approval=pending&page=1").json["items"][0]
    assert row["approval_can"] == {**row["approval_can"], "approve": True, "own": False}
    approved = rina.post(f"{url}/approve", json={"note": "Checked the address."}).json
    assert approved["approval"] == {
        **approved["approval"],
        "status": "approved",
        "action": None,
        "decided_by": RINA["name"],
        "note": "Checked the address.",
    }
    assert rina.post(f"{url}/approve", json={}).status_code == 409

    sign_in(ra, ALAN, roles=("bcm_user",))
    assert act(ra, assessment, "submit").status_code == 200
    events = [row.event for row in AuditEvent.query.order_by(AuditEvent.id)]
    assert "ra.building_approval_requested" in events and "ra.building_approved" in events


def test_a_rejected_building_is_fixed_and_submitted_again(ra):
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    url = f"{LOCATIONS}/{building['id']}"
    rina = as_rina(ra)
    assert rina.post(f"{url}/reject", json={"note": ""}).status_code == 422
    rejected = rina.post(f"{url}/reject", json={"note": "Add the full address."}).json
    assert rejected["approval"]["status"] == "rejected"
    assert rejected["approval"]["note"] == "Add the full address."

    sign_in(ra, ALAN, roles=("bcm_user",))
    assert ra.get(url).json["approval_can"]["resubmit"] is True
    ra.put(url, json={"address": "Jl. Jend. Sudirman Kav. 25, Jakarta"})
    again = ra.post(f"{url}/resubmit").json
    assert again["approval"] == {**again["approval"], "status": "pending", "note": None}
    assert ra.post(f"{url}/resubmit").status_code == 409


def test_waiting_and_rejected_buildings_count_as_inactive(ra):
    """The register's Active filter keeps the buildings in service; Inactive lists the
    inactive ones with the new ones waiting for approval and the rejected ones. A
    deactivation waiting still counts as active."""
    waiting = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    rejected = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Ditolak"}).json
    approved = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    leaving = ra.post(LOCATIONS, json={**ADDRESS, "name": "Wisma Lama"}).json
    rina = as_rina(ra)
    rina.post(f"{LOCATIONS}/{rejected['id']}/reject", json={"note": "Duplicate."})
    rina.post(f"{LOCATIONS}/{approved['id']}/approve", json={})
    rina.post(f"{LOCATIONS}/{leaving['id']}/approve", json={})
    sign_in(ra, ALAN, roles=("bcm_user",))
    assert ra.put(f"{LOCATIONS}/{leaving['id']}", json={"is_active": False}).status_code == 200

    def names(query):
        response = ra.get(f"{LOCATIONS}?kind=all&page=1&{query}")
        assert response.status_code == 200, response.json
        return {row["name"]: row["in_service"] for row in response.json["items"]}

    assert names("in_service=true") == {"Menara Sentraya": True, "Wisma Lama": True}
    assert names("in_service=false") == {"Menara Baru": False, "Menara Ditolak": False}
    assert ra.get(f"{LOCATIONS}/{waiting['id']}").json["in_service"] is False
    # The pickers still see the building's own switch: a new building's RA can be drafted.
    picked = {row["name"] for row in ra.get(f"{LOCATIONS}?kind=all&active=true").json["items"]}
    assert picked == {"Menara Baru", "Menara Ditolak", "Menara Sentraya", "Wisma Lama"}


def test_making_a_building_inactive_waits_for_approval(ra):
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    url = f"{LOCATIONS}/{building['id']}"
    as_rina(ra).post(f"{url}/approve", json={})

    # Alan asks; the building stays active until Rina approves.
    sign_in(ra, ALAN, roles=("bcm_user",))
    requested = ra.put(url, json={"is_active": False, "region": "Jakarta"}).json
    assert requested["is_active"] is True and requested["region"] == "Jakarta"
    assert requested["approval"]["status"] == "pending"
    assert requested["approval"]["action"] == "deactivate"
    assert requested["approval_can"]["withdraw"] is True
    # Withdrawn by Alan, then asked again.
    withdrawn = ra.post(f"{url}/withdraw").json
    assert withdrawn["approval"] == {**withdrawn["approval"], "status": "approved", "action": None}
    assert ra.post(f"{url}/withdraw").status_code == 409
    ra.put(url, json={"is_active": False})

    rina = as_rina(ra)
    rejected = rina.post(f"{url}/reject", json={"note": "Still used by Treasury."}).json
    assert rejected["is_active"] is True
    assert rejected["approval"] == {**rejected["approval"], "status": "approved", "action": None}

    sign_in(ra, ALAN, roles=("bcm_user",))
    ra.put(url, json={"is_active": False})
    approved = as_rina(ra).post(f"{url}/approve", json={}).json
    assert approved["is_active"] is False
    assert approved["approval"]["status"] == "approved"
    # Making it active again needs no approval.
    sign_in(ra, ALAN, roles=("bcm_user",))
    assert ra.put(url, json={"is_active": True}).json["is_active"] is True


@pytest.mark.parametrize("role", ["bcm_admin", "administrator"])
def test_bcm_admin_and_administrator_approve_their_own_building(ra, role):
    sign_in(ra, ALAN, roles=(role,))
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    assert building["approval_can"] == {**building["approval_can"], "approve": True, "own": False}
    url = f"{LOCATIONS}/{building['id']}"
    approved = ra.post(f"{url}/approve", json={}).json
    assert approved["approval"] == {
        **approved["approval"],
        "status": "approved",
        "requested_by": ALAN["name"],
        "decided_by": ALAN["name"],
    }
    # Making it inactive too.
    ra.put(url, json={"is_active": False})
    assert ra.post(f"{url}/approve", json={}).json["is_active"] is False


def test_an_inactive_or_rejected_building_gets_no_new_assessment(ra):
    """An inactive or rejected building can't have an RA made (New assessment's picker leaves
    it out); a new building waiting for approval can."""
    waiting = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    rejected = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Ditolak"}).json
    leaving = ra.post(LOCATIONS, json={**ADDRESS, "name": "Wisma Lama"}).json
    rina = as_rina(ra)
    rina.post(f"{LOCATIONS}/{rejected['id']}/reject", json={"note": "Duplicate."})
    rina.post(f"{LOCATIONS}/{leaving['id']}/approve", json={})
    sign_in(ra, ALAN, roles=("bcm_user",))
    ra.put(f"{LOCATIONS}/{leaving['id']}", json={"is_active": False})
    as_rina(ra).post(f"{LOCATIONS}/{leaving['id']}/approve", json={})

    sign_in(ra, ALAN, roles=("bcm_user",))
    rows = ra.get(f"{LOCATIONS}?kind=head_office").json["items"]
    assert {row["name"]: row["assessable"] for row in rows} == {
        "Menara Baru": True,
        "Menara Ditolak": False,
        "Wisma Lama": False,
    }
    picker = ra.get(f"{LOCATIONS}?kind=head_office&assessable=true").json["items"]
    assert [row["name"] for row in picker] == ["Menara Baru"]

    for building, state in ((rejected, "rejected"), (leaving, "inactive")):
        refused = ra.post(
            ASSESSMENTS,
            json={
                "location_id": building["id"],
                "period_year": 2025,
                "assessment_date": "2025-03-10",
                **team(),
            },
        )
        assert refused.status_code == 422
        assert refused.json["details"]["location_id"] == (
            f"This building is {state}, so no assessment can be made for it."
        )
    assert complete_assessment(ra, location_id=waiting["id"])["status"] == "draft"


def test_a_waiting_building_adds_the_building_approver(ra):
    """Submitted while its building is new and waiting for approval, an RA is signed by the
    building approver too, first, even once the building is approved."""
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    assessment = complete_assessment(ra, location_id=building["id"])
    assign(ra, assessment, ho_signers())

    refused = act(ra, assessment, "submit")
    assert refused.status_code == 422
    assert refused.json["details"] == {"signoffs.building_approval": "Choose who signs this step."}

    approver = user_id(RINA)
    assign(ra, assessment, {**ho_signers(), "building_approval": approver})
    assert act(ra, assessment, "submit").status_code == 200
    url = f"{LOCATIONS}/{building['id']}"
    as_rina(ra).post(f"{url}/approve", json={})
    sign_in(ra, ALAN, roles=("bcm_user",))
    submitted = ra.get(f"/api/ra/assessments/{assessment['id']}").json
    assert submitted["building_pending"] is True
    assert submitted["signoff_step_codes"] == [
        "building_approval",
        "prepared_by",
        "acknowledged_by_unit",
        "reviewed_by",
        "acknowledged_by_bcm",
    ]
    assert submitted["current_signoff_role"] == "building_approval"
    # The building approver signs first, then the others in order.
    assert act(as_user(ra, RINA), assessment, "approve").status_code == 200
    after = ra.get(f"/api/ra/assessments/{assessment['id']}").json
    assert after["current_signoff_role"] == "prepared_by"


def test_the_building_approvers_signature_approves_the_building(ra):
    """Signing the RA's building approver step approves the new building too: it becomes
    approved and active, with who signed as its decider."""
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    assert (building["approval"]["status"], building["in_service"]) == ("pending", False)
    assessment = complete_assessment(ra, location_id=building["id"])
    assign(ra, assessment, {**ho_signers(), "building_approval": user_id(RINA)})
    assert act(ra, assessment, "submit").status_code == 200
    assert act(as_user(ra, RINA), assessment, "approve").status_code == 200

    approved = ra.get(f"{LOCATIONS}/{building['id']}").json
    assert approved["approval"]["status"] == "approved"
    assert approved["approval"]["decided_by"] == RINA["name"]
    assert approved["approval"]["note"].endswith(": Building approved by BCM Administrator.")
    assert (approved["is_active"], approved["in_service"]) == (True, True)
    event = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "ra.building_approved")
    ).one()
    assert event.detail["assessment_id"] == assessment["id"]
    # The RA goes on with the other signers; the step still applies (kept from Submit).
    after = ra.get(f"/api/ra/assessments/{assessment['id']}").json
    assert (after["building_pending"], after["current_signoff_role"]) == (True, "prepared_by")


def test_an_ra_submitted_before_the_move_still_gets_the_building_approver(ra):
    """An RA submitted while the building approver signed last (waiting at a later step) still
    gets that signature: the next step is always the first one that hasn't approved yet."""
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    assessment = complete_assessment(ra, location_id=building["id"])
    assign(ra, assessment, {**ho_signers(), "building_approval": user_id(RINA)})
    assert act(ra, assessment, "submit").status_code == 200
    row = db.session.get(RaAssessment, assessment["id"])
    row.current_signoff_role = "prepared_by"  # the old order: the building approver last
    db.session.commit()
    assert act(as_user(ra, ALAN), assessment, "approve").status_code == 200
    waiting = ra.get(f"/api/ra/assessments/{assessment['id']}").json
    assert waiting["current_signoff_role"] == "building_approval"
    for person in (RINA, RINA, BUDI, DEWI):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    assert ra.get(f"/api/ra/assessments/{assessment['id']}").json["status"] == "approved"


def test_without_a_building_approver_step_a_waiting_building_cant_submit(ra):
    """The building approver is a step of the RA configuration: removed, an RA of a new
    building waiting for approval can't be submitted until the building is approved."""
    for version in db.session.scalars(db.select(RaFormulaVersion)):
        version.signoff_steps = [
            row.view() for row in texts.steps(version) if row.condition == "always"
        ]
    db.session.commit()
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Baru"}).json
    assessment = complete_assessment(ra, location_id=building["id"])
    assert assessment["location_approved"] is False
    assert assessment["building_pending"] is True
    assert "building_approval" not in assessment["signoff_step_codes"]
    assign(ra, assessment, ho_signers())
    refused = act(ra, assessment, "submit")
    assert refused.status_code == 422
    assert refused.json["details"]["location_id"].startswith("The building is waiting")


def test_the_register_shows_on_site_employees_and_capacity(ra):
    """On-site Employees adds up the occupants' employees; On-site Capacity is the building's
    own figure."""
    building = ra.post(
        LOCATIONS, json={**ADDRESS, "name": "Menara Baru", "onsite_capacity": 200}
    ).json
    assert building["onsite_capacity"] == 200
    assert building["onsite_employees"] is None
    url = f"{LOCATIONS}/{building['id']}"
    assert ra.put(url, json={"onsite_capacity": -1}).status_code == 422
    assert ra.put(url, json={"onsite_capacity": 180}).json["onsite_capacity"] == 180
    ra.put(
        f"{url}/occupants",
        json={
            "occupants": [
                {"unit_name": "Finance", "employee_count": 120},
                {"unit_name": "Treasury", "employee_count": 50},
            ]
        },
    )
    row = ra.get(f"{LOCATIONS}?kind=all&page=1").json["items"][0]
    assert (row["onsite_employees"], row["onsite_capacity"]) == (170, 180)


def test_a_building_says_whether_it_has_a_hyspace_with_its_floor_and_capacity(ra):
    """Building details: "Hyspace Available?". With a Hyspace its floor and capacity are
    required; without one they are cleared."""
    missing = ra.post(
        LOCATIONS, json={**ADDRESS, "name": "Menara Hyspace", "hyspace_available": True}
    )
    assert missing.status_code == 422
    assert missing.json["details"] == {
        "hyspace_floor": "Enter the Hyspace floor.",
        "hyspace_capacity": "Enter the Hyspace capacity, 1 or more.",
    }
    building = ra.post(LOCATIONS, json={
        **ADDRESS, "name": "Menara Hyspace", "hyspace_available": True,
        "hyspace_floor": "Lantai 12", "hyspace_capacity": 40,
    }).json  # fmt: skip
    assert (
        building["hyspace_available"],
        building["hyspace_floor"],
        building["hyspace_capacity"],
    ) == (
        True,
        "Lantai 12",
        40,
    )
    url = f"{LOCATIONS}/{building['id']}"
    assert ra.put(url, json={"hyspace_capacity": 0}).json["details"] == {
        "hyspace_capacity": "Enter the Hyspace capacity, 1 or more."
    }
    assert ra.put(url, json={"hyspace_floor": "x" * 33}).status_code == 422
    assert ra.put(url, json={"hyspace_capacity": 60}).json["hyspace_capacity"] == 60
    none = ra.put(url, json={"hyspace_available": False}).json
    assert (none["hyspace_available"], none["hyspace_floor"], none["hyspace_capacity"]) == (
        False,
        None,
        None,
    )
    plain = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Biasa", "hyspace_floor": "GF"}).json
    assert (plain["hyspace_available"], plain["hyspace_floor"]) == (False, None)


def test_a_new_building_is_entered_with_its_ra_in_one_go(ra, monkeypatch):
    """RA › New with the reason New building: the building, its pin and profile and the RA are
    saved together, or nothing is. The approvers hear of the building once it is saved."""
    from app.models import RaLocation
    from app.services.ra import approvals

    told = []
    monkeypatch.setattr(approvals, "building_requested", lambda location: told.append(location.id))
    url = f"{ASSESSMENTS}/new-building"
    body = {
        "location": {**ADDRESS, "name": "Menara Sentraya", "latitude": -6.2, "longitude": 106.8},
        "contacts": [{"kind": "police", "name": "Polsek Menteng", "phone": "110", "address": "X"}],
        "occupants": [{"unit_name": "Treasury", "employee_count": 12}],
        "recovery_team": [
            {"team": "location_recovery_team", "role": "LIC", "name": "Bayu", "mobile": "0811"}
        ],
        "call_tree": [
            {
                "level": 1,
                "caller": "LIC",
                "contact_name": "Sari",
                "division": "Ops",
                "mobile": "0812",
            }
        ],
        "period_year": 2026,
        "assessment_date": "2026-11-13",
        **team(),
    }

    # A wrong row anywhere saves nothing.
    bad = ra.post(url, json={**body, "contacts": [{**body["contacts"][0], "address": ""}]})
    assert bad.status_code == 422
    assert bad.json["details"] == {"contacts.0.address": "Required."}
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 0
    assert told == []
    nameless = ra.post(url, json={**body, "location": {**body["location"], "name": ""}})
    assert "location.name" in nameless.json["details"]

    made = ra.post(url, json=body)
    assert made.status_code == 201, made.json
    assessment = made.json
    assert assessment["reason"] == "new_building"
    assert assessment["building_pending"] is True
    building = ra.get(f"{LOCATIONS}/{assessment['location']['id']}").json
    assert building["approval"]["status"] == "pending"
    assert (building["latitude"], building["longitude"]) == (-6.2, 106.8)
    assert [row["name"] for row in building["contacts"]] == ["Polsek Menteng"]
    assert building["occupant_summary"]["employees"] == 12
    assert building["recovery_team"][0]["name"] == "Bayu"
    assert building["call_tree"][0]["contact_name"] == "Sari"
    assert told == [building["id"]]

    # The building's name is taken now.
    again = ra.post(url, json=body)
    assert again.json["details"] == {"location.name": "A building with this name already exists."}
