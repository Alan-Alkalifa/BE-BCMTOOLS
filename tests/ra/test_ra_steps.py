"""RA sign-off steps configured like SCCA's: added, removed and reordered per version, required
or optional, who picks the signer (chosen, default, fixed, the LIC or LICOM), the roles that may
sign and the report box; the live default and fixed signers."""

import io

import pytest
from pypdf import PdfReader

from app.extensions import db
from app.models import AuditEvent, RaAssessment
from app.services.ra import reports
from tests.conftest import ALAN, make_user
from tests.ra.test_ra_api import ASSESSMENTS, LICOM
from tests.ra.test_ra_config import BCM_ADMIN, VERSIONS, draft, publish
from tests.ra.test_ra_reports import load, render
from tests.ra.test_ra_signoff import BUDI, DEWI, act, as_user, complete_assessment

SIGNERS = "/api/admin/ra-config/signers"


def step(code, label, title, **fields):
    return {"code": code, "label": label, "title": title, **fields}


STEPS = [
    step("prepared_by", "Prepared by LIC", "LIC", signer_mode="lic", report_box=1),
    step(
        "acknowledged_by_bcm", "Acknowledged by BCM Head", "BCM Head", signer_mode="fixed",
        signer_roles=["bcm_admin"], report_box=4,
    ),
    step("checked_by_risk", "Checked by Operational Risk", "Operational Risk", mandatory=False),
    step("reviewed_by", "Reviewed by LICOM", "LICOM", signer_mode="licom", report_box=3),
    step(
        "acknowledged_by_unit", "Acknowledged by Unit head", "Unit head", signer_mode="default",
        report_box=2,
    ),
]  # fmt: skip


@pytest.fixture
def admin(signed_in):
    from tests.ra.ra_seed import seed_ra_formula

    seed_ra_formula()
    seed_ra_formula("branch")
    return as_user(signed_in, ALAN, BCM_ADMIN)


def test_steps_are_checked(admin):
    code = draft(admin)["code"]
    url = f"{VERSIONS}/{code}/steps"

    def errors(steps, kind="head_office"):
        response = admin.put(f"{url}?kind={kind}", json={"steps": steps})
        assert response.status_code == 422, response.json
        return response.json["details"]

    assert errors([STEPS[0], {**STEPS[3], "code": "prepared_by"}]) == {
        "steps": "Use each step code once."
    }
    assert errors([STEPS[0], {**STEPS[3], "report_box": 1}]) == {
        "steps": "Put one step in each report box."
    }
    assert errors([STEPS[0], STEPS[2]]) == {
        "steps.1.mandatory": "The last step is always required."
    }
    assert errors([{**STEPS[1], "signer_roles": ["nobody"]}]) == {
        "steps.0.signer_roles": "Unknown roles: nobody."
    }
    assert errors([STEPS[0], {**STEPS[3], "signer_mode": "lic"}]) == {
        "steps.1.signer_mode": "The LIC signs one step only."
    }
    assert "steps.0.code" in errors([{**STEPS[0], "code": "Prepared By"}])
    assert errors([{**STEPS[1], "condition": "building_pending"}]) == {
        "steps": "Keep at least one step that always signs."
    }
    assert "steps.0.condition" in errors([{**STEPS[1], "condition": "sometimes"}])
    # RA Branch has three boxes on its report.
    branch = draft(admin, kind="branch")["code"]
    response = admin.put(
        f"{VERSIONS}/{branch}/steps?kind=branch", json={"steps": [{**STEPS[1], "report_box": 4}]}
    )
    assert response.json["details"] == {"steps.0.report_box": "The report has 3 sign-off boxes."}

    # The building approver: a step that signs only while the building waits for approval.
    approver = step(
        "building_check", "Checked by", "Building approver", condition="building_pending"
    )
    # It always signs first: sent last, it is stored first.
    saved = admin.put(url, json={"steps": [*STEPS, approver]})
    assert saved.status_code == 200, saved.json
    assert saved.json["signoff_steps"][0]["code"] == "building_check"
    assert [row["code"] for row in saved.json["signoff_steps"][1:]] == [r["code"] for r in STEPS]
    # The last step is the last one that always signs, so an optional approver sent last is fine.
    optional = admin.put(url, json={"steps": [*STEPS, {**approver, "mandatory": False}]})
    assert optional.status_code == 200, optional.json
    last = {**STEPS[-1], "mandatory": False}
    refused = admin.put(url, json={"steps": [*STEPS[:-1], last, approver]})
    assert refused.json["details"] == {
        f"steps.{len(STEPS) - 1}.mandatory": "The last step is always required."
    }

    saved = admin.put(url, json={"steps": STEPS})
    assert saved.status_code == 200, saved.json
    assert [row["code"] for row in saved.json["signoff_steps"]] == [row["code"] for row in STEPS]
    assert saved.json["signoff_roles"] == [row["code"] for row in STEPS]
    assert saved.json["default_steps"][0]["code"] == "building_approval"
    assert saved.json["default_steps"][1]["signer_mode"] == "lic"
    changes = admin.get(f"{VERSIONS}/{code}/diff").json["changes"]
    parts = {(row["item"], row["field"]) for row in changes if row["part"] == "Sign-off steps"}
    assert ("checked_by_risk", "Title") in parts and ("acknowledged_by_bcm", "Signer") in parts


def test_configured_steps_run_the_sign_off(admin):
    version = draft(admin)
    assert (
        admin.put(f"{VERSIONS}/{version['code']}/steps", json={"steps": STEPS}).status_code == 200
    )
    publish(admin, admin.get(f"{VERSIONS}/{version['code']}").json)
    dewi = make_user(DEWI, BCM_ADMIN)
    budi = make_user(BUDI)

    # The default and fixed steps of the active version, with their live signer.
    assert [row["code"] for row in admin.get(SIGNERS).json["items"]] == [
        "acknowledged_by_bcm",
        "acknowledged_by_unit",
    ]
    assert admin.put(f"{SIGNERS}/prepared_by", json={"user_id": budi.id}).json["details"] == {
        "step": "Not a default or fixed step of the active or draft version."
    }
    # The fixed step is signed by a BCM admin.
    wrong = admin.put(f"{SIGNERS}/acknowledged_by_bcm", json={"user_id": budi.id})
    assert wrong.json["details"] == {
        "user_id": "Acknowledged by BCM Head is signed by a user with the role bcm_admin."
    }
    fixed = admin.put(f"{SIGNERS}/acknowledged_by_bcm", json={"user_id": dewi.id})
    assert fixed.status_code == 200 and fixed.json["signer"]["display_name"] == DEWI["name"]
    assert (
        admin.put(f"{SIGNERS}/acknowledged_by_unit", json={"user_id": budi.id}).status_code == 200
    )
    assert db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.signer_default_changed")
    ).all()

    # A new RA: the LIC (Alan, who makes it) and LICOM sign their steps, the default and fixed
    # signers are filled in.
    assessment = complete_assessment(admin)
    url = f"{ASSESSMENTS}/{assessment['id']}"
    names = {row["role"]: row["name"] for row in assessment["signoffs"]}
    assert names == {
        "prepared_by": ALAN["name"],
        "reviewed_by": LICOM["name"],
        "acknowledged_by_unit": BUDI["name"],
        "acknowledged_by_bcm": DEWI["name"],
    }
    # The fixed signer isn't picked on the RA; the default one can be changed.
    locked = admin.put(
        url, json={"signoffs": [{"role": "acknowledged_by_bcm", "signer_id": budi.id}]}
    )
    assert locked.json["details"] == {
        "signoffs.acknowledged_by_bcm": "Signed by the fixed signer BCM sets in RA configuration."
    }
    unit = [{"role": "acknowledged_by_unit", "signer_id": budi.id}]
    assert admin.put(url, json={"signoffs": unit}).status_code == 200

    # Without a fixed signer who may sign, Submit names the step.
    admin.put(f"{SIGNERS}/acknowledged_by_bcm", json={"user_id": None})
    missing = act(admin, assessment, "submit")
    assert missing.json["details"] == {
        "signoffs.acknowledged_by_bcm": "Acknowledged by BCM Head has no fixed signer who can"
        " sign. Ask BCM to set one in Administration > RA configuration > Sign-off steps."
    }
    admin.put(f"{SIGNERS}/acknowledged_by_bcm", json={"user_id": dewi.id})

    # The optional step without a signer is skipped; the others sign in the configured order.
    submitted = act(admin, assessment, "submit")
    assert submitted.status_code == 200, submitted.json
    assert submitted.json["current_signoff_role"] == "prepared_by"
    order = []
    for person, roles in ((ALAN, BCM_ADMIN), (DEWI, BCM_ADMIN), (LICOM, ()), (BUDI, ())):
        client = as_user(admin, person, roles or ("bcm_user",))
        order.append(client.get(url).json["current_signoff_role"])
        assert act(client, assessment, "approve").status_code == 200
    assert order == ["prepared_by", "acknowledged_by_bcm", "reviewed_by", "acknowledged_by_unit"]
    assert as_user(admin, ALAN, BCM_ADMIN).get(url).json["status"] == "approved"

    # The Excel report puts each step in its box; the PDF shows the skipped step as not required.
    front = load(render(assessment["id"], "xlsx").data)["LRP (front)"]
    assert DEWI["name"] in front["N17"].value and BUDI["name"] in front["G17"].value
    assert LICOM["name"] in front["K17"].value
    text = "".join(
        page.extract_text()
        for page in PdfReader(io.BytesIO(render(assessment["id"], "pdf").data)).pages
    )
    assert "Checked by Operational Risk," in text and "Not required" in text
    data = reports.build_report_data(db.session.get(RaAssessment, assessment["id"]))
    skipped = {row.role: row.skipped for row in data.signoffs}
    assert skipped["checked_by_risk"] is True and skipped["prepared_by"] is False


def test_signers_need_sign_in(client):
    assert client.get(SIGNERS).status_code == 401
