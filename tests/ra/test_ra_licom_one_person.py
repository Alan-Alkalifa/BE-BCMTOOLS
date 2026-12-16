"""One person, one place (BCM's review, Dec 2026): the LICOM step of the sign-off always signs
as the assessment's LICOM on Details, in RA and RA Branch. Before this, BCM's reassign during
approval changed only the step, so after a reject the step was locked on someone else than the
LICOM Details showed."""

import pytest

from app.extensions import db
from app.models import RaAssessment
from tests.conftest import ALAN, RINA, make_user
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, user_id
from tests.ra.test_ra_signoff import (
    ADMIN,
    BUDI,
    DEWI,
    act,
    as_user,
    assign,
    complete_assessment,
    ho_signers,
)

NEW_LICOM = {"email": "aham.tagil@example.co.id", "name": "Aham Tagil"}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def reached_licom_step(ra):
    """Alan (assessor and LIC) submitted; Alan and Rina signed; Budi (the LICOM) is next."""
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    assert act(ra, assessment, "submit").status_code == 200
    for person in (ALAN, RINA):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    return assessment


def licom_of(client, assessment):
    detail = client.get(f"{ASSESSMENTS}/{assessment['id']}").json
    step = next(row for row in detail["signoffs"] if row["role"] == "reviewed_by")
    return detail["licom_user"]["id"], (step["signer"] or {}).get("id")


def test_reassigning_the_licom_step_changes_the_licom_on_details_too(ra):
    assessment = reached_licom_step(ra)
    new = make_user(NEW_LICOM, mobile_phone="0812 3456 7890")
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    moved = admin.post(url, json={"user_id": new.id, "reason": "On leave"})
    assert moved.status_code == 200, moved.json
    details = moved.json["assessment"]
    assert details["licom_user"]["id"] == new.id
    assert details["licom_phone"] == "0812 3456 7890"
    assert licom_of(admin, assessment) == (new.id, new.id)

    # Reject: In revision shows the same person in both, and the assessor changes it.
    assert act(admin, assessment, "return", comment="Fix H05.").status_code == 200
    assert licom_of(admin, assessment) == (new.id, new.id)
    mine = as_user(ra, ALAN)
    other = user_id(BUDI)
    saved = mine.put(f"{ASSESSMENTS}/{assessment['id']}", json={"licom_user_id": other})
    assert saved.status_code == 200, saved.json
    assert licom_of(mine, assessment) == (other, other)


def test_the_assessor_cannot_become_the_licom_by_a_reassign(ra):
    assessment = reached_licom_step(ra)
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    refused = admin.post(url, json={"user_id": user_id(ALAN), "reason": "x"})
    assert refused.status_code == 422
    assert "someone other than the assessor" in refused.json["details"]["user_id"]
    assert licom_of(admin, assessment) == (user_id(BUDI), user_id(BUDI))


def test_a_licom_without_a_mobile_number_in_their_profile_has_it_asked_for(ra):
    assessment = reached_licom_step(ra)
    new = make_user(NEW_LICOM, mobile_phone=None)
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    assert admin.post(url, json={"user_id": new.id, "reason": "x"}).status_code == 200
    assert act(admin, assessment, "return", comment="Fix H05.").status_code == 200
    detail = ra.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert detail["licom_phone"] in (None, "")
    row = db.session.get(RaAssessment, assessment["id"])
    assert row.licom_phone in (None, "")
    mine = as_user(ra, ALAN)
    refused = act(mine, assessment, "submit")
    assert refused.status_code == 422
    assert refused.json["details"]["licom_phone"] == "Add the LICOM's mobile number."
    saved = mine.put(f"{ASSESSMENTS}/{assessment['id']}", json={"licom_phone": "0812 1111 2222"})
    assert saved.status_code == 200, saved.json


def test_the_lic_step_cannot_be_reassigned_because_the_assessor_is_the_lic(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    assert act(ra, assessment, "submit").status_code == 200
    # Alan's own step (Prepared by) is the waiting one.
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    detail = admin.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert detail["current_signoff_role"] == "prepared_by"
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    refused = admin.post(url, json={"user_id": user_id(DEWI), "reason": "x"})
    assert refused.status_code == 422
    assert "assessor" in refused.json["details"]["user_id"]


# --- repair-licom -----------------------------------------------------------------------------


def drift(assessment_id: int, user) -> None:
    """The old bug: the LICOM step signs as someone else than the LICOM on Details."""
    from app.services.ra import signoff

    row = db.session.get(RaAssessment, assessment_id)
    step = signoff.signoff(row, "reviewed_by")
    signoff._set_signer(step, user)
    db.session.commit()


def step_signer(assessment_id: int) -> int | None:
    from app.services.ra import signoff

    row = db.session.get(RaAssessment, assessment_id)
    return signoff._signer_id(signoff.signoff(row, "reviewed_by"))


def test_repair_licom_fixes_a_draft_and_an_unsigned_step_and_leaves_the_rest(ra, app):
    from app.services.ra import licom_repair

    other = make_user(NEW_LICOM)
    # Draft: the step follows Details.
    draft = complete_assessment(ra, location_id=_other_location(ra, "Wisma"))
    assign(ra, draft, ho_signers())
    drift(draft["id"], other)
    # In approval, the LICOM step not signed yet.
    waiting = complete_assessment(ra, location_id=_other_location(ra))
    assign(ra, waiting, ho_signers())
    act(ra, waiting, "submit")
    drift(waiting["id"], other)
    # In approval, the LICOM step already signed: left for BCM.
    signed = reached_licom_step(ra)
    assert act(as_user(ra, BUDI), signed, "approve").status_code == 200
    drift(signed["id"], other)
    # The LICOM is the assessor: left for BCM.
    as_user(ra, ALAN)
    mine = complete_assessment(ra, location_id=_other_location(ra, "Menara"))
    assign(ra, mine, ho_signers())
    row = db.session.get(RaAssessment, mine["id"])
    row.licom_user = row.created_by
    db.session.commit()

    found = {item.assessment.id: item.action for item in licom_repair.find()}
    assert found == {
        draft["id"]: licom_repair.FIXED,
        waiting["id"]: licom_repair.FIXED,
        signed["id"]: licom_repair.LEFT_SIGNED,
        mine["id"]: licom_repair.LEFT_ASSESSOR,
    }

    dry = app.test_cli_runner().invoke(args=["ra", "repair-licom", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "4 found: 2 would be fixed, 2 left for BCM." in dry.output
    assert step_signer(draft["id"]) == other.id  # nothing changed

    done = app.test_cli_runner().invoke(args=["ra", "repair-licom"])
    assert done.exit_code == 0, done.output
    assert "4 found: 2 fixed, 2 left for BCM." in done.output
    licom = user_id(BUDI)
    assert step_signer(draft["id"]) == licom
    assert step_signer(waiting["id"]) == licom
    assert step_signer(signed["id"]) == other.id
    assert {item.assessment.id for item in licom_repair.find()} == {signed["id"], mine["id"]}
    # A final RA is never touched.
    db.session.get(RaAssessment, draft["id"]).status = "approved"
    db.session.commit()
    assert draft["id"] not in {item.assessment.id for item in licom_repair.find()}


def test_repair_licom_fixes_a_need_revision_draft(ra):
    from app.services.ra import licom_repair

    assessment = reached_licom_step(ra)
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assert act(admin, assessment, "return", comment="Fix.").status_code == 200
    drift(assessment["id"], make_user(NEW_LICOM))
    (finding,) = licom_repair.find()
    assert (finding.status, finding.action) == ("Need revision", licom_repair.FIXED)
    licom_repair.repair()
    assert step_signer(assessment["id"]) == user_id(BUDI)
    assert licom_repair.find() == []


def test_repair_licom_covers_ra_branch(ra):
    from app.services.ra import licom_repair
    from tests.ra.test_ra_api import create
    from tests.ra.test_ra_branch import create_branch

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assessment = create(admin, location_id=create_branch(admin)["id"])
    drift(assessment["id"], make_user(NEW_LICOM))
    (finding,) = licom_repair.find()
    assert finding.action == licom_repair.FIXED
    licom_repair.repair()
    assert licom_repair.find() == []


def _other_location(client, name="Graha"):
    from tests.ra.test_ra_api import create_location

    return create_location(client, name=name)["id"]
