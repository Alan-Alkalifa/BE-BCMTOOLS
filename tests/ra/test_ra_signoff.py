"""The RA sign-off workflow: assign signers, submit, approve in order, return with a comment."""

import pytest

from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, approve_location, sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location, user_id

BUDI = {"email": "budi@example.co.id", "name": "Budi"}
DEWI = {"email": "dewi@example.co.id", "name": "Dewi"}
ADMIN = {"email": "bcm@example.co.id", "name": "BCM Admin"}
HO_ROLES = ("prepared_by", "acknowledged_by_unit", "reviewed_by", "acknowledged_by_bcm")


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
            f"signoffs.{role}": "Choose who signs this role."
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
    locked = ra.put(url, json={"lic_phone": "0800"})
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
    assert (
        dewi.put(url, json={"lic_phone": "X"})
        .json["details"]["status"]
        .startswith("This assessment is approved")
    )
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
    assert returned["can_edit"] is True
    listed = rina.get(ASSESSMENTS).json["items"][0]
    assert (listed["status"], listed["is_returned"]) == ("draft", True)
    assert all(row["approved_at"] is None for row in returned["signoffs"])
    # Signers stay assigned.
    assert all(row["signer"] for row in returned["signoffs"])

    alan = as_user(ra, ALAN)
    assert alan.put(url, json={"lic_phone": "0812"}).status_code == 200
    resubmitted = act(alan, assessment, "submit").json
    assert resubmitted["status"] == "in_signoff"
    assert resubmitted["current_signoff_role"] == "prepared_by"
    assert resubmitted["returned_comment"] is None
    history = [(e["action"], e["role"], e["comment"]) for e in resubmitted["signoff_history"]]
    assert history == [
        ("submitted", None, None),
        ("approved", "prepared_by", None),
        ("returned", "acknowledged_by_unit", "Floor wardens are out of date."),
        ("submitted", None, None),
    ]


def test_admin_acts_for_the_signer_and_can_reopen(ra):
    assessment = complete_assessment(ra)
    assign(ra, assessment, ho_signers())
    act(ra, assessment, "submit")

    admin = as_user(ra, ADMIN, roles=("bcm_admin",))
    for _ in HO_ROLES:
        assert act(admin, assessment, "approve").status_code == 200
    approved = admin.get(f"{ASSESSMENTS}/{assessment['id']}").json
    assert approved["status"] == "approved"
    prepared = next(row for row in approved["signoffs"] if row["role"] == "prepared_by")
    assert (prepared["name"], prepared["approved_by"]) == (ALAN["name"], ADMIN["name"])

    assert approved["can_return"] is True
    reopened = act(admin, assessment, "return", comment="Building renovated.").json
    assert reopened["status"] == "draft"
    assert reopened["approved_at"] is None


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
