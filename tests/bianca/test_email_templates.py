"""BIANCA email templates: configuration, validation, preview, and live email rendering."""

from __future__ import annotations

from app.extensions import db
from app.models import AuditEvent, Permission, Role
from app.models.bianca import constants as c
from app.services.bianca import config as bianca_config
from tests.bianca import test_import as workbook
from tests.bianca.test_approval import BH, GH, GROUP, HO
from tests.conftest import ALAN, RINA, make_user, sign_in

client_a = workbook.client_a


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


def _start_draft_and_save_email_templates(client_a, updater):
    sign_in(client_a, RINA, roles=("administrator",))
    draft = client_a.post("/api/admin/bianca-config/versions").json
    assert draft["status"] == "draft"
    assert draft["changes"] == []
    templates = dict(draft["payload"]["email_templates"])
    updater(templates)
    saved = client_a.put(
        f"/api/admin/bianca-config/versions/{draft['id']}/email-templates",
        json={"revision": draft["revision"], "templates": templates},
    )
    assert saved.status_code == 200, saved.json
    return saved.json


def _publish_draft(client_a, draft):
    sign_in(client_a, RINA, roles=("administrator",))
    req = client_a.post(
        f"/api/admin/bianca-config/versions/{draft['id']}/request-publish",
        json={"revision": draft["revision"]},
    )
    assert req.status_code == 200, req.json
    sign_in(client_a, ALAN, roles=("administrator",))
    pub = client_a.post(
        f"/api/admin/bianca-config/versions/{draft['id']}/publish",
        json={"revision": req.json["revision"]},
    )
    assert pub.status_code == 200, pub.json
    return pub.json


def test_bianca_email_templates_permissions_and_validation(client_a):
    bianca_config.seed()
    db.session.commit()
    versions = client_a.get("/api/admin/bianca-config/versions")
    active_id = (
        versions.json["items"][0]["id"]
        if versions.status_code == 200 and versions.json["items"]
        else None
    )

    # Regular bcm_user without bianca.config.view cannot view or edit templates
    sign_in(client_a, ALAN)
    assert client_a.get("/api/bianca/email-templates").status_code == 403
    assert client_a.get("/api/admin/bianca-config/versions").status_code == 403
    assert (
        client_a.put(
            f"/api/admin/bianca-config/versions/{active_id or 1}/email-templates",
            json={"templates": {}},
        ).status_code
        == 403
    )

    # Viewer (bianca.config.view only) can inspect & preview, cannot save
    viewer_role = _grant_role("config_viewer_only", ("bianca.config.view",))
    sign_in(client_a, RINA, roles=(viewer_role,))
    versions = client_a.get("/api/admin/bianca-config/versions")
    assert versions.status_code == 200
    active_id = versions.json["items"][0]["id"]
    assert "email_templates" in versions.json["items"][0]["payload"]

    res = client_a.get("/api/bianca/email-templates")
    assert res.status_code == 200
    body = res.json
    assert "approval_turn" in body["templates"]
    assert len(body["catalog"]) == 12
    field_keys = [f["key"] for f in body["fields"]]
    assert {"ref_no", "org_group", "sub_directorate", "directorate"}.issubset(field_keys)

    preview = client_a.post(
        "/api/bianca/email-templates/preview",
        json={
            "key": "reminder_manual",
            "subject": ("[Reminder] Pending BIA Sign-off Approval — [BIA Reference No.] ([Group])"),
            "heading": "[BIA Reference No.] — [Group]",
            "body": (
                "[Initiator] issued a follow-up reminder for [Group] ([Sub-Directorate]), "
                "pending [Working Days Pending] working days at step [Approval Step]."
            ),
            "fields": ["org_group", "sub_directorate", "directorate", "ref_no"],
        },
    )
    assert preview.status_code == 200
    assert (
        preview.json["subject"]
        == "[Reminder] Pending BIA Sign-off Approval — BIA-2026-0022 (Enterprise Risk)"
    )
    assert preview.json["heading"] == "BIA-2026-0022 — Enterprise Risk"
    assert preview.json["has_email_actions"] is True
    for expected_html in (
        "Enterprise Risk",
        "Enterprise Risk Management",
        "Approve BIA",
        "Return for Revision",
        "Download Excel",
        "Review Complete BIA in BCM Tools",
        "data:image/png;base64,",
    ):
        assert expected_html in preview.json["html"]

    assert (
        client_a.put(
            f"/api/admin/bianca-config/versions/{active_id}/email-templates",
            json={"templates": {}},
        ).status_code
        == 403
    )

    # Editor must start a draft before editing; active version rejects PUT with 409
    editor_role = _grant_role("config_editor_only", ("bianca.config.view", "bianca.config.manage"))
    sign_in(client_a, RINA, roles=(editor_role,))
    conflict = client_a.put(
        f"/api/admin/bianca-config/versions/{active_id}/email-templates",
        json={"templates": body["templates"]},
    )
    assert conflict.status_code == 409

    draft = client_a.post("/api/admin/bianca-config/versions")
    assert draft.status_code == 201, draft.json
    assert draft.json["changes"] == []
    bad = client_a.put(
        f"/api/admin/bianca-config/versions/{draft.json['id']}/email-templates",
        json={
            "revision": draft.json["revision"],
            "templates": {
                "approval_turn": {
                    "subject": "",
                    "body": "Hello",
                    "fields": ["not_a_real_field"],
                }
            },
        },
    )
    assert bad.status_code == 422
    assert "approval_turn.subject" in bad.json["details"]
    assert "approval_turn.fields" in bad.json["details"]

    # bcm_admin keeps BIA Reminders access (/api/bianca/settings) without accessing
    # versioned BIA Configuration (/api/admin/bianca-config/versions, email-templates).
    sign_in(client_a, RINA, roles=("bcm_admin",))
    assert client_a.get("/api/bianca/settings").status_code == 200
    assert client_a.get("/api/admin/bianca-config/versions").status_code == 403
    assert client_a.get("/api/bianca/email-templates").status_code == 403
    assert (
        client_a.post(
            "/api/bianca/email-templates/preview", json={"key": "approval_turn"}
        ).status_code
        == 403
    )


def test_bianca_custom_email_template_drives_sent_approval_email(client_a, outbox):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    signers = dict(zip(c.APPROVER_ROLES, (GH, HO, BH), strict=True))
    ids = {role: make_user(person, **GROUP).id for role, person in signers.items()}
    assert (
        client_a.put(
            f"/api/bianca/assessments/{bia['id']}", json={"signoff_users": ids}
        ).status_code
        == 200
    )
    workbook.attach_org_structure(client_a, bia["id"])

    # Customize approval_turn template on a new draft version and verify field-level diff tracking
    def _customize(templates):
        templates["approval_turn"] = {
            "subject": "Action Required [[BIA Reference No.]] — [Group] ([Directorate])",
            "heading": "[BIA Reference No.] — [Group]",
            "body": "Please sign off [Group] under [Sub-Directorate] as [Approval Step].",
            "fields": ["org_group", "sub_directorate", "directorate"],
        }

    saved = _start_draft_and_save_email_templates(client_a, _customize)
    assert saved["payload"]["email_templates"]["approval_turn"]["fields"] == [
        "org_group",
        "sub_directorate",
        "directorate",
    ]
    assert any(ch["path"][:2] == ["email_templates", "approval_turn"] for ch in saved["changes"]), (
        saved["changes"]
    )
    audit_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.event == "admin.bianca_config.updated")
        .order_by(AuditEvent.id.desc())
    )
    assert audit_row is not None

    # Draft changes must NOT take effect in live emails before the version is published
    live_before = client_a.get("/api/bianca/email-templates").json["templates"]
    assert not live_before["approval_turn"]["subject"].startswith("Action Required")

    # Request publish + second-admin publish activates the new version for runtime emails
    _publish_draft(client_a, saved)
    live_after = client_a.get("/api/bianca/email-templates").json["templates"]
    assert live_after["approval_turn"]["subject"].startswith("Action Required")

    # Submit BIA and verify outgoing email uses customized subject, body, and chosen fields only
    outbox.clear()
    sign_in(client_a, ALAN)
    sub = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert sub.status_code == 200, sub.json
    assert outbox
    msg = outbox[-1]
    assert f"Action Required [{bia['ref_no']}]" in msg["Subject"]
    assert bia["org_group"] in msg["Subject"]
    html = msg.get_body(("html",)).get_content()
    assert bia["sub_directorate"] in html
    assert bia["directorate"] in html
    assert "Sub-Directorate" in html
    assert "Directorate" in html
    # Unselected summary fields were omitted from the facts table
    assert "Prepared / Submitted By" not in html
    assert "Total Business Functions" not in html
    # One-click email approve button stays intact
    assert "/bianca/email-action?token=" in html


def test_all_catalog_templates_preview_escaping_and_field_toggling(client_a):
    sign_in(client_a, RINA, roles=("administrator",))
    res = client_a.get("/api/bianca/email-templates")
    assert res.status_code == 200
    catalog = res.json["catalog"]
    assert len(catalog) == 12

    # Every catalog entry must render cleanly with its default variables and action flags
    for item in catalog:
        preview = client_a.post(
            "/api/bianca/email-templates/preview",
            json={"key": item["key"]},
        )
        assert preview.status_code == 200, item["key"]
        data = preview.json
        assert data["subject"]
        assert data["heading"]
        assert data["has_email_actions"] is item["has_email_actions"]
        assert "Enterprise Risk" in data["html"] or item["key"] in data["html"] or data["html"]
        if item["has_email_actions"]:
            assert "Approve BIA" in data["html"]
            assert "Return for Revision" in data["html"]
            assert "Download Excel" in data["html"]
        else:
            assert "Approve BIA" not in data["html"]

    # Mixed bracket/curly placeholders, case insensitivity, HTML escaping, and empty fields
    xss_preview = client_a.post(
        "/api/bianca/email-templates/preview",
        json={
            "key": "approval_turn",
            "subject": "Review {ref_no} - [group]",
            "heading": "[Group] ({directorate})",
            "body": "Alert <script>alert(1)</script> for [sub-directorate] ({org_group})",
            "fields": [],
            "show_actions": False,
        },
    )
    assert xss_preview.status_code == 200
    body = xss_preview.json
    assert body["subject"] == "Review BIA-2026-0022 - Enterprise Risk"
    assert body["heading"] == "Enterprise Risk (Risk Management)"
    assert "<script>" not in body["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body["html"]
    assert "Enterprise Risk Management" in body["html"]
    assert "Shortest MTD" not in body["html"]
    assert "Approve BIA" not in body["html"]

    # Invalid template key returns 422
    bad = client_a.post("/api/bianca/email-templates/preview", json={"key": "unknown_key"})
    assert bad.status_code == 422


def test_custom_returned_template_drives_rejection_email(client_a, outbox):
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    signers = dict(zip(c.APPROVER_ROLES, (GH, HO, BH), strict=True))
    ids = {role: make_user(person, **GROUP).id for role, person in signers.items()}
    assert (
        client_a.put(
            f"/api/bianca/assessments/{bia['id']}", json={"signoff_users": ids}
        ).status_code
        == 200
    )
    workbook.attach_org_structure(client_a, bia["id"])

    def _customize_returned(templates):
        templates["returned"] = {
            "subject": "Returned [[BIA Reference No.]] — [Group]",
            "heading": "Amendment Needed: [BIA Reference No.]",
            "body": "Returned by [Initiator]: [Remarks / Justification]",
            "fields": ["org_group", "ref_no"],
        }

    saved = _start_draft_and_save_email_templates(client_a, _customize_returned)
    _publish_draft(client_a, saved)

    sign_in(client_a, ALAN)
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/submit").status_code == 200

    outbox.clear()
    sign_in(client_a, GH, roles=("bcm_user", "bia_user"))
    rej = client_a.post(
        f"/api/bianca/assessments/{bia['id']}/reject",
        json={"note": "Clarify RTO on Core Banking"},
    )
    assert rej.status_code == 200, rej.json
    assert outbox
    msg = outbox[-1]
    assert f"Returned [{bia['ref_no']}]" in msg["Subject"]
    html = msg.get_body(("html",)).get_content()
    assert f"Amendment Needed: {bia['ref_no']}" in html
    assert "Clarify RTO on Core Banking" in html
    assert bia["org_group"] in html
    assert "Directorate" not in html
