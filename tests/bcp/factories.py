"""Test-only builders: final BIAs written straight through the BIA models (the BIA's own submit
and approval belong to the BIA module and are not exercised here)."""

import copy
from datetime import datetime

from app.extensions import db
from app.models import (
    Application,
    BcpConfigVersion,
    BiancaAssessment,
    BiancaFunction,
    BiancaItDependency,
)
from app.services.bcp import config as bcp_config

GROUP = ("Operations, Technology, Analytics & AI", "Central Operations", "Trade Operations")


def application(code: str, name: str, rto: str | None) -> Application:
    row = db.session.scalar(db.select(Application).where(Application.application_code == code))
    if row is None:
        row = Application(application_code=code, application_name=name, rto_hours=rto)
        db.session.add(row)
        db.session.flush()
    return row


def make_final_bia(
    coordinator,
    *,
    group=GROUP,
    ref_no="BIA-2026-0001",
    finalised_at=datetime(2026, 11, 20, 9, 0),
    functions=(("Kliring", "4 hours", ()),),
    alternate=None,
    status="final",
) -> BiancaAssessment:
    """functions: (name, expected MTD, apps), apps being Applications or ("Others", rto)."""
    bia = BiancaAssessment(
        ref_no=ref_no,
        directorate=group[0],
        sub_directorate=group[1],
        org_group=group[2],
        group_description=f"{group[2]} description",
        status=status,
        finalised_at=finalised_at if status == "final" else None,
        bcm_coordinator_id=coordinator.id,
        bcm_alternate_id=alternate.id if alternate else None,
        created_by_id=coordinator.id,
    )
    for seq, (name, mtd, apps) in enumerate(functions, 1):
        category = (
            "Business Critical"
            if mtd in ("1 hour", "2 hours", "3 hours", "4 hours")
            else ("Important" if mtd in ("8 hours", "1 day") else "Others")
        )
        fn = BiancaFunction(seq=seq, name=name, expected_mtd=mtd, category=category)
        for slot, app in enumerate(apps, 1):
            if isinstance(app, Application):
                dep = BiancaItDependency(
                    seq=slot,
                    application_id=app.id,
                    application_name=app.application_name,
                    rto="6-12 hrs",
                )
            else:
                dep = BiancaItDependency(
                    seq=slot, application_name=app[0], is_other=True, rto=app[1]
                )
            fn.it_dependencies.append(dep)
        bia.functions.append(fn)
    db.session.add(bia)
    db.session.commit()
    return bia


def make_active_config(mutate) -> BcpConfigVersion:
    """Test-only: a new active BCP configuration version made from the active one with
    `mutate(payload)` applied; the old one is retired (no four-eyes publish)."""
    old = bcp_config.active_version()
    payload = copy.deepcopy(old.payload)
    mutate(payload)
    old.status, old.slot = "retired", None
    db.session.flush()
    number = int(old.code.lstrip("V")) + 1
    row = BcpConfigVersion(
        code=f"V{number}",
        name=f"Test V{number}",
        status="active",
        slot="active",
        revision=1,
        payload=payload,
        based_on_id=old.id,
        published_at=datetime(2026, 11, 29, 9, 0),
    )
    db.session.add(row)
    db.session.commit()
    return row


def sign_fixed_steps(client, version: dict) -> dict:
    """Give every fixed approval step of a draft the signed-in user (D71): a draft can't be
    published without them. Returns the version as saved."""
    steps = copy.deepcopy(version["payload"]["approval_steps"])
    if all(s.get("user_id") for s in steps if s["signer_mode"] == "fixed"):
        return version
    me = client.get("/api/me").json
    user_id = (me.get("user") or me)["id"]
    for step in steps:
        if step["signer_mode"] == "fixed":
            step["user_id"] = user_id
    response = client.put(
        f"/api/admin/bcp-config/versions/{version['code']}/parts/approval_steps",
        json={"revision": version["revision"], "value": steps},
    )
    assert response.status_code == 200, response.json
    return response.json


# A 1x1 PNG, for the lampiran images (Rencana 5).
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def complete_template(
    client, body: dict, *, rtf_lead: int | None = None, imt_lead: int | None = None
) -> dict:
    """Fill every template ver.23 tab of a BCP until it misses nothing there (Rencana 5).
    The Ketua RTF/IMT are these users (default: the coordinator); the images are stored straight
    in the database (the image API is tested on its own)."""
    from app.models import BcpAttachment, BcpPlan
    from app.services.bcp import images

    base = f"/api/bcp/plans/{body['id']}"
    me = body["coordinator"]["id"]

    def person(user_id, role=None, name="Signer"):
        row = {"user_id": user_id, "name": name, "position": "Head", "phone_mobile": "0811"}
        return {**row, "crisis_role": role} if role else row

    def put(section, value):
        nonlocal body
        response = client.put(
            f"{base}/sections/{section}", json={"revision": body["revision"], **value}
        )
        assert response.status_code == 200, response.json
        body = response.json

    site = {"building": "Graha CIMB Niaga", "address": "Jl. Jend. Sudirman Kav. 58"}
    put("locations", {"main": site, "alt": {**site, "building": "Griya Niaga 2"}})
    put(
        "teams",
        {
            "imt": [person(imt_lead or me, "lead"), person(None, "alternate", "IMT Alt")],
            "rtf": [person(rtf_lead or me, "lead"), person(None, "alternate", "RTF Alt")],
            "director": {"name": "Direktur Unit", "position": "Director"},
            "cct_head": {"name": "CCT Head", "phone": "0813"},
        },
    )
    critical = [fn for fn in body["functions"] if fn["critical"]]
    put(
        "staff",
        {
            "alt": [person(None, name="Staf Alternatif")],
            "main": [],
            "functions": [
                {"function_id": fn["id"], "min_staff": 2, "skills": "SIBS"} for fn in critical
            ],
        },
    )
    put(
        "document",
        {
            "history": [
                {
                    "version_label": h["version_label"],
                    "date": h["date"],
                    "changed_sections": h["changed_sections"],
                    "revised_by": h["revised_by"],
                }
                for h in body["history"]
            ],
            "rational": "Penyesuaian struktur organisasi terkini",
            "changes": [],
        },
    )
    plan = db.session.get(BcpPlan, body["id"])
    for purpose in images.REQUIRED:
        plan.attachments.append(
            BcpAttachment(
                purpose=purpose,
                filename=f"{purpose}.png",
                content_type="image/png",
                size=len(PNG),
                sha256="0" * 64,
                data=PNG,
            )
        )
    db.session.commit()
    return client.get(base).json
