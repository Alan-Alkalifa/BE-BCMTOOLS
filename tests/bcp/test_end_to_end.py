"""The whole flow through the API, as people do it on screen (8 Dec 2026): a coordinator creates a
BIA with a business critical function, its signers approve it until final, the coordinator
creates the BCP from it, fills it and submits it, the BCP signers approve it until final, and the
BCP downloads as PDF and Word with the BIA's locations and applications in it."""

import io
import zipfile
from io import BytesIO

from lxml import etree

from app.extensions import db
from app.models import Application, RaLocation
from app.models.bianca import constants as c
from app.services.bcp import config as bcp_config
from app.services.bcp.docx_package import text_of
from app.services.bianca import demo_manage
from tests.bcp.factories import complete_template
from tests.bcp.test_submit import BASE, PEOPLE, PICKED, save_summary
from tests.bianca.test_import import attach_org_structure
from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP = {
    "directorate": "Operations, Technology, Analytics & AI",
    "sub_directorate": "Central Operations",
    "org_group": "Settlement Operations",
}
BIA_SIGNERS = (
    {"email": "gh@example.co.id", "name": "Gina Group Head"},
    {"email": "ho@example.co.id", "name": "Hadi Head Of"},
    {"email": "bh@example.co.id", "name": "Bayu BCM Head"},
)


def _masters() -> None:
    db.session.add_all(
        [
            Application(
                application_code="CORE", application_name="Core Banking", rto_hours="2", rpo="LDB"
            ),
            RaLocation(
                name="Graha Uji",
                code="HO-0001",
                address="Jl. Uji No. 1",
                approval_status="approved",
                is_active=True,
            ),
            RaLocation(
                name="Menara Uji",
                code="HO-0002",
                address="Jl. Uji No. 2",
                approval_status="approved",
                is_active=True,
            ),
        ]
    )
    db.session.commit()


def _final_bia(client, coordinator) -> dict:
    """Create, submit and approve a BIA whose first function is business critical."""
    places = db.session.scalars(db.select(RaLocation).order_by(RaLocation.id)).all()
    apps = db.session.scalars(db.select(Application)).all()
    data = demo_manage.content(0, list(places), list(apps))
    data["group_description"] = "Settlement transaksi harian."
    # The coordinator picked on the form: the one who may create the Group's BCP.
    data["bcm_coordinator_id"] = coordinator.id
    data["functions"] = data["functions"][:1]
    data["functions"][0]["name"] = "Settlement harian"
    data["functions"][0]["expected_mtd"] = "4 hours"
    signers = [make_user(person, **GROUP) for person in BIA_SIGNERS]
    data["signoff_users"] = {
        role: user.id for role, user in zip(c.APPROVER_ROLES, signers, strict=True)
    }
    created = client.post("/api/bianca/assessments", json=data)
    assert created.status_code == 201, created.json
    bia = created.json
    attach_org_structure(client, bia["id"])
    submitted = client.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert submitted.status_code == 200, submitted.json
    for person in BIA_SIGNERS:
        sign_in(client, person)
        response = client.post(f"/api/bianca/assessments/{bia['id']}/approve", json={"note": "OK"})
        assert response.status_code == 200, response.json
    final = response.json
    assert final["status"] == "final", final["status"]
    return final


def _fill_condition_2(client, plan: dict) -> dict:
    """Kondisi 2: the systems of each business critical function, kept with its procedures."""
    k2 = next(cond for cond in plan["conditions"] if cond["code"] == "k2_system_network")
    keys = ("id", "scenario_code", "scenario_name", "procedure", "form", "pic", "functions")
    response = client.put(
        f"{BASE}/{plan['id']}/conditions/k2_system_network",
        json={
            "revision": plan["revision"],
            "rows": [{key: row[key] for key in keys} for row in k2["rows"]],
            "fields": [
                {
                    "function_id": fn["id"],
                    "values": {"core_banking": "Core Banking", "other_system": "SWIFT"},
                }
                for fn in plan["functions"]
                if fn["critical"]
            ],
        },
    )
    assert response.status_code == 200, response.json
    return response.json


def _approve_bcp(client, plan: dict, signers: dict) -> dict:
    for step in [s for s in plan["signoffs"] if s["status"] == "pending"]:
        if step["user_id"] is None:
            # A fixed signer without a user: BCM approves on their behalf with evidence.
            sign_in(client, RINA, roles=("bcm_admin",))
            response = client.post(
                f"{BASE}/{plan['id']}/approve-on-behalf",
                data={"reason": "Signed memo", "file": (BytesIO(b"%PDF-1.4\n"), "memo.pdf")},
                content_type="multipart/form-data",
            )
        else:
            user = next(u for u in signers.values() if u.id == step["user_id"])
            sign_in(client, {"email": user.email, "name": user.display_name}, roles=("viewer",))
            response = client.post(f"{BASE}/{plan['id']}/approve", json={"note": "OK"})
        assert response.status_code == 200, response.json
        plan = response.json
    return plan


def test_a_critical_bia_becomes_a_final_bcp_that_downloads_as_pdf_and_word(client):
    bcp_config.seed()
    _masters()
    coordinator = make_user(ALAN, roles=("bcm_user",), **GROUP)
    sign_in(client, ALAN, roles=("bcm_user",))

    bia = _final_bia(client, coordinator)

    # The coordinator finds the Group under Waiting to start and creates its BCP.
    sign_in(client, ALAN, roles=("bcm_user",))
    waiting = client.get("/api/bcp/eligible").json["items"]
    assert [item["bia_ref_no"] for item in waiting] == [bia["ref_no"]]
    created = client.post(BASE, json={"bia_id": bia["id"]})
    assert created.status_code == 201, created.json
    plan = created.json
    sites = plan["locations"]
    assert {sites["main"]["building"], sites["alt"]["building"]} == {"Graha Uji", "Menara Uji"}
    assert sites["main"]["address"] and sites["main"]["floor_room"]

    # Before it is final: a draft PDF only.
    draft_pdf = client.get(f"{BASE}/{plan['id']}/document.pdf")
    assert draft_pdf.status_code == 200 and "DRAFT" in draft_pdf.headers["Content-Disposition"]
    assert client.get(f"{BASE}/{plan['id']}/document.docx").status_code == 409

    signers = {
        code: make_user(person, roles=("viewer",), job_title=f"{code} title")
        for code, person in PEOPLE.items()
    }
    plan = save_summary(
        client, plan, signoff_users={code: signers[code].id for code in PICKED}
    ).json
    plan = _fill_condition_2(client, plan)
    plan = complete_template(
        client, plan, rtf_lead=signers["rtf_lead"].id, imt_lead=signers["imt_lead"].id
    )
    submitted = client.post(f"{BASE}/{plan['id']}/submit", json={"revision": plan["revision"]})
    assert submitted.status_code == 200, submitted.json

    plan = _approve_bcp(client, submitted.json, signers)
    assert plan["status"] == "final"

    sign_in(client, ALAN, roles=("bcm_user",))
    pdf = client.get(f"{BASE}/{plan['id']}/document.pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    assert "DRAFT" not in pdf.headers["Content-Disposition"]
    word = client.get(f"{BASE}/{plan['id']}/document.docx")
    assert word.status_code == 200, word.json
    with zipfile.ZipFile(io.BytesIO(word.data)) as archive:
        text = text_of(etree.fromstring(archive.read("word/document.xml")))
    # The BIA's office buildings, which the form can't replace, are in the signed document.
    for expected in (
        "Settlement Operations",
        "Settlement harian",
        "Core Banking",
        "Graha Uji",
        "Menara Uji",
    ):
        assert expected in text, expected
