import re

import pytest

from app.extensions import db
from app.models import AuditEvent, EmailOutbox, Role, SmtpProvider
from app.models.admin.rbac import Menu
from app.services.admin import mail, rbac, secrets
from tests.conftest import ALAN, PASSWORD, RINA, make_user, sign_in


@pytest.fixture
def admin(app, client):
    sign_in(client, ALAN, roles=["administrator"])
    return client


def role_id(code: str) -> int:
    return db.session.scalars(db.select(Role.id).filter_by(code=code)).one()


def test_admin_endpoints_need_their_permission(app, client):
    sign_in(client, ALAN, roles=["bcm_admin"])
    for path in (
        "/api/admin/users",
        "/api/admin/roles",
        "/api/admin/menus",
        "/api/admin/settings/mail/providers",
        "/api/admin/audit/events",
        "/api/admin/users/buildings",
    ):
        assert client.get(path).status_code == 403, path


def test_create_user_with_invitation_email(admin, outbox):
    response = admin.post(
        "/api/admin/users",
        json={
            "email": "Rina@Example.co.id",
            "display_name": "Rina",
            "job_title": "Analyst",
            "department": "BCM",
            "role_ids": [role_id("bcm_user")],
        },
    )
    assert response.status_code == 201, response.json
    user = response.json["user"]
    assert user["username"] == "rina@example.co.id"
    assert user["has_password"] is False and user["must_change_password"] is True
    assert [r["code"] for r in user["roles"]] == ["bcm_user"]
    assert response.json["invitation_sent"] is True
    html = outbox[0].get_body(("html",)).get_content()
    assert "Set my password" in html and "reset-password#token=" in html

    duplicate = admin.post(
        "/api/admin/users", json={"email": "rina@example.co.id", "display_name": "R"}
    )
    assert duplicate.status_code == 422


def test_create_user_with_temporary_password_then_sign_in(admin, app):
    response = admin.post(
        "/api/admin/users",
        json={
            "email": "budi@example.co.id",
            "display_name": "Budi",
            "password": "Temporary-pass-1",
        },
    )
    assert response.status_code == 201
    assert response.json["invitation_sent"] is False
    other = app.test_client()
    login = other.post(
        "/api/auth/login", json={"username": "budi@example.co.id", "password": "Temporary-pass-1"}
    )
    assert login.status_code == 200 and login.json["must_change_password"] is True
    assert login.json["roles"] == []


def test_update_roles_deactivate_unlock_and_reset(admin, app, outbox):
    rina = make_user(RINA, password=PASSWORD)
    url = f"/api/admin/users/{rina.id}"
    updated = admin.put(url, json={"role_ids": [role_id("bcm_admin")], "job_title": "Lead"}).json
    assert [r["code"] for r in updated["roles"]] == ["bcm_admin"] and updated["job_title"] == "Lead"

    assert admin.put(url, json={"is_active": False}).json["is_active"] is False
    other = app.test_client()
    assert (
        other.post(
            "/api/auth/login", json={"username": RINA["email"], "password": PASSWORD}
        ).status_code
        == 401
    )
    admin.put(url, json={"is_active": True})

    rina.failed_login_count = 4
    from datetime import UTC, datetime, timedelta

    rina.locked_until = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10)
    db.session.commit()
    assert admin.get(url).json["is_locked"] is True
    assert admin.post(f"{url}/unlock").json["is_locked"] is False

    sent = admin.post(f"{url}/reset-password", json={}).json
    assert (
        sent["email_sent"] is True
        and "Reset my password" in outbox[-1].get_body(("html",)).get_content()
    )
    temp = admin.post(f"{url}/reset-password", json={"password": "Temporary-pass-9"}).json
    assert temp["user"]["must_change_password"] is True

    events = {row.event for row in db.session.scalars(db.select(AuditEvent))}
    assert {"admin.user_updated", "admin.user_unlocked", "admin.password_set"} <= events


def test_cannot_remove_the_last_administrator_or_deactivate_yourself(admin):
    alan = make_user(ALAN, roles=None)
    url = f"/api/admin/users/{alan.id}"
    response = admin.put(url, json={"role_ids": [role_id("bcm_user")]})
    assert response.status_code == 422 and "Administrator" in response.json["details"]["role_ids"]
    response = admin.put(url, json={"is_active": False})
    assert response.status_code == 422


def test_user_list_filters(admin):
    make_user(RINA, roles=[])
    rows = admin.get("/api/admin/users?status=no_role").json["items"]
    assert [row["username"] for row in rows] == [RINA["email"]]
    rows = admin.get(f"/api/admin/users?role_id={role_id('administrator')}").json["items"]
    assert [row["username"] for row in rows] == [ALAN["email"]]
    assert admin.get("/api/admin/users?q=rina").json["total"] == 1


def test_roles_crud_and_permission_changes_reach_holders(admin, app):
    items = admin.get("/api/admin/permissions").json["items"]
    perms = [p["code"] for p in items]
    assert "scca.view_all" in perms and "admin.audit.view" in perms
    # The Sites group: its menu, Master building, declaring, approving and its configuration.
    sites = sorted(p["code"] for p in items if p["module"] == "sites")
    assert sites == [
        "sites.access",
        "sites.approve",
        "sites.config.manage",
        "sites.config.view",
        "sites.disaster.declare",
        "sites.disaster.update",
        "sites.incident.declare",
        "sites.incident.update",
        "sites.master",
    ]
    assert not [code for code in perms if code.startswith("location.")]

    created = admin.post(
        "/api/admin/roles", json={"name": "Auditor", "permissions": ["admin.audit.view"]}
    )
    assert created.status_code == 201 and created.json["code"] == "auditor"
    rid = created.json["id"]

    rina = make_user(RINA, roles=["auditor"])
    rina_client = app.test_client()
    sign_in(rina_client, RINA, roles=["auditor"])
    assert rina_client.get("/api/admin/audit/events").status_code == 200

    admin.put(f"/api/admin/roles/{rid}", json={"name": "Auditor", "permissions": ["scca.access"]})
    assert rina_client.get("/api/admin/audit/events").status_code == 403
    assert rina_client.get("/api/scca/assessments").status_code in (200, 503)

    bad = admin.put(
        f"/api/admin/roles/{role_id('administrator')}", json={"name": "Admin", "permissions": []}
    )
    assert bad.status_code == 422
    assert admin.delete(f"/api/admin/roles/{role_id('administrator')}").status_code == 409
    assert admin.delete(f"/api/admin/roles/{rid}").status_code == 204
    assert make_user(RINA, roles=None).roles == []
    listed = {row["code"]: row["user_count"] for row in admin.get("/api/admin/roles").json["items"]}
    assert listed["administrator"] == 1 and "auditor" not in listed
    del rina


def test_menus_edit_reorder_hide_and_add(admin):
    menus = {m["code"]: m for m in admin.get("/api/admin/menus").json["items"]}
    scca_new = menus["scca.approval"]
    body = {
        **{
            k: scca_new[k]
            for k in ("label", "icon", "route", "parent_id", "sort_order", "permission")
        },
        "is_active": False,
    }
    body["label"] = "Start an SCCA"
    assert (
        admin.put(f"/api/admin/menus/{scca_new['id']}", json=body).json["label"] == "Start an SCCA"
    )
    tree = admin.get("/api/me/menu").json["items"]
    scca = next(item for item in tree if item["code"] == "scca")
    assert [c["code"] for c in scca["children"]] == [
        "scca.monitoring",
        "scca.manage",
        "scca.control_center",
    ]

    order = [{"id": menus["admin"]["id"], "parent_id": None, "sort_order": 5}]
    admin.put("/api/admin/menus/order", json={"items": order})
    assert admin.get("/api/me/menu").json["items"][0]["code"] == "admin"

    link = admin.post(
        "/api/admin/menus",
        json={
            "label": "BCM Policy",
            "icon": "i-lucide-book",
            "route": "/policy",
            "parent_id": menus["admin"]["id"],
            "sort_order": 99,
            "permission": "scca.access",
        },
    )
    assert link.status_code == 201
    assert admin.delete(f"/api/admin/menus/{link.json['id']}").status_code == 204
    assert admin.delete(f"/api/admin/menus/{menus['home']['id']}").status_code == 409
    nested = admin.post(
        "/api/admin/menus",
        json={"label": "Deep", "route": "/x", "parent_id": menus["admin.users"]["id"]},
    )
    assert nested.status_code == 422


GMAIL = {
    "name": "Gmail",
    "kind": "gmail",
    "host": "smtp.gmail.com",
    "port": 587,
    "security": "starttls",
    "username": "alanalkalifa77@gmail.com",
    "from_address": "alanalkalifa77@gmail.com",
    "from_name": "BCM Tools",
}
RESEND = {
    "name": "Resend",
    "kind": "resend",
    "host": "smtp.resend.com",
    "port": 465,
    "security": "ssl",
    "username": "resend",
    "from_address": "noreply@bemlanja.com",
    "from_name": "BCM Tools",
}
PROVIDERS = "/api/admin/settings/mail/providers"


def provider(name: str) -> SmtpProvider:
    return db.session.scalars(db.select(SmtpProvider).filter_by(name=name)).one()


def test_provider_passwords_and_api_keys_stay_encrypted(admin, app):
    assert admin.get(PROVIDERS).json == {"items": [], "active_id": None}
    created = admin.post(PROVIDERS, json={**GMAIL, "password": "app password here"})
    assert created.status_code == 201
    assert created.json["password_set"] is True and "password" not in created.json
    assert created.json["is_active"] is False
    row = provider("Gmail")
    assert "app password" not in row.password_encrypted
    assert secrets.decrypt(row.password_encrypted) == "app password here"

    updated = admin.put(f"{PROVIDERS}/{row.id}", json={**GMAIL, "from_name": "BCM"})
    assert updated.json["from_name"] == "BCM"
    assert secrets.decrypt(provider("Gmail").password_encrypted) == "app password here"

    admin.post(PROVIDERS, json={**RESEND, "password": "re_secret_api_key"})
    assert secrets.decrypt(provider("Resend").password_encrypted) == "re_secret_api_key"
    events = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event.like("admin.mail_provider_%"))
    ).all()
    assert [event.event for event in events] == [
        "admin.mail_provider_created",
        "admin.mail_provider_updated",
        "admin.mail_provider_created",
    ]
    assert all(
        "app password" not in str(e.detail) and "re_secret" not in str(e.detail) for e in events
    )


def test_provider_names_are_unique_and_kinds_checked(admin, app):
    admin.post(PROVIDERS, json=GMAIL)
    clash = admin.post(PROVIDERS, json={**RESEND, "name": "Gmail"})
    assert clash.status_code == 422 and "name" in clash.json["details"]
    bad = admin.post(PROVIDERS, json={**RESEND, "kind": "sendgrid"})
    assert bad.status_code == 422


def test_admin_switches_the_active_provider(admin, app, outbox):
    """`outbox` makes "Test SMTP" the active provider."""
    gmail = admin.post(PROVIDERS, json={**GMAIL, "password": "app-pass"}).json
    resend = admin.post(PROVIDERS, json=RESEND).json

    no_key = admin.post(f"{PROVIDERS}/{resend['id']}/activate")
    assert no_key.status_code == 409 and "API key" in no_key.json["message"]
    admin.put(f"{PROVIDERS}/{resend['id']}", json={**RESEND, "password": "re_key"})

    listed = admin.post(f"{PROVIDERS}/{resend['id']}/activate").json
    assert listed["active_id"] == resend["id"]
    assert [row["name"] for row in listed["items"] if row["is_active"]] == ["Resend"]
    assert listed["items"][0]["name"] == "Resend"

    assert mail.send(["rina@example.co.id"], "Hello", "<p>x</p>") is True
    assert outbox[-1]["From"] == "BCM Tools <noreply@bemlanja.com>"
    emails = admin.get("/api/admin/audit/emails").json["items"]
    assert emails[0]["provider"] == "Resend"

    activated = db.session.scalars(
        db.select(AuditEvent).filter_by(event="admin.mail_provider_activated")
    ).one()
    assert activated.detail["previous"] == "Test SMTP"

    assert admin.delete(f"{PROVIDERS}/{resend['id']}").status_code == 409
    assert admin.delete(f"{PROVIDERS}/{gmail['id']}").status_code == 204

    off = admin.post(f"{PROVIDERS}/{resend['id']}/deactivate").json
    assert off["active_id"] is None
    assert mail.send(["rina@example.co.id"], "Hello", "<p>x</p>") is False
    assert (
        "no SMTP provider is active"
        in db.session.scalars(db.select(EmailOutbox).order_by(EmailOutbox.id.desc()))
        .first()
        .last_error
    )


def test_a_provider_can_be_tested_before_it_is_used(admin, monkeypatch, outbox):
    resend = admin.post(PROVIDERS, json={**RESEND, "password": "re_key"}).json
    used = []
    monkeypatch.setattr(mail, "transport", lambda settings, message: used.append(settings.name))
    ok = admin.post(f"{PROVIDERS}/{resend['id']}/test", json={}).json
    assert ok == {"to": ALAN["email"], "provider": "Resend", "sent": True, "error": None}
    assert used == ["Resend"]
    assert provider("Resend").is_active is False


def test_send_test_email_reports_smtp_errors(admin, monkeypatch, outbox):
    active = provider("Test SMTP")
    ok = admin.post(f"{PROVIDERS}/{active.id}/test", json={}).json
    assert ok["sent"] is True and ok["error"] is None
    assert outbox[-1]["Subject"] == "BCM Tools test email"
    assert outbox[-1]["From"] == "BCM Tools <bcm@example.com>"

    def broken(settings, message):
        raise OSError("535 Username and Password not accepted")

    monkeypatch.setattr(mail, "transport", broken)
    failed = admin.post(f"{PROVIDERS}/{active.id}/test", json={"to": "x@example.com"}).json
    assert failed["sent"] is False and "535" in failed["error"]
    emails = admin.get("/api/admin/audit/emails?status=failed").json["items"]
    assert emails[0]["to"] == ["x@example.com"] and emails[0]["attempts"] == 1
    assert emails[0]["provider"] == "Test SMTP"

    monkeypatch.setattr(mail, "transport", lambda settings, message: outbox.append(message))
    retried = admin.post(f"/api/admin/audit/emails/{emails[0]['id']}/retry").json
    assert retried["status"] == "sent"
    assert db.session.get(EmailOutbox, emails[0]["id"]).attempts == 2


def test_email_without_settings_fails_softly(app):
    assert mail.send(["a@example.com"], "Hi", "<p>x</p>") is False
    row = db.session.scalars(db.select(EmailOutbox)).one()
    assert row.status == "failed" and "Email settings" in row.last_error


def test_dummy_recipients_are_filtered_and_real_recipients_still_send(app, admin, monkeypatch):
    monkeypatch.setattr(mail, "transport", lambda settings, message: None)
    row = mail.save_provider(
        None,
        {
            "name": "Test SMTP",
            "kind": "resend",
            "host": "smtp.test.local",
            "port": 587,
            "security": "starttls",
            "username": "u",
            "from_address": "noreply@cimbniaga.co.id",
            "from_name": "BCM Tools",
        },
        None,
        "pw",
    )
    mail.activate(row, None)
    db.session.commit()

    # Mixed list drops dummy addresses and delivers only to real ones.
    assert mail.send(
        ["real@cimbniaga.co.id", "demo.alan@example.com", "a@b.test"], "Hi", "<p>x</p>"
    )
    latest = db.session.scalars(db.select(EmailOutbox).order_by(EmailOutbox.id.desc())).first()
    assert latest.status == "sent"
    assert latest.to == ["real@cimbniaga.co.id"]

    # When TESTING is off and all recipients are dummy, sending is skipped cleanly.
    app.config["TESTING"] = False
    try:
        assert mail.send(["demo.alan@example.com", "r@example.co.id"], "Hi", "<p>x</p>") is False
    finally:
        app.config["TESTING"] = True


def test_audit_log_lists_sign_ins(admin, app):
    make_user(RINA, password=PASSWORD)
    other = app.test_client()
    other.post("/api/auth/login", json={"username": RINA["email"], "password": "bad"})
    rows = admin.get("/api/admin/audit/events?kind=auth").json["items"]
    assert rows[0]["event"] == "auth.login_failed" and rows[0]["username"] == RINA["email"]
    assert re.match(r"\d{4}-\d\d-\d\dT", rows[0]["created_at"])


def test_bootstrap_admin_is_idempotent(app):
    from app.services.auth import users

    user, password = users.bootstrap_admin("Boss@Example.com", "Big Boss")
    assert password and user.username == "boss@example.com" and user.display_name == "Big Boss"
    assert user.must_change_password is True
    assert [role.code for role in user.roles] == ["administrator"]
    again, second = users.bootstrap_admin("boss@example.com")
    assert again.id == user.id and second is None
    events = db.session.scalars(db.select(AuditEvent).filter_by(event="admin.bootstrap")).all()
    assert len(events) == 1


def test_menu_groups_hold_groups_three_deep(admin):
    menus = {m["code"]: m for m in admin.get("/api/admin/menus").json["items"]}
    scca = menus["scca"]

    def add(label, parent_id, route=None):
        response = admin.post(
            "/api/admin/menus",
            json={"label": label, "route": route, "parent_id": parent_id, "sort_order": 90},
        )
        return response

    reports = add("Reports", scca["id"])
    assert reports.status_code == 201, reports.json
    exports = add("Exports", reports.json["id"])
    assert exports.status_code == 201, exports.json
    page = add("Excel parity", exports.json["id"], "/scca/monitoring?tab=register")
    assert page.status_code == 201, page.json

    too_deep = add("Deeper", page.json["id"])
    assert too_deep.status_code == 422  # a page can't hold menus
    fourth = add("Fourth group", exports.json["id"])
    assert fourth.status_code == 201
    deepest = add("Too deep", fourth.json["id"], "/scca")
    assert deepest.status_code == 422
    assert "three groups deep" in deepest.json["details"]["parent_id"]

    # A group can't move under its own child.
    cycle = admin.put(
        "/api/admin/menus/order",
        json={
            "items": [{"id": reports.json["id"], "parent_id": exports.json["id"], "sort_order": 1}]
        },
    )
    assert cycle.status_code == 422

    tree = admin.get("/api/me/menu").json["items"]
    node = next(item for item in tree if item["code"] == "scca")
    group = next(item for item in node["children"] if item["label"] == "Reports")
    inner = group["children"][0]
    assert inner["label"] == "Exports"
    # The empty "Fourth group" is hidden; the page shows.
    assert [child["label"] for child in inner["children"]] == ["Excel parity"]


def test_the_same_menu_label_can_be_used_in_different_groups(admin):
    """Monitoring, Manage and Approval repeat across groups: the code is made unique."""
    menus = {m["code"]: m for m in admin.get("/api/admin/menus").json["items"]}

    def add(label, parent_code, **extra):
        response = admin.post(
            "/api/admin/menus",
            json={"label": label, "parent_id": menus[parent_code]["id"], "sort_order": 90, **extra},
        )
        assert response.status_code == 201, response.json
        return response.json

    first = add("Monitoring", "scca")
    second = add("Monitoring", "ra")
    inside = add("Sub group", "disaster")
    other = add("Sub group", "incident")
    again = add("Sub group", "incident")
    assert first["code"] == "monitoring"
    assert second["code"] == "ra.monitoring.2"  # ra.monitoring is a built-in menu
    assert (inside["code"], other["code"]) == ("sub.group", "incident.sub.group")
    assert again["code"] == "incident.sub.group.2"
    # A group can be put inside the group just made, with the same label again.
    nested = admin.post(
        "/api/admin/menus",
        json={"label": "Sub group", "parent_id": other["id"], "sort_order": 90},
    )
    assert nested.status_code == 201 and nested.json["parent_id"] == other["id"]
    assert len({m["code"] for m in admin.get("/api/admin/menus").json["items"]}) == len(
        admin.get("/api/admin/menus").json["items"]
    )

    # A code typed on purpose that is taken is still refused.
    taken = admin.post("/api/admin/menus", json={"label": "Another", "code": "monitoring"})
    assert taken.status_code == 422 and "code" in taken.json["details"]

    # A long label keeps the code inside its 64 characters.
    long_label = add("Very " * 12 + "long", "scca")
    assert len(long_label["code"]) <= 64


def test_master_data_holds_only_its_own_masters(admin):
    # A database from before the change still has the shortcuts into the BIA configuration;
    # `sync` removes them, so Master data keeps the masters it owns.
    group = db.session.scalars(db.select(Menu).filter_by(code="admin.masterdata")).one()
    db.session.add(
        Menu(
            code="masterdata.expected",
            label="Expected MTD",
            route="/admin/bianca-config?tab=impact&impact=expected-mtd",
            parent_id=group.id,
            sort_order=60,
        )
    )
    # Organization structure was a Master data entry until 2026-12-02.
    db.session.add(
        Menu(
            code="masterdata.structure",
            label="Organization structure",
            route="/masterdata/organization",
            parent_id=group.id,
            sort_order=20,
        )
    )
    db.session.commit()
    rbac.sync()

    tree = admin.get("/api/me/menu").json["items"]
    administration = next(item for item in tree if item["code"] == "admin")
    master_data = next(i for i in administration["children"] if i["code"] == "admin.masterdata")
    assert [child["code"] for child in master_data["children"]] == [
        "masterdata.bcm_roles",
        "masterdata.building",
        "masterdata.hazards",
        "masterdata.historical_data",
        "masterdata.mtd",
        "masterdata.business_function",
        "masterdata.bcp_scenario",
    ]
    # The BIA configuration and Applications keep their own Administration menus.
    codes = {child["code"] for child in administration["children"]}
    assert {"admin.bianca-config", "admin.applications", "admin.organization"} <= codes


def test_a_users_location_lookup_lists_buildings_in_service_by_name_or_code(admin):
    from app.models import RaLocation
    from tests.ra.ra_seed import ADDRESS

    def building(name, code, kind="head_office", **fields):
        row = RaLocation(
            kind=kind,
            name=name,
            code=code,
            **{**ADDRESS, "is_active": True, "approval_status": "approved", **fields},
        )
        db.session.add(row)
        return row

    building("Griya CIMB Niaga 2", "HO-0001")
    building("KC Fatmawati", "BR-0002", kind="branch")
    building("Menara 100%", "HO-0003")
    building("Old office", "HO-0004", is_active=False)
    building("New office", "HO-0005", approval_status="pending", approval_action="register")
    db.session.commit()

    def names(**query):
        answer = admin.get("/api/admin/users/buildings", query_string=query)
        assert answer.status_code == 200
        return [(row["code"], row["name"], row["kind"]) for row in answer.json["items"]]

    # In service only: head office buildings first, then branches, by name.
    assert names() == [
        ("HO-0001", "Griya CIMB Niaga 2", "head_office"),
        ("HO-0003", "Menara 100%", "head_office"),
        ("BR-0002", "KC Fatmawati", "branch"),
    ]
    assert names(q="fatma") == [("BR-0002", "KC Fatmawati", "branch")]
    assert names(q="ho-0001") == [("HO-0001", "Griya CIMB Niaga 2", "head_office")]
    # A wildcard is a plain character.
    assert names(q="%") == [("HO-0003", "Menara 100%", "head_office")]
    assert set(admin.get("/api/admin/users/buildings").json["items"][0]) == {
        "id",
        "code",
        "name",
        "kind",
    }
