"""BCP email templates: configuration, validation, preview, and live email rendering."""

from __future__ import annotations

from app.extensions import db
from app.models import AuditEvent, Permission, Role
from app.services.bcp import config as bcp_config
from app.services.bcp import reminders
from tests.bcp.factories import complete_template, make_final_bia
from tests.bcp.test_submit import BASE, PEOPLE, PICKED, save_summary
from tests.conftest import ALAN, RINA, make_user, sign_in


def _grant_role(code: str, perm_codes: tuple[str, ...]) -> str:
    role = db.session.scalar(db.select(Role).where(Role.code == code))
    if role is None:
        role = Role(code=code, name=code)
        db.session.add(role)
    role.permissions = [
        p
        for p in db.session.scalars(
            db.select(Permission).where(Permission.code.in_(perm_codes))
        ).all()
    ]
    db.session.commit()
    return code


def test_bcp_email_templates_permissions_and_validation(client):
    # Regular bcm_user without bcp.config.view cannot view, preview, or edit templates
    sign_in(client, ALAN, roles=("bcm_user",))
    assert client.get("/api/bcp/email-templates").status_code == 403
    assert client.put("/api/bcp/email-templates", json={"templates": {}}).status_code == 403
    assert (
        client.post("/api/bcp/email-templates/preview", json={"key": "approval_turn"}).status_code
        == 403
    )

    # Viewer (bcp.config.view only) can inspect & preview, cannot save
    viewer_role = _grant_role("bcp_config_viewer_only", ("bcp.config.view",))
    sign_in(client, RINA, roles=(viewer_role,))
    res = client.get("/api/bcp/email-templates")
    assert res.status_code == 200
    body = res.json
    assert "approval_turn" in body["templates"]
    assert len(body["catalog"]) == 11
    field_keys = [f["key"] for f in body["fields"]]
    assert {
        "ref_no",
        "name",
        "bia_ref_no",
        "doc_version",
        "org_group",
        "sub_directorate",
        "directorate",
    }.issubset(field_keys)

    preview = client.post(
        "/api/bcp/email-templates/preview",
        json={
            "key": "reminder_manual",
            "subject": "[Reminder] Pending BCP Approval — [BCP Reference No.] ([Group])",
            "heading": "[BCP Reference No.] — [Group]",
            "body": (
                "[Initiator] sent a follow-up reminder for [Group] ([Sub-Directorate]), "
                "waiting [Working Days Pending] working days at step [Approval Step]."
            ),
            "fields": ["org_group", "sub_directorate", "directorate", "ref_no", "bia_ref_no"],
        },
    )
    assert preview.status_code == 200
    assert (
        preview.json["subject"]
        == "[Reminder] Pending BCP Approval — BCP-2026-0001 (Enterprise Risk)"
    )
    assert preview.json["heading"] == "BCP-2026-0001 — Enterprise Risk"
    assert preview.json["has_email_actions"] is False
    for expected_html in (
        "Enterprise Risk",
        "Enterprise Risk Management",
        "Risk Management",
        "BIA-2026-0022",
        "Open BCP in BCM Tools",
        "data:image/png;base64,",
    ):
        assert expected_html in preview.json["html"]
    assert "Approve BIA" not in preview.json["html"]

    assert client.put("/api/bcp/email-templates", json={"templates": {}}).status_code == 403

    # Editor validation checks (bcp.config.manage allowed)
    editor_role = _grant_role("bcp_config_editor_only", ("bcp.config.view", "bcp.config.manage"))
    sign_in(client, RINA, roles=(editor_role,))
    bad = client.put(
        "/api/bcp/email-templates",
        json={
            "templates": {
                "approval_turn": {
                    "subject": "",
                    "body": "Hello",
                    "fields": ["not_a_real_field"],
                }
            }
        },
    )
    assert bad.status_code == 422
    assert "approval_turn.subject" in bad.json["details"]
    assert "approval_turn.fields" in bad.json["details"]

    # Reminders or approval managers can also save valid templates without bcp.config.view
    reminders_role = _grant_role("bcp_reminders_editor", ("bcp.reminders.manage",))
    sign_in(client, RINA, roles=(reminders_role,))
    current = client.get("/api/bcp/email-templates").json["templates"]
    ok = client.put("/api/bcp/email-templates", json={"templates": current})
    assert ok.status_code == 200

    # bcm_admin (holds bcp.reminders.manage + bcp.approval.manage, not bcp.config.view)
    sign_in(client, RINA, roles=("bcm_admin",))
    assert client.get("/api/admin/bcp-config/versions").status_code == 403
    assert client.get("/api/bcp/settings").status_code == 200
    bcm_tpl = client.get("/api/bcp/email-templates")
    assert bcm_tpl.status_code == 200
    assert (
        client.post("/api/bcp/email-templates/preview", json={"key": "approval_turn"}).status_code
        == 200
    )
    assert (
        client.put(
            "/api/bcp/email-templates", json={"templates": bcm_tpl.json["templates"]}
        ).status_code
        == 200
    )


def test_bcp_all_catalog_templates_preview_and_escaping(client):
    sign_in(client, RINA, roles=("administrator",))
    res = client.get("/api/bcp/email-templates")
    assert res.status_code == 200
    catalog = res.json["catalog"]
    assert len(catalog) == 11

    for item in catalog:
        assert item["has_email_actions"] is False
        preview = client.post(
            "/api/bcp/email-templates/preview",
            json={"key": item["key"], "show_actions": True},
        )
        assert preview.status_code == 200, item["key"]
        data = preview.json
        assert data["subject"]
        assert data["heading"]
        assert data["has_email_actions"] is False
        assert "Enterprise Risk" in data["html"] or item["key"] in data["html"]
        assert "Approve BIA" not in data["html"]
        assert "Approve BCP" not in data["html"]

    xss_preview = client.post(
        "/api/bcp/email-templates/preview",
        json={
            "key": "approval_turn",
            "subject": "Review {ref_no} - [group]",
            "heading": "[Group] ({directorate})",
            "body": (
                "Alert <script>alert(1)</script> for [sub-directorate] ({org_group}) / [Source BIA]"
            ),
            "fields": [],
            "show_actions": True,
        },
    )
    assert xss_preview.status_code == 200
    body = xss_preview.json
    assert body["subject"] == "Review BCP-2026-0001 - Enterprise Risk"
    assert body["heading"] == "Enterprise Risk (Risk Management)"
    assert "<script>" not in body["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body["html"]
    assert "Enterprise Risk Management" in body["html"]
    assert "BIA-2026-0022" in body["html"]
    assert "Document version" not in body["html"]

    bad = client.post("/api/bcp/email-templates/preview", json={"key": "unknown_key"})
    assert bad.status_code == 422


def _prepare_ready_bcp(client):
    bcp_config.seed()
    db.session.commit()
    coordinator = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(
        coordinator,
        group=("Operations & IT", "Core Banking Ops", "Payment Clearing"),
        functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())),
    )
    plan = client.post(BASE, json={"bia_id": bia.id}).json
    signers = {
        code: make_user(person, roles=("viewer",), job_title=f"{code} title")
        for code, person in PEOPLE.items()
    }
    plan = save_summary(
        client, plan, signoff_users={code: signers[code].id for code in PICKED}
    ).json
    k2 = next(c for c in plan["conditions"] if c["code"] == "k2_system_network")
    kliring = next(f for f in plan["functions"] if f["critical"])
    plan = client.put(
        f"{BASE}/{plan['id']}/conditions/k2_system_network",
        json={
            "revision": plan["revision"],
            "rows": [
                {
                    k: r[k]
                    for k in (
                        "id",
                        "scenario_code",
                        "scenario_name",
                        "procedure",
                        "form",
                        "pic",
                        "functions",
                    )
                }
                for r in k2["rows"]
            ],
            "fields": [
                {
                    "function_id": kliring["id"],
                    "values": {"core_banking": "Core Banking", "other_system": "Excel"},
                }
            ],
        },
    ).json
    plan = complete_template(
        client,
        plan,
        rtf_lead=signers["rtf_lead"].id,
        imt_lead=signers["imt_lead"].id,
    )
    return plan, signers, coordinator, bia.ref_no


def test_bcp_custom_templates_drive_sent_approval_rejection_and_reminder_emails(client, outbox):
    plan, signers, _coordinator, bia_ref_no = _prepare_ready_bcp(client)

    # Customize approval_turn, returned, and reminder_manual templates
    admin = sign_in(client, RINA, roles=("administrator",))
    current = client.get("/api/bcp/email-templates").json["templates"]
    current["approval_turn"] = {
        "subject": "Custom BCP Review [[BCP Reference No.]] — [Group] ([Directorate])",
        "heading": "[BCP Reference No.] — [Group]",
        "body": (
            "Please sign off [Group] under [Sub-Directorate] for [Source BIA] at step "
            "[Approval Step]."
        ),
        "fields": ["org_group", "sub_directorate", "directorate", "bia_ref_no"],
    }
    current["returned"] = {
        "subject": "Custom BCP Returned [[BCP Reference No.]] — [Group]",
        "heading": "Revision Needed: [BCP Reference No.]",
        "body": "Returned by [Initiator]: [Remarks / Justification]",
        "fields": ["org_group", "ref_no"],
    }
    current["reminder_manual"] = {
        "subject": "Custom Nudge [[BCP Reference No.]] — [Group]",
        "heading": "Nudge for [BCP Reference No.]",
        "body": (
            "[Initiator] reminded [Assigned Approver] for [Group] "
            "([Working Days Pending] working days)."
        ),
        "fields": ["org_group", "pending_step"],
    }
    saved = client.put("/api/bcp/email-templates", json={"templates": current})
    assert saved.status_code == 200, saved.json
    assert saved.json["templates"]["approval_turn"]["fields"] == [
        "org_group",
        "sub_directorate",
        "directorate",
        "bia_ref_no",
    ]
    audit_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.event == "bcp.email_templates_updated")
        .order_by(AuditEvent.id.desc())
    )
    assert audit_row is not None
    assert {"approval_turn", "returned", "reminder_manual"}.issubset(
        (audit_row.detail or {}).get("changed", [])
    )

    # 1) Submit, then approve step 1 -> approval_turn email to next signer uses custom template
    sign_in(client, ALAN, roles=("bcm_user",))
    sub = client.post(f"{BASE}/{plan['id']}/submit", json={"revision": plan["revision"]})
    assert sub.status_code == 200, sub.json
    first_step = next(s for s in sub.json["signoffs"] if s["current"])
    first_user = next(u for u in signers.values() if u.id == first_step["user_id"])

    outbox.clear()
    sign_in(
        client,
        {"email": first_user.email, "name": first_user.display_name},
        roles=("viewer",),
    )
    approved = client.post(f"/api/bcp/plans/{plan['id']}/approve", json={"note": "Proceed"})
    assert approved.status_code == 200, approved.json
    assert outbox
    turn_msg = outbox[-1]
    assert f"Custom BCP Review [{plan['ref_no']}]" in turn_msg["Subject"]
    assert "Payment Clearing" in turn_msg["Subject"]
    turn_html = turn_msg.get_body(("html",)).get_content()
    assert "Core Banking Ops" in turn_html
    assert "Operations &amp; IT" in turn_html
    assert bia_ref_no in turn_html
    assert "Document version" not in turn_html
    assert f"/bcp/approval/{plan['id']}" in turn_html
    assert "/email-action" not in turn_html

    # 2) Manual reminder -> outgoing reminder_manual email uses customized template
    outbox.clear()
    remind_res = reminders.remind_approvals([plan["id"]], admin)
    assert len(remind_res["reminded"]) == 1
    assert outbox
    nudge_msg = outbox[-1]
    assert f"Custom Nudge [{plan['ref_no']}]" in nudge_msg["Subject"]
    nudge_html = nudge_msg.get_body(("html",)).get_content()
    assert f"Nudge for {plan['ref_no']}" in nudge_html
    assert "Current Approval Step" in nudge_html
    assert "Directorate" not in nudge_html

    # 3) Reject current step -> outgoing returned email uses customized returned template
    current_step = next(s for s in approved.json["signoffs"] if s["current"])
    current_user = next(u for u in signers.values() if u.id == current_step["user_id"])
    outbox.clear()
    sign_in(
        client,
        {"email": current_user.email, "name": current_user.display_name},
        roles=("viewer",),
    )
    rej = client.post(
        f"/api/bcp/plans/{plan['id']}/reject",
        json={"note": "Update emergency contact numbers for kliring"},
    )
    assert rej.status_code == 200, rej.json
    assert outbox
    rej_msg = outbox[-1]
    assert f"Custom BCP Returned [{plan['ref_no']}]" in rej_msg["Subject"]
    rej_html = rej_msg.get_body(("html",)).get_content()
    assert f"Revision Needed: {plan['ref_no']}" in rej_html
    assert "Update emergency contact numbers for kliring" in rej_html
    assert "Payment Clearing" in rej_html
    assert "Directorate" not in rej_html
