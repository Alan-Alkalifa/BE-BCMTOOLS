"""`flask bcp seed-demo`: one Group per step of BCP > Manage, removable with --reset."""

import pytest

from app.extensions import db
from app.models import BcpPlan, BiancaAssessment
from app.services.bcp import demo, plans, sync
from tests.conftest import ALAN, RINA, assert_search_filters_filled, make_user


@pytest.fixture
def owner(app):
    make_user(RINA, roles=("viewer",))
    return make_user(ALAN, roles=("bcm_user",))


def by_group():
    return {plan.org_group: plan for plan in db.session.scalars(db.select(BcpPlan))}


def test_seed_shows_every_step_of_the_flow(owner):
    lines = demo.seed(owner)
    assert len(lines) == 7
    # The invalid BCP's Group waits for a new BCP again.
    waiting = sorted(item["org_group"] for item in plans.eligible(owner))
    assert waiting == ["Card Operations", "Trade Operations"]
    groups = by_group()
    assert set(groups) == {
        "Treasury Operations",
        "Payment Operations",
        "Remittance Operations",
        "Card Operations",
        "Loan Operations",
        "FX Operations",
    }
    half = plans.view(groups["Treasury Operations"], owner)
    assert half["status"] == "draft" and any(half["missing"].values())
    assert half["missing"]["teams"] and half["missing"]["locations"]
    ready = plans.view(groups["Payment Operations"], owner)
    assert not any(ready["missing"].values()) and ready["attachment"] is not None
    assert set(ready["images"]) == {"alt_site_map", "alt_layout", "assembly_main"}
    assert [p["crisis_role"] for p in ready["people"] if p["team"] == "imt"] == [
        "lead",
        "alternate",
    ]
    assert ready["can_submit"] is True
    waiting = plans.view(groups["Remittance Operations"], owner)
    assert waiting["status"] == "in_approval" and waiting["pending_step"] == "rtf_lead"
    assert [e["action"] for e in waiting["events"]][0] == "submitted"
    invalid = plans.view(groups["Card Operations"], owner)
    assert invalid["status"] == "invalid" and "renamed" in invalid["invalid_reason"]
    loan = plans.view(groups["Loan Operations"], owner)
    assert loan["no_longer_required"]["bia_ref_no"] == "BIA-DEMO-0007"
    fx = plans.view(groups["FX Operations"], owner)
    assert fx["sync"]["reasons"] == ["newer_bia"]
    assert fx["sync"]["bia"]["ref_no"] == "BIA-DEMO-0009"
    preview = sync.preview(groups["FX Operations"], owner)
    assert [f["name"] for f in preview["functions"]["added"]] == ["Rekonsiliasi FX"]
    assert [f["name"] for f in preview["functions"]["removed"]] == ["Laporan FX harian"]
    # The history reads like real use: spread over days, oldest first at the bottom.
    times = [event["at"] for event in waiting["events"]]
    assert times == sorted(times, reverse=True) and times[0] != times[-1]
    assert waiting["submitted_at"] == times[0]
    payment = groups["Payment Operations"]
    other = payment.functions[0].fields["k2_system_network"]["other_system"]
    assert other == "RTGS Gateway"


def test_seed_twice_asks_for_reset_and_reset_removes_only_demo_data(owner):
    from tests.bcp.factories import make_final_bia

    real = make_final_bia(owner, group=("Finance", "Accounting", "Tax"), ref_no="BIA-2026-0100")
    demo.seed(owner)
    with pytest.raises(ValueError, match="--reset"):
        demo.seed(owner)
    assert demo.reset() == 6
    assert db.session.scalar(db.select(db.func.count(BcpPlan.id))) == 0
    assert [bia.id for bia in db.session.scalars(db.select(BiancaAssessment))] == [real.id]
    assert len(demo.seed(owner)) == 7


def test_seed_on_a_database_with_only_the_owner_makes_a_demo_signer(app):
    from app.models import User

    owner = make_user(ALAN, roles=("bcm_user",))
    lines = demo.seed(owner)
    signer = db.session.scalar(db.select(User).filter_by(email=demo.SIGNER_EMAIL))
    assert signer is not None and signer.is_active and signer.id != owner.id
    assert_search_filters_filled(demo.SIGNER_EMAIL)
    assert demo.SIGNER_EMAIL in lines[0] and len(lines) == 8
    ready = plans.view(by_group()["Payment Operations"], owner)
    assert not any(ready["missing"].values()) and ready["can_submit"] is True
    # A second run uses the same signer.
    demo.reset()
    assert len(demo.seed(owner)) == 7
    count = db.select(db.func.count(User.id)).filter_by(email=demo.SIGNER_EMAIL)
    assert db.session.scalar(count) == 1


def test_seed_needs_an_owner_who_can_create_bcps(app):
    viewer = make_user(RINA, roles=("viewer",))
    with pytest.raises(ValueError, match="bcp.create"):
        demo.seed(viewer)


def test_the_command_seeds_and_resets(owner, app):
    runner = app.test_cli_runner()
    first = runner.invoke(args=["bcp", "seed-demo", "--owner", ALAN["email"]])
    assert first.exit_code == 0, first.output
    assert "Trade Operations: BIA-DEMO-0001" in first.output
    again = runner.invoke(args=["bcp", "seed-demo", "--owner", ALAN["email"]])
    assert again.exit_code != 0 and "--reset" in again.output
    reset = runner.invoke(args=["bcp", "seed-demo", "--owner", ALAN["email"], "--reset"])
    assert reset.exit_code == 0 and "Removed 6 demo BCPs" in reset.output
    unknown = runner.invoke(args=["bcp", "seed-demo", "--owner", "nobody@example.co.id"])
    assert unknown.exit_code != 0 and "No user" in unknown.output
