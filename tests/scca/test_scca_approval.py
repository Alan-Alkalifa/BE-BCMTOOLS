import io
import zipfile

import openpyxl
import pytest
from pypdf import PdfReader

from app.models.scca import SIGNOFF_ROLES
from app.services.auth import users
from app.services.scca import notifications
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import (
    SAMPLE_APPLICATION,
    SAMPLE_RATINGS,
    SAMPLE_RECOVERY,
    create_signers,
    signer_claims,
)

ANSWERS = [
    {"code": code, "rating": rating, "justification": f"Rated {rating} for {code}."}
    for code, rating in SAMPLE_RATINGS.items()
]
# The contributor is the IT support (every submitted SCCA needs one).
IT_SUPPORT = {"email": "it.support@example.co.id", "name": "Ika IT Support"}


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        notifications,
        "send_mail",
        lambda to, subject, html, **kw: (
            sent.append({"to": to, "subject": subject, "html": html}) or True
        ),
    )
    return sent


def it_support_id() -> int:
    return make_user(IT_SUPPORT, department="IT Application").id


def create(client, **fields) -> dict:
    """A draft with the sample application, every rating and every recovery block, and the IT
    support as contributor."""
    response = client.post(
        "/api/scca/assessments",
        json={
            **SAMPLE_APPLICATION,
            "answers": ANSWERS,
            "recovery_values": SAMPLE_RECOVERY,
            "contributor_id": it_support_id(),
            **fields,
        },
    )
    assert response.status_code == 201, response.json
    return response.json


def url(assessment: dict, action: str = "") -> str:
    return f"/api/scca/assessments/{assessment['id']}" + (f"/{action}" if action else "")


def ready(client, **fields) -> dict:
    """A complete draft with every sign-off step assigned and the IT support as contributor."""
    draft = create(client, **fields)
    response = client.put(url(draft), json={"signoffs": create_signers()})
    assert response.status_code == 200, response.json
    return response.json


def as_signer(client, role: str):
    sign_in(client, signer_claims(role))


def rina_user():
    return make_user(RINA)


# --- access and contributor ----------------------------------------------------------------


def test_only_assessor_contributor_signers_and_admins_can_open(signed_in):
    rina = rina_user()
    draft = create(signed_in)
    assert draft["permissions"]["can_edit"] is True
    assert draft["assessor_user"]["display_name"] == "Alan Alkalifa"

    sign_in(signed_in, RINA)
    assert signed_in.get(url(draft)).status_code == 403
    assert signed_in.get("/api/scca/assessments").json["total"] == 0
    assert signed_in.get(url(draft, "report.pdf")).status_code == 403

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    admin_view = signed_in.get(url(draft)).json
    assert admin_view["permissions"]["can_edit"] is False
    assert admin_view["permissions"]["can_view"] is True

    sign_in(signed_in, ALAN)
    signed_in.put(url(draft), json={"signoffs": [{"role": "bcm_reviewer", "user_id": rina.id}]})
    sign_in(signed_in, RINA)
    signer_view = signed_in.get(url(draft)).json
    assert signer_view["permissions"]["can_view"] is True
    assert signer_view["permissions"]["can_edit"] is False
    assert signed_in.put(url(draft), json={"country": "ID"}).status_code == 403


def test_assessor_adds_one_contributor_who_can_edit(signed_in):
    rina = rina_user()
    draft = create(signed_in, contributor_id=rina.id)
    assert draft["contributor"]["display_name"] == "Rina"
    assert draft["contributor_id"] == rina.id

    sign_in(signed_in, RINA)
    view = signed_in.get(url(draft)).json
    assert view["permissions"]["can_edit"] is True
    assert view["permissions"]["can_set_contributor"] is False
    assert signed_in.get("/api/scca/assessments").json["total"] == 1
    saved = signed_in.put(url(draft), json={"country": "Indonesia", "contributor_id": rina.id})
    assert saved.status_code == 200
    assert signed_in.put(url(draft, "answers"), json={"answers": ANSWERS}).status_code == 200

    other = make_user({"email": "other@example.co.id", "name": "Other"})
    response = signed_in.put(url(draft), json={"contributor_id": other.id})
    assert response.status_code == 422
    assert "Only the assessor" in response.json["details"]["contributor_id"]

    sign_in(signed_in, ALAN)
    alan = users.get_by_username(ALAN["email"])
    response = signed_in.put(url(draft), json={"contributor_id": alan.id})
    assert response.json["details"]["contributor_id"] == "The assessor is already an editor."
    assert signed_in.put(url(draft), json={"contributor_id": 999}).status_code == 422
    cleared = signed_in.put(url(draft), json={"contributor_id": None}).json
    assert cleared["contributor"] is None


# --- approval flow -------------------------------------------------------------------------


def test_submit_needs_ratings_and_every_signer(signed_in, mails):
    incomplete = create(signed_in, answers=ANSWERS[:3])
    response = signed_in.post(url(incomplete, "submit"))
    assert response.status_code == 422
    assert set(response.json["details"]) == {"answers", "signoffs"}
    assert "BCM Reviewer" in response.json["details"]["signoffs"]
    assert mails == []


def test_full_sequential_approval(signed_in, mails):
    draft = ready(signed_in)
    submitted = signed_in.post(url(draft, "submit")).json
    assert submitted["status"] == "in_approval"
    assert submitted["pending_role"] == "system_user_lead"
    assert submitted["email_sent"] is True
    assert mails[-1]["to"] == ["kurniawati@example.co.id"]
    assert "Approval needed" in mails[-1]["subject"]
    assert f"/scca/{draft['id']}?tab=result" in mails[-1]["html"]
    assert [s["status"] for s in submitted["signoffs"]] == ["pending"] * 9

    # Locked while in approval.
    assert signed_in.put(url(draft), json={"country": "X"}).status_code == 409
    assert signed_in.put(url(draft, "answers"), json={"answers": ANSWERS}).status_code == 409

    # Only the current step's user can decide.
    as_signer(signed_in, "it_support_pic")
    assert signed_in.post(url(draft, "approve")).status_code == 403
    waiting = signed_in.get("/api/scca/assessments?waiting=1").json
    assert waiting["total"] == 0

    for index, role in enumerate(SIGNOFF_ROLES):
        as_signer(signed_in, role)
        waiting = signed_in.get("/api/scca/assessments?waiting=1").json
        assert [item["id"] for item in waiting["items"]] == [draft["id"]]
        assert waiting["items"][0]["waiting_for_me"] is True
        body = signed_in.post(url(draft, "approve"), json={"note": f"OK {role}"}).json
        assert body["signoffs"][index]["status"] == "approved"
        assert body["signoffs"][index]["decision_note"] == f"OK {role}"

    assert body["status"] == "final"
    assert body["pending_role"] is None
    assert body["finalised_at"]
    assert body["permissions"]["can_edit"] is False
    assert mails[-1]["subject"].startswith("Approved:")
    assert mails[-1]["to"] == ["alan@example.co.id", "it.support@example.co.id"]
    assert [e["action"] for e in body["events"]] == ["submitted", *["approved"] * 9, "finalised"]
    assert len(mails) == 1 + 8 + 1

    # The reports carry the decisions.
    workbook = signed_in.get(url(draft, "report.xlsx")).data
    result = openpyxl.load_workbook(io.BytesIO(workbook), data_only=True)["SCC_Result"]
    assert result["E40"].value.startswith("Approved ")
    assert result["L48"].value.startswith("Approved ")
    assert result["E42"].value == "Name: Kurniawati"
    assert result["E44"].value == "Designation: CCBD Head"
    pdf = PdfReader(io.BytesIO(signed_in.get(url(draft, "report.pdf")).data))
    text = "\n".join(page.extract_text() for page in pdf.pages)
    assert "Reviewed by BCM Reviewer" in text
    assert "Bima Reviewer" in text
    assert "Approved" in text


def test_reject_returns_to_draft_and_resubmit_starts_again(signed_in, mails):
    rina = rina_user()
    draft = ready(signed_in)
    signed_in.put(url(draft), json={"contributor_id": rina.id})
    signed_in.post(url(draft, "submit"))
    as_signer(signed_in, "system_user_lead")
    signed_in.post(url(draft, "approve"))
    as_signer(signed_in, "it_support_pic")

    response = signed_in.post(url(draft, "reject"), json={"note": "  "})
    assert response.status_code == 422
    body = signed_in.post(url(draft, "reject"), json={"note": "RTO is wrong"}).json
    assert body["status"] == "draft"
    assert body["signoffs"][1]["status"] == "rejected"
    assert body["signoffs"][1]["decision_note"] == "RTO is wrong"
    assert mails[-1]["subject"].startswith("Rejected:")
    assert mails[-1]["to"] == ["alan@example.co.id", "rina@example.co.id"]
    assert "RTO is wrong" in mails[-1]["html"]

    # A rejected draft reads Need revision until a change is saved, then In revision, until
    # it is resubmitted; the two never show together.
    assert (body["revision_state"], body["need_revision"], body["in_revision"]) == (
        "need_revision",
        True,
        False,
    )
    sign_in(signed_in, RINA)

    def listed():
        rows = signed_in.get("/api/scca/assessments?mine=1&status=draft").json["items"]
        monitoring = signed_in.get("/api/scca/monitoring/overview").json["cards"]
        register = {
            status: signed_in.get(f"/api/scca/monitoring/register?status={status}").json["total"]
            for status in ("need_revision", "in_revision")
        }
        # Monitoring agrees with Manage, and counts the draft in one state only.
        state = rows[0]["revision_state"]
        assert register == {
            "need_revision": int(state == "need_revision"),
            "in_revision": int(state == "in_revision"),
        }
        assert (monitoring["need_revision"], monitoring["in_revision"]) == (
            register["need_revision"],
            register["in_revision"],
        )
        return [(row["id"], row["revision_state"], row["in_revision"]) for row in rows]

    assert listed() == [(draft["id"], "need_revision", False)]
    # A comment is not a change.
    signed_in.post(url(draft, "comments"), json={"body": "Looking at it", "tab": "details"})
    assert listed() == [(draft["id"], "need_revision", False)]
    assert signed_in.put(url(draft), json={"vendor_name": "Revised Vendor"}).status_code == 200
    assert listed() == [(draft["id"], "in_revision", True)]
    record = signed_in.get(url(draft)).json
    assert (record["need_revision"], record["in_revision"]) == (False, True)
    again = signed_in.post(url(draft, "submit")).json
    assert again["pending_role"] == "system_user_lead"
    assert {s["status"] for s in again["signoffs"]} == {"pending"}
    assert (again["revision_state"], again["in_revision"]) == (None, False)


def test_there_is_no_recall_once_submitted(signed_in, mails):
    """Only an approver's rejection returns a submitted SCCA to draft."""
    draft = ready(signed_in)
    body = signed_in.post(url(draft, "submit")).json
    assert "can_recall" not in body["permissions"]
    assert signed_in.post(url(draft, "recall"), json={"note": "Fix A3"}).status_code == 404
    assert signed_in.get(url(draft)).json["status"] == "in_approval"


def test_email_failure_does_not_block(signed_in, monkeypatch):
    def fail(*_args):
        raise RuntimeError("Graph unavailable")

    monkeypatch.setattr(notifications, "send_mail", fail)
    draft = ready(signed_in)
    response = signed_in.post(url(draft, "submit"))
    assert response.status_code == 200
    assert response.json["status"] == "in_approval"
    assert response.json["email_sent"] is False


# --- comments ------------------------------------------------------------------------------


def comment(client, assessment, tab, body="Please check"):
    return client.post(url(assessment, "comments"), json={"tab": tab, "body": body})


def approve_until(client, assessment, role):
    """Approve every step before `role`."""
    for step in SIGNOFF_ROLES[: SIGNOFF_ROLES.index(role)]:
        as_signer(client, step)
        assert client.post(url(assessment, "approve")).status_code == 200


def test_comments_follow_the_reviewer_rule(signed_in, mails):
    draft = ready(signed_in)
    assert comment(signed_in, draft, "result").status_code == 409  # not in approval yet
    signed_in.post(url(draft, "submit"))

    # Before the BCM reviewer step, even the BCM reviewer comments on Result only.
    as_signer(signed_in, "bcm_reviewer")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]
    assert comment(signed_in, draft, "details").status_code == 403

    approve_until(signed_in, draft, "bcm_reviewer")
    as_signer(signed_in, "bcm_reviewer")
    view = signed_in.get(url(draft)).json
    assert view["permissions"]["comment_tabs"] == [
        "details",
        "rating",
        "interdependencies",
        "recovery",
        "result",
    ]
    for tab in ("details", "rating", "interdependencies", "recovery", "result"):
        assert comment(signed_in, draft, tab, f"Reviewer on {tab}").status_code == 201

    # Every other signer: Result and sign-off only.
    as_signer(signed_in, "enterprise_architecture")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]
    for tab in ("details", "rating", "interdependencies", "recovery"):
        assert comment(signed_in, draft, tab).status_code == 403
    assert comment(signed_in, draft, "result", "EA note").status_code == 201

    body = comment(signed_in, draft, "result", "Answered").json
    assert comment(signed_in, draft, "result", "   ").status_code == 422
    assert comment(signed_in, draft, "other").status_code == 422

    # The assessor reads the comments but cannot add any, on any tab.
    sign_in(signed_in, ALAN)
    view = signed_in.get(url(draft)).json
    assert view["permissions"]["comment_tabs"] == [] and len(view["comments"]) == 7
    refused = comment(signed_in, draft, "result")
    assert refused.status_code == 403 and "read the review comments" in refused.json["message"]

    comments = body["comments"]
    assert [(c["tab"], c["author_role"]) for c in comments] == [
        ("details", "bcm_reviewer"),
        ("rating", "bcm_reviewer"),
        ("interdependencies", "bcm_reviewer"),
        ("recovery", "bcm_reviewer"),
        ("result", "bcm_reviewer"),
        ("result", "enterprise_architecture"),
        ("result", "enterprise_architecture"),
    ]
    assert comments[0]["author"] == "Bima Reviewer"

    # After the BCM reviewer approves, they are back to Result only.
    as_signer(signed_in, "bcm_reviewer")
    signed_in.post(url(draft, "approve"))
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]

    sign_in(signed_in, RINA)
    assert comment(signed_in, draft, "result").status_code == 403


def test_one_person_on_two_steps_comments_as_the_step_whose_turn_it_is(signed_in, mails):
    """Someone who is both IT Support PIC and BCM reviewer comments on Result only during the
    other steps, and on every tab only at the BCM reviewer step."""
    signers = create_signers()
    pic = next(row["user_id"] for row in signers if row["role"] == "it_support_pic")
    signers = [{**row, "user_id": pic} if row["role"] == "bcm_reviewer" else row for row in signers]
    draft = create(signed_in)
    signed_in.put(url(draft), json={"signoffs": signers})
    signed_in.post(url(draft, "submit"))

    as_signer(signed_in, "it_support_pic")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]
    assert comment(signed_in, draft, "details").status_code == 403

    approve_until(signed_in, draft, "it_support_pic")
    as_signer(signed_in, "it_support_pic")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]
    signed_in.post(url(draft, "approve"))  # IT Support PIC step done; now the BCM reviewer step
    assert len(signed_in.get(url(draft)).json["permissions"]["comment_tabs"]) == 5
    assert comment(signed_in, draft, "details").status_code == 201


def test_bcm_reviewer_is_in_the_pdf_but_not_the_workbook(signed_in):
    from tests.scca.test_scca_reports import finalise

    draft = ready(signed_in)
    finalise(draft["id"])
    data = signed_in.get(url(draft, "report.xlsx")).data
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert "Bima" not in archive.read("xl/worksheets/sheet5.xml").decode()


def test_other_tabs_save_even_if_the_application_tab_is_incomplete(signed_in, mails):
    """An older assessment can miss a header field or a CIM reference. Saving Recovery or
    sign-offs must still work; submitting is what reports the gaps."""
    from app.extensions import db
    from app.models import SccaAssessment

    draft = ready(signed_in)
    row = db.session.get(SccaAssessment, draft["id"])
    row.contributor, row.it_support = None, None  # optional: not a gap
    row.vendor_name = None
    row.override_type, row.override_category, row.cim_ref_no = "downgrade", "Important", None
    row.justification = "Legacy"
    db.session.commit()

    recovery = {
        "customer_facing": True,
        "recovery_values": [{"kind": "current_it", "availability_sla": "99.5", "rto": "2"}],
    }
    assert signed_in.put(url(draft), json=recovery).status_code == 200
    assert signed_in.put(url(draft), json={"signoffs": create_signers()}).status_code == 200

    response = signed_in.post(url(draft, "submit"))
    assert response.status_code == 422
    assert response.json["details"]["application"] == "Complete the Application tab: vendor."
    assert "CIM / MKK / RA" not in response.json["details"]["override"]
    assert "Required for an upgrade or downgrade." in response.json["details"]["override"]

    # The Application tab itself still checks the whole header.
    header = {**SAMPLE_APPLICATION, "country": None}
    assert signed_in.put(url(draft), json=header).json["details"] == {"country": "Required."}


# --- roles ---------------------------------------------------------------------------------


def test_contributor_and_signers_need_a_role_with_scca_access(signed_in):
    nobody = make_user(RINA, roles=[])
    response = signed_in.post(
        "/api/scca/assessments",
        json={**SAMPLE_APPLICATION, "contributor_id": nobody.id},
    )
    assert response.status_code == 422
    assert "no SCCA access" in response.json["details"]["contributor_id"]

    draft = create(signed_in)
    response = signed_in.put(
        url(draft), json={"signoffs": [{"role": "bcm_reviewer", "user_id": nobody.id}]}
    )
    assert response.status_code == 422
    assert "no SCCA access" in response.json["details"]["signoffs.0.user_id"]

    make_user(RINA, roles=["viewer"])
    ok = signed_in.put(
        url(draft), json={"signoffs": [{"role": "bcm_reviewer", "user_id": nobody.id}]}
    )
    assert ok.status_code == 200


def test_a_signer_whose_role_is_removed_loses_access(signed_in):
    draft = ready(signed_in)
    as_signer(signed_in, "system_user_lead")
    assert signed_in.get(url(draft)).status_code == 200
    sign_in(signed_in, signer_claims("system_user_lead"), roles=[])
    assert signed_in.get(url(draft)).status_code == 403


def test_viewers_cannot_create_or_download(signed_in):
    sign_in(signed_in, ALAN, roles=["viewer"])
    assert signed_in.post("/api/scca/assessments", json=SAMPLE_APPLICATION).status_code == 403
    # Looking up the application master is open to every SCCA user.
    assert signed_in.get("/api/scca/applications").status_code == 200
    assert signed_in.get("/api/scca/assessments/1/report.pdf").status_code == 403


def test_comments_on_every_tab_is_a_live_setting(signed_in, mails):
    """Turning it on for a step reaches an SCCA already in approval at that step."""
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    as_signer(signed_in, "system_user_lead")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    steps = signed_in.get("/api/admin/settings/scca/step-comments").json["items"]
    assert {row["code"]: row["comments_all_tabs"] for row in steps}["bcm_reviewer"] is True
    turned = signed_in.put(
        "/api/admin/settings/scca/step-comments/system_user_lead", json={"comments_all_tabs": True}
    )
    assert turned.status_code == 200 and turned.json["comments_all_tabs"] is True

    as_signer(signed_in, "system_user_lead")
    assert len(signed_in.get(url(draft)).json["permissions"]["comment_tabs"]) == 5
    assert comment(signed_in, draft, "rating", "C1 looks high").status_code == 201

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    signed_in.put(
        "/api/admin/settings/scca/step-comments/system_user_lead", json={"comments_all_tabs": False}
    )
    as_signer(signed_in, "system_user_lead")
    assert signed_in.get(url(draft)).json["permissions"]["comment_tabs"] == ["result"]


def test_submit_needs_every_justification_country_vendor_and_contributor(signed_in, mails):
    answers = [
        {**row, "justification": ""} if row["code"] in {"C2", "I4"} else row for row in ANSWERS
    ]
    draft = ready(signed_in, answers=answers)
    problems = signed_in.post(url(draft, "submit")).json["details"]
    assert problems["answers"] == "Write the justification of every rating: C2, I4."
    missing = signed_in.post(
        "/api/scca/assessments",
        json={
            **SAMPLE_APPLICATION,
            "application_code": "NEWAPP",
            "country": "",
            "vendor_name": None,
        },
    )
    assert missing.json["details"] == {"country": "Required.", "vendor_name": "Required."}


def test_the_cimbn_block_follows_the_configured_standard(signed_in):
    from app.extensions import db
    from app.services.scca.formula import active_version

    version = active_version()
    critical = next(row for row in version.recovery_standards if row.category == "Critical")
    critical.rpo, critical.ha = "LST", "Yes (Prod)"
    critical.dr_capacity, critical.dr_type = "50", "Hot DR"
    db.session.commit()

    draft = create(signed_in)  # the sample rates Critical
    cimbn = next(row for row in draft["recovery_values"] if row["kind"] == "cimbn_standard")
    assert (cimbn["availability_sla"], cimbn["rto"]) == ("99.5", "2")
    assert (cimbn["ha"], cimbn["dr_capacity"], cimbn["dr_type"]) == ("Yes (Prod)", "50", "Hot DR")
    assert cimbn["rpo"] == "LST"

    sent = [
        {**row, "dr_type": "Cold DR", "dr_capacity": "10", "rpo": "LDB"}
        if row["kind"] == "cimbn_standard"
        else row
        for row in SAMPLE_RECOVERY
    ]
    saved = signed_in.put(url(draft), json={"recovery_values": sent}).json
    cimbn = next(row for row in saved["recovery_values"] if row["kind"] == "cimbn_standard")
    # Read-only: what a client sends is replaced, every field.
    assert (cimbn["dr_type"], cimbn["dr_capacity"], cimbn["rpo"]) == ("Hot DR", "50", "LST")

    # A value the standard doesn't set is empty, and doesn't hold up the submit: the block
    # isn't the assessor's to fill in.
    critical.dr_type = None
    db.session.commit()
    saved = signed_in.put(url(draft), json={"recovery_values": sent}).json
    cimbn = next(row for row in saved["recovery_values"] if row["kind"] == "cimbn_standard")
    assert cimbn["dr_type"] is None
    from app.models import SccaAssessment
    from app.services.scca.approval import recovery_missing

    assert recovery_missing(db.session.get(SccaAssessment, draft["id"])) == []
