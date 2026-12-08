"""`flask bcp seed-walkthrough`: mock data for trying BIA to BCP by hand (decided 8 Dec 2026)."""

import pytest

from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation
from app.services.bcp import plans, template, walkthrough
from app.services.bianca import submit
from tests.conftest import ALAN, RINA, make_user

GROUP = {
    "directorate": "Operations, Technology, Analytics & AI",
    "sub_directorate": "Central Operations",
    "org_group": "Trade Operations",
}


@pytest.fixture
def buildings(app):
    for number, name in enumerate(("Graha Walkthrough", "Griya Walkthrough"), 1):
        db.session.add(
            RaLocation(
                name=name,
                code=f"HO-90{number:02d}",
                address=f"Jl. Contoh No. {number}",
                approval_status="approved",
                is_active=True,
            )
        )
    db.session.commit()


def test_the_final_bia_waits_for_its_bcp_with_locations_and_applications(buildings):
    make_user(RINA, roles=("viewer",))
    owner = make_user(ALAN, roles=("bcm_user",))
    lines = walkthrough.seed(owner)
    assert any("4 WALK-* applications made" in line for line in lines)
    assert any("No draft BIA" in line for line in lines)
    waiting = [item["org_group"] for item in plans.eligible(owner)]
    assert waiting == [walkthrough.WALK_GROUP]
    bia = walkthrough.walkthrough_bias()[0]
    sites = template.location_values(bia)
    assert sites["main"]["building"] == "Graha Walkthrough"
    assert sites["alt"]["building"] == "Griya Walkthrough"
    assert sites["main"]["floor_room"]
    apps = [dep.application_id for fn in bia.functions for dep in fn.it_dependencies]
    assert apps and all(apps)


def test_an_owner_with_a_group_also_gets_a_draft_bia_ready_to_submit(buildings):
    make_user(RINA, roles=("viewer",))
    owner = make_user(ALAN, roles=("bcm_user",), **GROUP)
    lines = walkthrough.seed(owner)
    assert any("ready to Submit" in line for line in lines)
    draft = db.session.scalar(
        db.select(BiancaAssessment).where(
            BiancaAssessment.status == "draft", BiancaAssessment.org_group == "Trade Operations"
        )
    )
    assert draft is not None and draft.main_location_id and draft.alt_location_id
    # Once final, its BCP is the owner's to create: the owner coordinates it and it has a
    # business critical function. It submits as it is (applications with an RPO, a structure).
    assert draft.bcm_coordinator_id == owner.id
    assert draft.functions[0].category == "Business Critical"
    assert submit.submit(draft, owner, enforce_sod=False).status != "draft"


def test_reset_removes_the_draft_bia_and_the_final_one(buildings):
    make_user(RINA, roles=("viewer",))
    owner = make_user(ALAN, roles=("bcm_user",), **GROUP)
    walkthrough.seed(owner)
    assert walkthrough.reset(owner) == 2
    assert walkthrough.walkthrough_bias() == [] and walkthrough.draft_bias(owner) == []


def test_the_walkthrough_needs_an_owner_who_can_make_a_bia_and_a_bcp(buildings):
    viewer = make_user(RINA, roles=("viewer",))
    with pytest.raises(walkthrough.WalkthroughError, match="bcp.create"):
        walkthrough.seed(viewer)


def test_the_command_seeds_refuses_twice_and_resets(buildings, app):
    make_user(RINA, roles=("viewer",))
    make_user(ALAN, roles=("bcm_user",))
    runner = app.test_cli_runner()
    first = runner.invoke(args=["bcp", "seed-walkthrough", "--owner", ALAN["email"]])
    assert first.exit_code == 0, first.output
    assert "BIA-WALK-0001" in first.output
    again = runner.invoke(args=["bcp", "seed-walkthrough", "--owner", ALAN["email"]])
    assert again.exit_code != 0 and "--reset" in again.output
    reset = runner.invoke(args=["bcp", "seed-walkthrough", "--owner", ALAN["email"], "--reset"])
    assert reset.exit_code == 0, reset.output
    assert "Removed 1 walkthrough BIAs" in reset.output
    # The masters stay, and are not made twice.
    count = db.select(db.func.count(Application.id)).where(
        Application.application_code.startswith("WALK-")
    )
    assert db.session.scalar(count) == 4
