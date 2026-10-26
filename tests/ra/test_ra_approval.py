"""Four-eyes approval of buildings (a new one, and making one inactive), like publishing an
RA configuration version: someone else with ra.location.approve approves or rejects."""

import pytest

from app.models import AuditEvent
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers

LOCATIONS = "/api/ra/locations"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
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

    # Its RA can be drafted and rated, but not submitted for sign-off yet.
    assessment = complete_assessment(ra, location_id=building["id"])
    assert assessment["location_approved"] is False
    assign(ra, assessment, ho_signers())
    refused = act(ra, assessment, "submit")
    assert refused.status_code == 422
    assert refused.json["details"]["location_id"].startswith("The building is waiting")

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

    sign_in(ra, ALAN, roles=("bcm_admin",))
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

    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.get(url).json["approval_can"]["resubmit"] is True
    ra.put(url, json={"address": "Jl. Jend. Sudirman Kav. 25, Jakarta"})
    again = ra.post(f"{url}/resubmit").json
    assert again["approval"] == {**again["approval"], "status": "pending", "note": None}
    assert ra.post(f"{url}/resubmit").status_code == 409


def test_making_a_building_inactive_waits_for_approval(ra):
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    url = f"{LOCATIONS}/{building['id']}"
    as_rina(ra).post(f"{url}/approve", json={})

    # Alan asks; the building stays active until Rina approves.
    sign_in(ra, ALAN, roles=("bcm_admin",))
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

    sign_in(ra, ALAN, roles=("bcm_admin",))
    ra.put(url, json={"is_active": False})
    approved = as_rina(ra).post(f"{url}/approve", json={}).json
    assert approved["is_active"] is False
    assert approved["approval"]["status"] == "approved"
    # Making it active again needs no approval.
    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.put(url, json={"is_active": True}).json["is_active"] is True
