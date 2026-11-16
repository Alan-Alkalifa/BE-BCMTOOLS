"""The RA sign-off workflow: assign signers, submit, approve in order, return with a comment."""

import io

import pytest

from app.extensions import db
from app.models import AuditEvent
from app.services.ra import notifications as ra_notifications
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import ADDRESS, approve_location, sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location, final_ra, team, user_id

BUDI = {"email": "budi@example.co.id", "name": "Budi"}
DEWI = {"email": "dewi@example.co.id", "name": "Dewi"}
ADMIN = {"email": "bcm@example.co.id", "name": "BCM Admin"}
HO_ROLES = ("prepared_by", "acknowledged_by_unit", "reviewed_by", "acknowledged_by_bcm")
PDF = b"%PDF-1.4 approved by email"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def complete_assessment(client, **fields) -> dict:
    """An assessment with every hazard rated (the Griya Niaga 2 sample)."""
    assessment = create(client, **fields)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    saved = client.put(f"{url}/ratings", json={"ratings": sample_ratings_body()}).json
    assert saved["is_complete"] is True
    return saved


def assign(client, assessment, signers: dict) -> dict:
    """Prepared by and Reviewed by are signed by the LIC and LICOM, so they are set as the
    location incident team; the other roles are assigned directly."""
    team = {"prepared_by": "lic_user_id", "reviewed_by": "licom_user_id"}
    body = {team[role]: uid for role, uid in signers.items() if role in team}
    body["signoffs"] = [
        {"role": role, "signer_id": uid} for role, uid in signers.items() if role not in team
    ]
    response = client.put(f"{ASSESSMENTS}/{assessment['id']}", json=body)
    assert response.status_code == 200, response.json
    return response.json


def as_user(client, person, roles=("bcm_user",)):
    sign_in(client, person, roles)
    return client


def act(client, assessment, action, **body):
    return client.post(f"{ASSESSMENTS}/{assessment['id']}/{action}", json=body)


def ho_signers():
    return dict(
        zip(HO_ROLES, (user_id(ALAN), user_id(RINA), user_id(BUDI), user_id(DEWI)), strict=True)
    )


@pytest.mark.parametrize("action", ["submit", "approve", "return"])
def test_requires_login(client, action):
    assert client.post(f"{ASSESSMENTS}/1/{action}").status_code == 401


def test_new_assessment_is_a_draft(ra):
    assessment = create(ra)
    assert assessment["status"] == "draft"
    assert assessment["can_edit"] is True
    assert assessment["can_submit"] is True
    assert (assessment["can_approve"], assessment["can_return"]) == (False, False)
    assert assessment["signoff_history"] == []


def test_submit_needs_a_complete_assessment_and_every_signer(ra):
    assessment = create(ra)
    response = act(ra, assessment, "submit")
    assert response.status_code == 422
    assert response.json["details"] == {
        "status": "Rate every hazard without open issues before submitting.",
        # Prepared by and Reviewed by already follow the LIC and LICOM picked at creation.
        **{
            f"signoffs.{role}": "Choose who signs this step."
            for role in ("acknowledged_by_unit", "acknowledged_by_bcm")
        },
    }
    assert ra.get(f"{ASSESSMENTS}/{assessment['id']}").json["status"] == "draft"


def test_full_sign_off(ra):
    assessment = complete_assessment(ra)
    signers = ho_signers()
    assign(ra, assessment, signers)
    url = f"{ASSESSMENTS}/{assessment['id']}"

    submitted = act(ra, assessment, "submit").json
    assert submitted["status"] == "in_signoff"
    assert submitted["current_signoff_role"] == "prepared_by"
    assert submitted["awaiting_signer"]["name"] == ALAN["name"]
    assert submitted["submitted_by"] == ALAN["name"]
    assert (submitted["can_edit"], submitted["can_approve"]) == (False, True)

    # Locked while in sign-off.
    locked = ra.put(url, json={"lic_phone": "0800-1111-2222"})
    assert locked.status_code == 422
    assert "in sign-off" in locked.json["details"]["status"]
    ratings = ra.put(f"{url}/ratings", json={"ratings": [{"code": "H01", "mitigation": "x"}]})
    assert ratings.status_code == 422
    assert act(ra, assessment, "submit").status_code == 422

    # Only the current signer can act: Rina is next, not now.
    rina = as_user(ra, RINA)
    assert rina.get(url).json["can_approve"] is False
    assert act(rina, assessment, "approve").status_code == 403
    assert act(rina, assessment, "return", comment="No").status_code == 403

    alan = as_user(ra, ALAN)
    step = act(alan, assessment, "approve", comment="Checked with the floor wardens.").json
    assert step["current_signoff_role"] == "acknowledged_by_unit"
    prepared = next(row for row in step["signoffs"] if row["role"] == "prepared_by")
    assert prepared["approved_at"] is not None
    assert prepared["signed_on"] is not None
    assert prepared["approved_by"] == ALAN["name"]
    assert prepared["comment"] == "Checked with the floor wardens."

    for claims, role in ((RINA, "acknowledged_by_unit"), (BUDI, "reviewed_by")):
        client = as_user(ra, claims)
        assert client.get(url).json["current_signoff_role"] == role
        assert act(client, assessment, "approve").status_code == 200

    dewi = as_user(ra, DEWI)
    done = act(dewi, assessment, "approve").json
    assert done["status"] == "approved"
    assert done["current_signoff_role"] is None
    assert done["approved_at"] is not None
    assert all(row["approved_at"] for row in done["signoffs"])
    assert [e["action"] for e in done["signoff_history"]] == ["submitted", *["approved"] * 4]
    assert [e["role"] for e in done["signoff_history"][1:]] == list(HO_ROLES)

    # Approved: locked for good, nothing left to approve, only an admin can reopen it.
    alan = as_user(ra, ALAN)
    assert (
        alan.put(url, json={"lic_phone": "0812-3333-4444"})
        .json["details"]["status"]
        .startswith("This assessment is approved")
    )
    # A signer never edits it (only its assessor and LICOM do, as SCCA's).
    dewi = as_user(ra, DEWI)
    assert dewi.put(url, json={"lic_phone": "0812-3333-4444"}).status_code == 403
    assert act(dewi, assessment, "approve").status_code == 403
    assert act(dewi, assessment, "return", comment="Reopen").status_code == 403


def test_return_with_a_comment_and_resubmit(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    url = f"{ASSESSMENTS}/{assessment['id']}"
    act(ra, assessment, "submit")
    act(ra, assessment, "approve")  # Alan prepared it

    rina = as_user(ra, RINA)
    assert act(rina, assessment, "return").status_code == 422  # a comment is required
    assert act(rina, assessment, "return", comment="  ").status_code == 422
    returned = act(rina, assessment, "return", comment="Floor wardens are out of date.").json
    assert returned["status"] == "draft"
    assert returned["returned_comment"] == "Floor wardens are out of date."
    assert returned["returned_by"] == RINA["name"]
    # Need revision: locked until the assessor accepts the return.
    assert (returned["revision_state"], returned["can_edit"]) == ("need_revision", False)
    assert returned["can_accept_revision"] is False  # Rina returned it; she isn't the assessor
    listed = rina.get(ASSESSMENTS).json["items"][0]
    assert (listed["status"], listed["is_returned"]) == ("draft", True)
    assert listed["revision_state"] == "need_revision"
    assert all(row["approved_at"] is None for row in returned["signoffs"])
    # Signers stay assigned.
    assert all(row["signer"] for row in returned["signoffs"])

    assert rina.post(f"{url}/accept-revision").status_code == 403  # only the assessor accepts
    alan = as_user(ra, ALAN)
    locked = alan.put(url, json={"lic_phone": "0812-5555-6666"})
    assert locked.json["details"] == {
        "status": "This assessment was returned for revision. Its assessor accepts it first."
    }
    assert act(alan, assessment, "submit").status_code == 422
    mine = alan.get(url).json
    assert (mine["can_accept_revision"], mine["can_edit"]) == (True, False)
    accepted = alan.post(f"{url}/accept-revision").json
    assert (accepted["revision_state"], accepted["can_edit"]) == ("in_revision", True)
    assert accepted["revision_accepted_by"] == ALAN["name"]
    assert alan.post(f"{url}/accept-revision").status_code == 422  # nothing left to accept
    assert alan.put(url, json={"lic_phone": "0812-5555-6666"}).status_code == 200
    resubmitted = act(alan, assessment, "submit").json
    assert resubmitted["status"] == "in_signoff"
    assert resubmitted["current_signoff_role"] == "prepared_by"
    assert resubmitted["returned_comment"] is None
    history = [(e["action"], e["role"], e["comment"]) for e in resubmitted["signoff_history"]]
    assert history == [
        ("submitted", None, None),
        ("approved", "prepared_by", None),
        ("returned", "acknowledged_by_unit", "Floor wardens are out of date."),
        ("accepted", None, None),
        ("submitted", None, None),
    ]
    assert resubmitted["revision_state"] is None


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        ra_notifications.mail,
        "send",
        lambda to, subject, html, **kw: sent.append({"to": to, "subject": subject}) or True,
    )
    return sent


def on_behalf(client, assessment, reason="Approved by email on 12 Oct.", file=PDF, name="m.pdf"):
    form = {"reason": reason}
    if file is not None:
        form["file"] = (io.BytesIO(file), name)
    return client.post(
        f"{ASSESSMENTS}/{assessment['id']}/approve-on-behalf",
        data=form,
        content_type="multipart/form-data",
    )


def test_bcm_approves_on_the_signers_behalf_with_evidence_and_can_reopen(ra, mails):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    waiting = admin.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert (waiting["can_approve"], waiting["can_act_for_signer"]) == (False, True)
    # Approve is for the signer; BCM approves on their behalf, with the evidence.
    assert act(admin, assessment, "approve").status_code == 403
    assert on_behalf(admin, assessment, file=None).json["details"] == {
        "file": "Attach the evidence: the signer's email or memo."
    }
    assert on_behalf(admin, assessment, reason=" ").status_code == 422
    assert on_behalf(admin, assessment, file=b"MZ\x90", name="virus.pdf").status_code == 422
    # A BCM user can't.
    assert on_behalf(as_user(ra, RINA), assessment).status_code == 403

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    done = on_behalf(admin, assessment)
    assert done.status_code == 200, done.json
    assert done.json["sent"] is True
    after = done.json["assessment"]
    assert after["current_signoff_role"] == "acknowledged_by_unit"
    prepared = next(row for row in after["signoffs"] if row["role"] == "prepared_by")
    assert (prepared["name"], prepared["approved_by"]) == (ALAN["name"], ADMIN["name"])
    assert prepared["comment"] == "Approved by email on 12 Oct."
    assert prepared["evidence"]["filename"] == "m.pdf"
    assert admin.get(prepared["evidence"]["url"]).data == PDF
    event = after["signoff_history"][-1]
    assert (event["action"], event["on_behalf"], event["for_user"], event["user"]) == (
        "approved",
        True,
        ALAN["name"],
        ADMIN["name"],
    )
    assert event["attachment"]["url"] == prepared["evidence"]["url"]
    assert mails[-1]["subject"].startswith("Approved on your behalf")
    assert ALAN["email"] in mails[-1]["to"]
    audit = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.approved_on_behalf"))
    assert len(audit.one().detail["attachment_sha256"]) == 64

    # Alan's history shows the approval given for him.
    alan = as_user(ra, ALAN)
    history = alan.get("/api/ra/approvals/history?action=on_behalf").json["items"]
    assert [(row["action"], row["user"]) for row in history] == [("approved", ADMIN["name"])]

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    for _ in HO_ROLES[1:]:
        assert on_behalf(admin, assessment).status_code == 200
    approved = admin.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert approved["status"] == "approved"
    assert approved["can_return"] is True
    reopened = act(admin, assessment, "return", comment="Building renovated.").json
    assert reopened["status"] == "draft"
    assert reopened["approved_at"] is None
    assert all(row["evidence"] is None for row in reopened["signoffs"])


def test_bcm_approves_on_behalf_only_for_someone_else(ra):
    assessment = complete_assessment(ra)
    admin_id = make_user(ADMIN, ("bcm_admin",)).id
    assign(ra, assessment, {**ho_signers(), "acknowledged_by_unit": admin_id})
    act(ra, assessment, "submit")
    act(ra, assessment, "approve")  # Alan, the LIC, prepares: the admin's step is up
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    response = on_behalf(admin, assessment)
    assert response.status_code == 422
    assert response.json["details"] == {
        "form": "You sign this step: approve it on the Sign-off tab."
    }
    assert act(admin, assessment, "approve").status_code == 200


def test_the_assessor_cannot_act_for_the_signer_of_their_own_ra(ra, mails):
    """As SCCA's: BCM may not change the signer of, or approve on behalf on, an RA they made.
    Reminders stay open to them."""
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assessment = complete_assessment(admin)
    assert assessment["created_by"] == ADMIN["name"]
    # The admin made it, so they are its LIC and prepare it; Rina's step is up next.
    assign(admin, assessment, {k: v for k, v in ho_signers().items() if k != "prepared_by"})
    assert act(admin, assessment, "submit").status_code == 200
    assert act(admin, assessment, "approve").status_code == 200
    waiting = admin.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert (waiting["can_act_for_signer"], waiting["can_return"]) == (False, False)
    refused = on_behalf(admin, assessment)
    assert refused.status_code == 403
    assert "assessor of this RA" in refused.json["message"]
    stand_in = make_user({"email": "stand.in@example.co.id", "name": "Stand In"})
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    assert admin.post(url, json={"user_id": stand_in.id, "reason": "x"}).status_code == 403
    board = admin.get("/api/ra/approvals/board?kind=head_office").json["items"]
    row = next(row for row in board if row["id"] == assessment["id"])
    assert (row["assessor"], row["can_act"]) == (ADMIN["name"], False)
    assert admin.post(f"{ASSESSMENTS}/{assessment['id']}/nudge").status_code == 200

    # Another BCM admin acts for the signer.
    other = as_user(ra, DEWI, roles=("bcm_admin",))
    assert other.get(f"{ASSESSMENTS}/{assessment['id']}").json["can_act_for_signer"] is True
    board = other.get("/api/ra/approvals/board?kind=head_office").json["items"]
    assert next(row for row in board if row["id"] == assessment["id"])["can_act"] is True
    assert on_behalf(other, assessment).status_code == 200


def test_the_assessor_cannot_act_for_the_signer_of_their_own_branch_ra(ra, mails):
    """RA Branch keeps SCCA's rule too: a BCM admin who made the branch RA only reminds."""
    from app.models.ra import KIND_INPUTS
    from app.services.ra.formula import active_version
    from tests.ra.test_ra_branch import create_branch

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assessment = create(admin, location_id=create_branch(admin)["id"])
    hazards = sorted(hazard.code for hazard in active_version("branch").hazards)
    ratings = [{"code": code, **dict.fromkeys(KIND_INPUTS["branch"], "N/A")} for code in hazards]
    url = f"{ASSESSMENTS}/{assessment['id']}"
    assert admin.put(f"{url}/ratings", json={"ratings": ratings}).json["is_complete"] is True
    saved = admin.put(url, json={"signoffs": [{"role": "approved_by", "signer_id": user_id(RINA)}]})
    assert saved.status_code == 200, saved.json
    assert act(admin, assessment, "submit").status_code == 200
    assert act(admin, assessment, "approve").status_code == 200  # Prepared by: the LIC

    waiting = admin.get(url).json
    assert waiting["current_signoff_role"] == "approved_by"
    assert (waiting["can_act_for_signer"], waiting["can_return"]) == (False, False)
    assert on_behalf(admin, assessment).status_code == 403
    board = admin.get("/api/ra/approvals/board?kind=branch").json["items"]
    assert next(row for row in board if row["id"] == assessment["id"])["can_act"] is False

    other = as_user(ra, DEWI, roles=("bcm_admin",))
    assert other.get(url).json["can_act_for_signer"] is True
    assert on_behalf(other, assessment).status_code == 200


def test_bcm_changes_the_signer_of_the_waiting_step(ra, mails):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")
    act(ra, assessment, "approve")  # Alan, Prepared by: Rina's step is up
    url = f"{ASSESSMENTS}/{assessment['id']}/change-signer"
    stand_in = make_user({"email": "stand.in@example.co.id", "name": "Stand In"})
    no_access = make_user({"email": "viewer@example.co.id", "name": "Viewer"}, roles=())

    assert ra.post(url, json={"user_id": stand_in.id, "reason": "x"}).status_code == 403
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assert admin.post(url, json={}).json["details"] == {
        "user_id": "Pick the new signer.",
        "reason": "Say why the step moves to someone else.",
    }
    rina = make_user(RINA).id
    same = admin.post(url, json={"user_id": rina, "reason": "x"})
    assert same.json["details"] == {"user_id": "This user already signs the step."}
    nobody = admin.post(url, json={"user_id": no_access.id, "reason": "x"})
    assert nobody.json["details"] == {"user_id": "Pick a user with RA access."}

    moved = admin.post(url, json={"user_id": stand_in.id, "reason": "Rina is on leave."})
    assert moved.status_code == 200, moved.json
    after = moved.json["assessment"]
    unit = next(row for row in after["signoffs"] if row["role"] == "acknowledged_by_unit")
    assert (unit["signer"]["id"], unit["name"]) == (stand_in.id, "Stand In")
    assert after["current_signoff_role"] == "acknowledged_by_unit"
    event = after["signoff_history"][-1]
    assert (event["action"], event["for_user"], event["to_user"], event["comment"]) == (
        "reassigned",
        RINA["name"],
        "Stand In",
        "Rina is on leave.",
    )
    assert mails[-1]["subject"].startswith("You sign")
    assert set(mails[-1]["to"]) == {"stand.in@example.co.id", RINA["email"]}

    # Rina's history shows the step taken from her; the stand-in now approves it.
    history = as_user(ra, RINA).get("/api/ra/approvals/history?action=reassigned").json["items"]
    assert [row["to_user"] for row in history] == ["Stand In"]
    assert act(as_user(ra, RINA), assessment, "approve").status_code == 403
    stand = as_user(ra, {"email": "stand.in@example.co.id", "name": "Stand In"})
    assert act(stand, assessment, "approve").json["current_signoff_role"] == "reviewed_by"

    # Only a waiting step moves.
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assert act(admin, assessment, "return", comment="x").status_code == 200
    assert admin.post(url, json={"user_id": stand_in.id, "reason": "x"}).status_code == 409


def test_delete_only_drafts_unless_admin(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")
    url = f"{ASSESSMENTS}/{assessment['id']}"
    assert ra.get(url).json["can_delete"] is False
    assert ra.delete(url).status_code == 403
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    assert admin.delete(url).status_code == 204


def test_awaiting_me_and_status_filters(ra):
    first = complete_assessment(ra)
    other = create(ra, location_id=create_location(ra, name="Graha CIMB Niaga")["id"])
    signers = ho_signers()
    assign(ra, first, signers)
    assign(ra, other, signers)
    act(ra, first, "submit")

    def ids(client, query):
        return [row["id"] for row in client.get(f"{ASSESSMENTS}?{query}").json["items"]]

    assert ids(ra, "awaiting=me") == [first["id"]]
    assert ids(as_user(ra, RINA), "awaiting=me") == []
    assert ids(ra, "status=in_signoff") == [first["id"]]
    assert ids(ra, "status=draft") == [other["id"]]
    listed = ra.get(f"{ASSESSMENTS}?status=in_signoff").json["items"][0]
    assert (listed["status"], listed["current_signoff_role"]) == ("in_signoff", "prepared_by")

    act(as_user(ra, ALAN), first, "approve")
    assert ids(as_user(ra, RINA), "awaiting=me") == [first["id"]]
    assert ids(as_user(ra, ALAN), "awaiting=me") == []


def test_branch_sign_off_order(ra):
    location = approve_location(
        ra.post(
            "/api/ra/locations",
            json={**ADDRESS, "kind": "branch", "name": "KCP Bogor", "region": "Jabar"},
        ).json
    )
    assessment = create(ra, location_id=location["id"])
    alan, rina, budi = user_id(ALAN), user_id(RINA), user_id(BUDI)
    assign(ra, assessment, {"prepared_by": alan, "approved_by": rina, "reviewed_by": budi})
    # Rate every hazard on the branch inputs: all not applicable.
    inputs = ("historical", "probability", "residual_monetary", "residual_human",
              "residual_reputation", "residual_infrastructure")  # fmt: skip
    ratings = [{"code": f"H{n:02d}", **dict.fromkeys(inputs, "N/A")} for n in range(1, 34)]
    url = f"{ASSESSMENTS}/{assessment['id']}"
    assert ra.put(f"{url}/ratings", json={"ratings": ratings}).json["is_complete"] is True

    assert act(ra, assessment, "submit").json["current_signoff_role"] == "prepared_by"
    assert act(ra, assessment, "approve").json["current_signoff_role"] == "approved_by"
    assert act(as_user(ra, RINA), assessment, "approve").json["current_signoff_role"] == (
        "reviewed_by"
    )
    assert act(as_user(ra, BUDI), assessment, "approve").json["status"] == "approved"


def test_copy_keeps_signers_but_not_approvals(ra):
    first = complete_assessment(ra)
    signers = ho_signers()
    assign(ra, first, signers)
    act(ra, first, "submit")
    act(ra, first, "approve")

    second = create(
        ra,
        location_id=first["location"]["id"],
        period_year=2026,
        assessment_date="2026-03-02",
        copy_from_id=first["id"],
    )
    assert second["status"] == "draft"
    assert {row["role"]: row["signer"]["id"] for row in second["signoffs"]} == signers
    assert all(row["approved_at"] is None for row in second["signoffs"])
    assert second["signoff_history"] == []


def test_reason_for_assessment(ra):
    """New building for a building's first RA, Annual review to renew a final RA; the reason
    filters the list and shows on the RA."""
    first = complete_assessment(ra)
    assert first["reason"] == "new_building"  # left out: the building has no RA yet
    location_id = first["location"]["id"]
    # Annual review and Structural change follow a final RA (as SCCA's).
    url = f"{ASSESSMENTS}/{first['id']}"
    name = first["location"]["name"]
    for reason in ("annual_review", "structural_change"):
        refused = ra.put(url, json={"reason": reason})
        assert refused.json["details"] == {"location_id": f"{name} has no final RA yet."}
    assert ra.put(url, json={"reason": "new_building"}).json["reason"] == "new_building"

    assign(ra, first, ho_signers())
    act(ra, first, "submit")
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    for _ in HO_ROLES:
        pdf = io.BytesIO(PDF)
        admin.post(
            f"{url}/approve-on-behalf",
            data={"reason": "By email", "file": (pdf, "m.pdf")},
            content_type="multipart/form-data",
        )
    assert admin.get(url).json["status"] == "approved"

    body = {
        "location_id": location_id,
        "period_year": 2026,
        "assessment_date": "2026-03-10",
        **team(),
    }
    first_again = admin.post(ASSESSMENTS, json={**body, "reason": "new_building"})
    assert first_again.json["details"] == {
        "reason": "This building already has an RA: choose another reason."
    }
    renewal = admin.post(ASSESSMENTS, json=body).json
    assert renewal["reason"] == "annual_review"  # left out: it renews the final RA
    listed = admin.get(f"{ASSESSMENTS}?reason=annual_review").json["items"]
    assert [row["id"] for row in listed] == [renewal["id"]]
    register = admin.get("/api/ra/monitoring/register?reason=new_building").json["items"]
    assert [row["approved"]["reason"] for row in register] == ["new_building"]


def test_structural_change_picks_its_renewal_date(ra):
    """Like SCCA's System change: the renewal date is required and at most a year after the
    assessment; every other reason renews a year after it."""
    building = create_location(ra)
    final_ra(ra, building["id"])  # a Structural change follows a final RA in force
    assessment = complete_assessment(ra, location_id=building["id"])  # assessed 2025-03-10
    url = f"{ASSESSMENTS}/{assessment['id']}"
    assert assessment["due_date"] == "2026-03-10"
    # Another reason can't move the date.
    assert ra.put(url, json={"due_date": "2025-09-01"}).json["due_date"] == "2026-03-10"
    late = ra.put(url, json={"reason": "structural_change", "due_date": "2026-03-11"})
    assert late.json["details"] == {
        "due_date": "Cannot be later than one year after the assessment date."
    }
    early = ra.put(url, json={"reason": "structural_change", "due_date": "2025-03-09"})
    assert early.json["details"] == {"due_date": "Cannot be before the assessment date."}
    sooner = ra.put(url, json={"reason": "structural_change", "due_date": "2025-09-01"}).json
    assert (sooner["reason"], sooner["due_date"]) == ("structural_change", "2025-09-01")
    # Back to another reason: the standard date again.
    assert ra.put(url, json={"reason": "annual_review"}).json["due_date"] == "2026-03-10"
    # "After an incident" is no longer a reason.
    assert ra.put(url, json={"reason": "after_incident"}).status_code == 422


def test_history_and_board_search(ra):
    """My history and the BCM board take a search, like SCCA's: building, its ID or the RA code."""
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")
    name = assessment["location"]["name"]
    code = assessment["location"]["code"]
    assert [
        row["action"] for row in ra.get(f"/api/ra/approvals/history?q={code}").json["items"]
    ] == ["submitted"]
    assert ra.get("/api/ra/approvals/history?q=nothing-like-this").json["items"] == []
    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    board = admin.get(f"/api/ra/approvals/board?q={name[:5]}").json["items"]
    assert [row["id"] for row in board] == [assessment["id"]]
    assert admin.get("/api/ra/approvals/board?q=nothing-like-this").json["items"] == []
    found = admin.get(f"{ASSESSMENTS}?q={code}").json["items"]
    assert [row["id"] for row in found] == [assessment["id"]]
