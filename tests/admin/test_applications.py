"""The application master: Administration > Applications and how SCCA uses it."""

from app.extensions import db
from app.models import Application, AuditEvent
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.scca.scca_seed import add_application, give_final, open_scope
from tests.scca.test_scca_approval import (
    create,
    mails,  # noqa: F401
    url,
)
from tests.scca.test_scca_workflow import final_scca


def test_admins_add_edit_and_deactivate_applications(signed_in):
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    created = signed_in.post(
        "/api/applications",
        json={
            "application_code": " hris ",
            "application_name": "HR Information System",
            "category": "Necessary",
            "rto_hours": "48",
            "rpo": "LDB",
        },
    )
    assert created.status_code == 201, created.json
    body = created.json
    assert body["application_code"] == "HRIS" and body["is_active"] is True
    assert body["final_assessment"] is None and body["in_use"] is False

    again = signed_in.post(
        "/api/applications", json={"application_code": "HRIS", "application_name": "Again"}
    )
    assert again.status_code == 422
    assert "already exists" in again.json["details"]["application_code"]

    bad = signed_in.patch(f"/api/applications/{body['id']}", json={"rto_hours": "5000"})
    assert bad.status_code == 422 and "rto_hours" in bad.json["details"]
    bad = signed_in.patch(f"/api/applications/{body['id']}", json={"rpo": "1h"})
    assert bad.status_code == 422 and "rpo" in bad.json["details"]

    edited = signed_in.patch(
        f"/api/applications/{body['id']}", json={"is_active": False, "description": "Payroll"}
    )
    assert edited.status_code == 200
    assert edited.json["is_active"] is False and edited.json["description"] == "Payroll"

    listed = signed_in.get("/api/applications?q=hr").json
    assert listed["total"] == 1
    active = signed_in.get("/api/applications?active=1&q=hris").json
    assert active["total"] == 0
    events = db.session.scalars(
        db.select(AuditEvent.event).where(AuditEvent.event.like("application.%"))
    ).all()
    assert events == ["application.created", "application.updated"]


def test_only_the_manage_permission_changes_the_master(signed_in):
    sign_in(signed_in, RINA, roles=["bcm_user"])
    assert signed_in.get("/api/applications").status_code == 200  # the SCCA lookup
    refused = signed_in.post(
        "/api/applications", json={"application_code": "X", "application_name": "X"}
    )
    assert refused.status_code == 403
    sign_in(signed_in, RINA, roles=["bcm_management"])
    assert signed_in.get("/api/applications").status_code == 200
    assert signed_in.post("/api/applications", json={}).status_code == 403


def test_a_new_application_gets_an_inactive_row_until_its_scca_is_final(signed_in, mails):  # noqa: F811
    draft = create(signed_in, application_code="wallet", application_name="Digital Wallet")
    row = db.session.get(Application, draft["application_id"])
    assert row.application_code == "WALLET" and row.is_active is False
    assert draft["application_code"] == "WALLET"

    # The draft's own row follows its code and name.
    renamed = signed_in.put(
        url(draft), json={"application_code": "DWALLET", "application_name": "D-Wallet"}
    )
    assert renamed.status_code == 200, renamed.json
    db.session.expire_all()
    row = db.session.get(Application, draft["application_id"])
    assert (row.application_code, row.application_name) == ("DWALLET", "D-Wallet")

    # An inactive application can't be looked up, and its code is taken.
    assert signed_in.get("/api/scca/applications?q=wallet").json["items"] == []
    taken = signed_in.post(
        "/api/scca/assessments",
        json={**_header(), "application_code": "DWALLET", "application_name": "Other"},
    )
    assert taken.status_code == 422
    assert "already exists" in taken.json["details"]["application_code"]


def test_annual_review_and_system_change_pick_an_active_application(signed_in):
    legacy = add_application("LEGACY", "Legacy Teller", is_active=False)
    missing = signed_in.post(
        "/api/scca/assessments", json={**_header(), "assessment_reason": "annual_review"}
    )
    assert missing.status_code == 422
    assert missing.json["details"]["application_id"] == "Pick an existing application."
    inactive = signed_in.post(
        "/api/scca/assessments",
        json={
            **_header(),
            "assessment_reason": "system_change",
            "application_id": legacy.id,
            "due_date": "2027-01-01",
        },
    )
    assert inactive.status_code == 422
    assert "inactive" in inactive.json["details"]["application_id"]

    cbs = add_application("CORE", "Core Banking System")
    no_final = signed_in.post(
        "/api/scca/assessments",
        json={**_header(), "assessment_reason": "annual_review", "application_id": cbs.id},
    )
    assert no_final.json["details"]["application_id"] == "CORE has no final SCCA yet."
    give_final(cbs)
    outside = signed_in.post(
        "/api/scca/assessments",
        json={**_header(), "assessment_reason": "annual_review", "application_id": cbs.id},
    )
    assert "outside your access scope" in outside.json["details"]["application_id"]
    open_scope(make_user(ALAN), cbs)
    picked = create(signed_in, assessment_reason="annual_review", application_id=cbs.id)
    assert (picked["application_code"], picked["application_name"]) == (
        "CORE",
        "Core Banking System",
    )
    assert picked["application_id"] == cbs.id


def test_switching_from_new_application_to_a_review_drops_the_draft_row(signed_in):
    draft = create(signed_in, application_code="TEMP", application_name="Temp")
    temp_id = draft["application_id"]
    unpicked = signed_in.put(url(draft), json={"assessment_reason": "annual_review"})
    assert unpicked.status_code == 422  # TEMP is only this draft's: pick a real one
    cbs = add_application("CORE", "Core Banking System")
    give_final(cbs)
    open_scope(make_user(ALAN), cbs)
    moved = signed_in.put(
        url(draft), json={"assessment_reason": "annual_review", "application_id": cbs.id}
    )
    assert moved.status_code == 200, moved.json
    assert moved.json["application_code"] == "CORE"
    assert db.session.get(Application, temp_id) is None


def test_a_final_scca_writes_its_final_characteristics(signed_in, mails):  # noqa: F811
    final = final_scca(signed_in)
    row = db.session.get(Application, final["application_id"])
    final_row = next((r for r in final["recovery_values"] if r["kind"] == "final"), {})
    assert row.is_active is True
    assert row.category == final["result"]["final_category"]
    assert (row.rto_hours, row.rpo) == (final_row.get("rto"), final_row.get("rpo"))
    assert row.final_assessment_id == final["id"]

    detail = signed_in.get(f"/api/applications/{row.id}").json
    assert detail["final_assessment"]["ref_no"] == final["ref_no"]
    filled = detail["characteristics"]
    assert filled["criticality_category"] == row.category
    assert filled["rto"] == row.rto_hours and filled["rpo"] == row.rpo
    assert filled["dr_capacity"] in {"100", "50", None}

    sign_in(signed_in, RINA, roles=["bcm_admin"])
    used = signed_in.delete(f"/api/applications/{row.id}")
    assert used.status_code == 422
    code = signed_in.patch(f"/api/applications/{row.id}", json={"application_code": "NEW"})
    assert code.status_code == 422
    unused = add_application("SPARE", "Spare")
    assert signed_in.delete(f"/api/applications/{unused.id}").status_code == 204
    sign_in(signed_in, ALAN)


def test_reasons_say_whether_they_look_up(signed_in):
    lists = signed_in.get("/api/scca/config").json["lists"]["assessment_reason"]
    lookup = {item["code"]: item["attrs"].get("lookup") for item in lists}
    assert lookup == {"annual_review": True, "new_application": False, "system_change": True}


def _header() -> dict:
    from tests.scca.scca_seed import SAMPLE_APPLICATION

    return dict(SAMPLE_APPLICATION)


def test_upstream_and_downstream_applications_come_from_the_master(signed_in):
    from tests.scca.scca_seed import interdependency

    draft = create(signed_in)
    path = url(draft, "interdependencies")
    cbs = db.session.scalars(db.select(Application).filter_by(application_code="CBS")).one()
    legacy = add_application("LEGACY", "Legacy Teller", is_active=False)
    # Only an application with a final SCCA can be added; it gives the category (Normal here).
    give_final(cbs)
    dwh = db.session.scalars(db.select(Application).filter_by(application_code="DWH")).one()
    no_final = signed_in.put(
        path,
        json={"interdependencies": [{**interdependency("upstream", ""), "application_id": dwh.id}]},
    )
    assert "no final SCCA" in no_final.json["details"]["interdependencies.0.application_id"]

    missing = signed_in.put(
        path, json={"interdependencies": [{"direction": "upstream", "application_id": cbs.id}]}
    )
    assert missing.status_code == 422
    details = missing.json["details"]
    assert set(details) == {
        f"interdependencies.0.{field}"
        for field in ("rto", "rpo", "dr_capacity", "processing_mode", "dependency")
    }  # workaround and gaps are optional; RTO, RPO and DR capacity: none on CBS's final SCCA

    unknown = signed_in.put(
        path, json={"interdependencies": [interdependency("upstream", "Not in the list")]}
    )
    assert unknown.json["details"]["interdependencies.0.application_id"].startswith("Pick")
    inactive = signed_in.put(
        path,
        json={
            "interdependencies": [{**interdependency("upstream", ""), "application_id": legacy.id}]
        },
    )
    assert "inactive" in inactive.json["details"]["interdependencies.0.application_id"]
    own = signed_in.put(
        path,
        json={
            "interdependencies": [
                {**interdependency("upstream", ""), "application_id": draft["application_id"]}
            ]
        },
    )
    assert "own application" in own.json["details"]["interdependencies.0.application_id"]
    twice = signed_in.put(
        path,
        json={
            "interdependencies": [
                {**interdependency("upstream", ""), "application_id": cbs.id},
                {**interdependency("upstream", ""), "application_id": cbs.id},
            ]
        },
    )
    assert "already" in twice.json["details"]["interdependencies.1.application_id"]

    saved = signed_in.put(
        path,
        json={
            "interdependencies": [
                {
                    **interdependency("upstream", "", rto="72"),
                    "application_id": cbs.id,
                    "gaps_note": "Batch can run late.",
                },
                {**interdependency("downstream", ""), "application_id": cbs.id},
            ]
        },
    )
    assert saved.status_code == 200, saved.json
    rows = saved.json["interdependencies"]
    assert [row["system_name"] for row in rows] == ["Core Banking", "Core Banking"]
    assert rows[0]["application_id"] == cbs.id
    assert rows[0]["gaps_note"] == "Batch can run late."

    too_long = signed_in.put(
        path,
        json={
            "interdependencies": [
                {
                    **interdependency("upstream", ""),
                    "application_id": cbs.id,
                    "gaps_note": "x" * 2001,
                }
            ]
        },
    )
    assert too_long.status_code == 422


def test_submit_checks_every_recovery_block_but_the_regulatory_one(signed_in):
    from tests.scca.scca_seed import SAMPLE_RECOVERY, create_signers

    partial = [row for row in SAMPLE_RECOVERY if row["kind"] not in {"regulatory", "final"}]
    partial = [{**row, "rpo": None} if row["kind"] == "business" else row for row in partial]
    draft = create(signed_in, recovery_values=partial)
    signed_in.put(url(draft), json={"signoffs": create_signers()})
    refused = signed_in.post(url(draft, "submit"))
    assert refused.status_code == 422
    message = refused.json["details"]["recovery"]
    assert "Business requirements: RPO" in message
    assert "Final system characteristics: Availability/SLA (%), MTD (hours)" in message
    assert "Regulatory" not in message.split(":", 1)[1]
