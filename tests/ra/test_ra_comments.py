"""Review comments on an RA's tabs, as SCCA's: who may comment where while the RA is in approval,
the live and per-version *Comments on every tab*, comments kept after a rejection, My comments,
the sign-off history download; and BCM's Reject / Reopen, worded as the decisions."""

import pytest

from app.extensions import db
from app.models import AuditEvent, RaAssessment
from app.services.ra import notifications as ra_notifications
from app.services.ra import signoff_export
from tests.conftest import ALAN, RINA, make_user
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft, publish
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

STEP_COMMENTS = "/api/admin/ra-config/step-comments"
HISTORY = "/api/ra/approvals/history"
STRANGER = {"email": "sari@example.co.id", "name": "Sari"}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        ra_notifications.mail,
        "send",
        lambda to, subject, html, **kw: (
            sent.append({"to": to, "subject": subject, "html": html}) or True
        ),
    )
    return sent


def in_approval(client) -> dict:
    """Griya Niaga 2 in approval at Acknowledged by unit (Rina): Alan, its assessor and LIC,
    prepared it. Budi is its LICOM, Dewi signs the last step."""
    assessment = complete_assessment(client)
    assign(client, assessment, ho_signers())
    assert act(client, assessment, "submit").status_code == 200
    assert act(client, assessment, "approve").status_code == 200
    return assessment


def comment(client, assessment, tab, body="Check the floor wardens."):
    return client.post(
        f"{ASSESSMENTS}/{assessment['id']}/comments", json={"tab": tab, "body": body}
    )


def tabs_of(client, assessment) -> list[str]:
    return client.get(f"{ASSESSMENTS}/{assessment['id']}").json["permissions"]["comment_tabs"]


def test_any_approver_comments_on_sign_off_and_the_assessor_and_licom_only_read(ra):
    assessment = in_approval(ra)

    rina = as_user(ra, RINA)  # the current step's signer, without comments on every tab
    assert tabs_of(rina, assessment) == ["signoff"]
    assert comment(rina, assessment, "hazards").status_code == 403
    added = comment(rina, assessment, "signoff", "  Floor wardens\r\nare out of date.  ")
    assert added.status_code == 201, added.json
    saved = added.json["comments"]
    assert [(c["tab"], c["body"], c["author"], c["author_role"]) for c in saved] == [
        ("signoff", "Floor wardens\nare out of date.", RINA["name"], "acknowledged_by_unit")
    ]

    dewi = as_user(ra, DEWI)  # a later step's signer
    assert tabs_of(dewi, assessment) == ["signoff"]
    assert comment(dewi, assessment, "signoff").json["comments"][-1]["author_role"] == (
        "acknowledged_by_bcm"
    )

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))  # BCM, who opens every RA
    assert tabs_of(admin, assessment) == ["signoff"]
    assert comment(admin, assessment, "signoff").json["comments"][-1]["author_role"] == "admin"

    for person in (ALAN, BUDI):  # the assessor (LIC) and the LICOM
        reader = as_user(ra, person)
        view = reader.get(f"{ASSESSMENTS}/{assessment['id']}").json
        assert view["permissions"]["comment_tabs"] == []
        assert len(view["comments"]) == 3
        refused = comment(reader, assessment, "signoff")
        assert refused.status_code == 403
        assert "read the review comments but not add them" in refused.json["message"]

    # Someone who can't open the RA can't comment either.
    assert comment(as_user(ra, STRANGER), assessment, "signoff").status_code == 403

    logged = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.comment_added")).all()
    assert len(logged) == 3
    assert logged[0].detail["tab"] == "signoff" and logged[0].detail["step"] == (
        "acknowledged_by_unit"
    )


def test_a_comment_needs_a_known_tab_and_text_within_the_limit(ra):
    assessment = in_approval(ra)
    rina = as_user(ra, RINA)
    assert set(comment(rina, assessment, "rating").json["details"]) == {"tab"}
    assert set(comment(rina, assessment, "signoff", "   ").json["details"]) == {"body"}
    assert set(comment(rina, assessment, "signoff", "x" * 2_001).json["details"]) == {"body"}
    assert comment(rina, assessment, "signoff", "x" * 2_000).status_code == 201


def test_the_current_signer_comments_on_every_tab_when_its_step_does(ra):
    assessment = in_approval(ra)
    admin = as_user(ra, ALAN, BCM_ADMIN)
    steps = admin.get(STEP_COMMENTS).json["items"]
    assert {row["code"]: row["comments_all_tabs"] for row in steps} == {
        "building_approval": False,
        "prepared_by": False,
        "acknowledged_by_unit": False,
        "reviewed_by": False,
        "acknowledged_by_bcm": False,
    }
    on = admin.put(f"{STEP_COMMENTS}/acknowledged_by_unit", json={"comments_all_tabs": True})
    assert on.status_code == 200 and on.json["comments_all_tabs"] is True
    logged = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.step_settings_changed"))
    assert logged.one().detail == {
        "kind": "head_office",
        "step": "acknowledged_by_unit",
        "comments_all_tabs": [False, True],
    }

    rina = as_user(ra, RINA)
    assert tabs_of(rina, assessment) == ["details", "hazards", "summary", "signoff"]
    hazards = comment(rina, assessment, "hazards", "H05: the mitigation needs a date.")
    assert hazards.json["comments"][-1]["author_role"] == "acknowledged_by_unit"
    # Only the current step's signer: Dewi signs a later step.
    assert tabs_of(as_user(ra, DEWI), assessment) == ["signoff"]
    # The assessor still only reads.
    assert tabs_of(as_user(ra, ALAN), assessment) == []

    # The live setting turned off again: back to Sign-off only, at once.
    admin = as_user(ra, ALAN, BCM_ADMIN)
    admin.put(f"{STEP_COMMENTS}/acknowledged_by_unit", json={"comments_all_tabs": False})
    assert tabs_of(as_user(ra, RINA), assessment) == ["signoff"]

    # Not a step, and not for a user without RA configuration > manage.
    on = {"comments_all_tabs": True}
    admin = as_user(ra, ALAN, BCM_ADMIN)
    assert admin.put(f"{STEP_COMMENTS}/nope", json=on).status_code == 422
    rina = as_user(ra, RINA)
    assert rina.put(f"{STEP_COMMENTS}/prepared_by", json=on).status_code == 403


def test_the_versions_comments_on_every_tab_applies_until_the_live_setting_overrides_it(ra):
    admin = as_user(ra, ALAN, BCM_ADMIN)
    version = draft(admin)
    steps = [
        {key: value for key, value in row.items() if key != "role"}
        for row in version["signoff_steps"]
    ]
    for row in steps:
        row["comments_all_tabs"] = row["code"] == "acknowledged_by_unit"
    saved = admin.put(f"{VERSIONS}/{version['code']}/steps?kind=head_office", json={"steps": steps})
    assert saved.status_code == 200, saved.json
    unit = next(row for row in saved.json["signoff_steps"] if row["code"] == "acknowledged_by_unit")
    assert unit["comments_all_tabs"] is True
    publish(admin, version)

    assessment = in_approval(as_user(ra, ALAN))
    assert tabs_of(as_user(ra, RINA), assessment) == ["details", "hazards", "summary", "signoff"]

    # The live setting overrides the version's flag.
    admin = as_user(ra, ALAN, BCM_ADMIN)
    off = admin.put(f"{STEP_COMMENTS}/acknowledged_by_unit", json={"comments_all_tabs": False})
    assert off.json["comments_all_tabs"] is False
    assert tabs_of(as_user(ra, RINA), assessment) == ["signoff"]


def test_comments_only_in_approval_and_kept_after_a_rejection(ra):
    assessment = complete_assessment(ra)
    assert comment(ra, assessment, "signoff").status_code == 409  # a draft
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")
    act(ra, assessment, "approve")
    rina = as_user(ra, RINA)
    comment(rina, assessment, "signoff", "Floor wardens are out of date.")
    assert act(rina, assessment, "return", comment="See my comment.").status_code == 200
    assert comment(rina, assessment, "signoff").status_code == 409
    assert tabs_of(rina, assessment) == []

    # The assessor reads them while revising.
    alan = as_user(ra, ALAN)
    view = alan.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert view["revision_state"] == "need_revision"
    assert [c["body"] for c in view["comments"]] == ["Floor wardens are out of date."]


def test_my_comments_in_my_history(ra):
    assessment = in_approval(ra)
    rina = as_user(ra, RINA)
    comment(rina, assessment, "signoff", "Floor wardens are out of date.")
    act(rina, assessment, "approve")

    items = rina.get(f"{HISTORY}?decision=comment").json["items"]
    assert [(row["kind"], row["decision"], row["note"], row["tab"]) for row in items] == [
        ("comment", "Comment", "Floor wardens are out of date.", "signoff")
    ]
    assert items[0]["role"] == "acknowledged_by_unit"
    every = rina.get(HISTORY).json["items"]
    assert [row["kind"] for row in every] == ["approved", "comment"]
    # The older action filter names sign-off actions only.
    assert [row["kind"] for row in rina.get(f"{HISTORY}?action=approved").json["items"]] == [
        "approved"
    ]
    # Another user's comments are not in my history.
    assert as_user(ra, DEWI).get(f"{HISTORY}?decision=comment").json["items"] == []


def test_the_signoff_history_download_has_the_comments(ra):
    assessment = in_approval(ra)
    comment(as_user(ra, RINA), assessment, "signoff", "Floor wardens are out of date.")
    row = db.session.get(RaAssessment, assessment["id"])
    lines = signoff_export.rows(row)
    assert [line[1] for line in lines] == [
        "Submitted for approval",
        "Approved",
        "Review comment · Sign-off",
    ]
    assert lines[-1][2] == "Acknowledged by Unit Critical Business Function"
    assert (lines[-1][4], lines[-1][5]) == (RINA["name"], "Floor wardens are out of date.")
    download = as_user(ra, ALAN).get(f"{ASSESSMENTS}/{assessment['id']}/signoff-history.xlsx")
    assert download.status_code == 200


def test_bcm_rejects_an_ra_in_approval_and_reopens_a_final_one(ra, mails):
    make_user(ADMIN, ("bcm_admin",))
    assessment = in_approval(ra)
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    rejected = act(admin, assessment, "return", comment="Wrong building photo.").json
    assert rejected["revision_state"] == "need_revision"
    assert rejected["signoff_history"][-1]["role"] == "acknowledged_by_unit"
    assert mails[-1]["subject"].startswith("Rejected:")
    assert "rejected this risk assessment back to draft" in mails[-1]["html"]

    # Resubmitted and signed to the end, then BCM reopens it.
    alan = as_user(ra, ALAN)
    alan.put(f"{ASSESSMENTS}/{assessment['id']}", json={"lic_phone": "0812-5555-6666"})
    assert act(alan, assessment, "submit").status_code == 200
    for person in (ALAN, RINA, BUDI, DEWI):
        assert act(as_user(ra, person), assessment, "approve").status_code == 200
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    reopened = act(admin, assessment, "return", comment="Building renovated.").json
    assert reopened["status"] == "draft"
    assert reopened["signoff_history"][-1]["role"] is None
    assert mails[-1]["subject"].startswith("Reopened:")
    assert "BCM Admin reopened this risk assessment back to draft" in mails[-1]["html"]

    # My history and the activity log say Rejected and Reopened.
    history = admin.get(HISTORY).json["items"]
    assert [(row["kind"], row["decision"]) for row in history] == [
        ("reopened", "Reopened"),
        ("rejected", "Rejected"),
    ]
    assert [row["kind"] for row in admin.get(f"{HISTORY}?decision=reopened").json["items"]] == [
        "reopened"
    ]
    logged = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.assessment_returned").order_by(AuditEvent.id)
    )
    assert [event.detail["decision"] for event in logged] == ["rejected", "reopened"]
    # The sign-off history download too.
    labels = [
        line[1] for line in signoff_export.rows(db.session.get(RaAssessment, assessment["id"]))
    ]
    assert labels.count("Rejected") == 1 and labels[-1] == "Reopened"
