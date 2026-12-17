import re
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, PasswordResetToken
from app.services.auth import users
from tests.conftest import ALAN, CSRF, PASSWORD, RINA, make_user, sign_in


def login(client, username=ALAN["email"], password=PASSWORD):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def forgot(client, username):
    """POST /api/auth/forgot. The email goes after the answer, when the server closes the
    response (gunicorn always does; the test client only when asked)."""
    response = client.post("/api/auth/forgot", json={"username": username})
    response.close()
    return response


def csrf_from(response) -> str:
    return response.json["csrf_token"]


def test_health(client):
    assert client.get("/api/health").json == {"status": "ok", "version": "dev"}
    assert client.get("/api/health/ready").status_code == 200


def test_login_with_email_and_password(app, client):
    make_user(ALAN, password=PASSWORD)
    response = login(client, "  Alan@Example.co.id ")
    assert response.status_code == 200
    me = response.json
    assert me["username"] == "alan@example.co.id"
    assert me["name"] == "Alan Alkalifa"
    assert [role["code"] for role in me["roles"]] == ["bcm_user"]
    assert "scca.access" in me["permissions"] and "admin.users.manage" not in me["permissions"]
    assert me["must_change_password"] is False and me["csrf_token"]

    assert client.get("/api/me").json["username"] == "alan@example.co.id"
    events = [row.event for row in db.session.scalars(db.select(AuditEvent))]
    assert events == ["auth.login"]


def test_wrong_password_unknown_id_and_inactive_say_the_same(app, client):
    alan = make_user(ALAN, password=PASSWORD)
    for username, password in ((ALAN["email"], "nope"), ("ghost@example.co.id", PASSWORD)):
        response = login(client, username, password)
        assert response.status_code == 401
        assert response.json == {
            "error": "invalid_credentials",
            "message": "Invalid ID or password.",
        }
    alan.is_active = False
    db.session.commit()
    assert login(client).json["error"] == "invalid_credentials"


def test_five_failures_lock_the_account_until_unlocked(app, client):
    alan = make_user(ALAN, password=PASSWORD)
    for _ in range(5):
        assert login(client, password="wrong-password-1").status_code == 401
    locked = login(client)
    assert locked.status_code == 401 and locked.json["error"] == "locked"
    assert users.is_locked(alan)

    alan.locked_until = alan.locked_until - timedelta(minutes=16)
    db.session.commit()
    assert login(client).status_code == 200


def test_login_is_rate_limited_per_id(app, client):
    make_user(ALAN, password=PASSWORD)
    codes = [login(client, password="wrong-password-1").status_code for _ in range(11)]
    assert codes[-1] == 429


def test_writes_need_the_csrf_token(app, client):
    make_user(ALAN, password=PASSWORD)
    token = csrf_from(login(client))
    no_token = client.post("/api/auth/logout")
    assert no_token.status_code == 403 and no_token.json["error"] == "csrf_failed"
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": token}).status_code == 204
    assert client.get("/api/me").status_code == 401


def test_session_is_dropped_when_the_user_is_deactivated(app, client):
    alan = sign_in(client, ALAN)
    assert client.get("/api/me").status_code == 200
    alan.is_active = False
    db.session.commit()
    assert client.get("/api/me").status_code == 401


def test_role_changes_apply_on_the_next_request(app, client):
    sign_in(client, ALAN, roles=["viewer"])
    assert client.post("/api/scca/assessments", json={}).status_code == 403
    make_user(ALAN, roles=["bcm_user"])
    assert "scca.create" in client.get("/api/me").json["permissions"]


def test_no_role_no_access(app, client):
    sign_in(client, RINA, roles=[])
    me = client.get("/api/me").json
    assert me["roles"] == [] and me["permissions"] == []
    assert client.get("/api/scca/assessments").status_code == 403
    assert client.get("/api/users").status_code == 403
    menu = client.get("/api/me/menu").json["items"]
    assert [item["code"] for item in menu] == ["home"]


def test_temporary_password_must_be_changed_first(app, client):
    alan = make_user(ALAN)
    users.set_password(alan, PASSWORD, temporary=True)
    db.session.commit()
    token = csrf_from(login(client))
    headers = {"X-CSRF-Token": token}
    blocked = client.get("/api/scca/assessments")
    assert blocked.status_code == 403 and blocked.json["error"] == "password_change_required"
    assert client.get("/api/me").json["must_change_password"] is True

    weak = client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "password": "short"},
        headers=headers,
    )
    assert weak.status_code == 422 and "12 characters" in weak.json["details"]["password"]
    same = client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "password": PASSWORD},
        headers=headers,
    )
    assert same.status_code == 422
    changed = client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "password": "Brand-new-pass-77"},
        headers=headers,
    )
    assert changed.status_code == 200 and changed.json["must_change_password"] is False
    assert client.get("/api/scca/assessments").status_code == 200


def test_recent_passwords_cannot_be_reused(app):
    alan = make_user(ALAN, password=PASSWORD)
    users.set_password(alan, "Second-password-2")
    try:
        users.set_password(alan, PASSWORD)
    except Exception as error:  # noqa: BLE001
        assert "last 5" in str(error.details["password"])
    else:
        raise AssertionError("reused password was accepted")


def test_forgot_and_reset_password(app, client, outbox):
    make_user(ALAN, password=PASSWORD)
    unknown = forgot(client, "ghost@example.co.id")
    assert unknown.status_code == 202 and outbox == []

    response = forgot(client, ALAN["email"])
    assert response.status_code == 202 and response.json == unknown.json
    assert len(outbox) == 1 and outbox[0]["To"] == ALAN["email"]
    html = outbox[0].get_body(("html",)).get_content()
    token = re.search(r"reset-password#token=([\w-]+)", html).group(1)

    bad = client.post("/api/auth/reset", json={"token": "nope", "password": "Another-pass-55"})
    assert bad.status_code == 422
    assert (
        client.post(
            "/api/auth/reset", json={"token": token, "password": "Another-pass-55"}
        ).status_code
        == 204
    )
    again = client.post("/api/auth/reset", json={"token": token, "password": "Another-pass-66"})
    assert again.status_code == 422
    assert login(client, password="Another-pass-55").status_code == 200
    assert db.session.scalars(db.select(PasswordResetToken)).one().used_at is not None


def test_ldap_users_cannot_sign_in_with_a_local_password_yet(app, client):
    alan = make_user(ALAN, password=PASSWORD)
    alan.auth_provider = "ldap"
    db.session.commit()
    assert login(client).status_code == 401


def test_menu_follows_permissions(app, client):
    sign_in(client, ALAN, roles=["bcm_user"])
    tree = client.get("/api/me/menu").json["items"]
    assert [item["code"] for item in tree] == [
        "home",
        "scca",
        "bianca",
        "bcp",
        "ra",
        "ra_branch",
        "locations",
        "tasks",
    ]
    assert [child["route"] for child in tree[1]["children"]] == [
        "/scca/monitoring",
        "/scca/manage",
        "/scca/approval",
    ]
    assert [child["route"] for child in tree[2]["children"]] == [
        "/bianca/manage",
        "/bianca/approval",
    ]
    # BCP Monitoring is open to every BCP user, scoped by role (as SCCA and RA).
    assert [child["route"] for child in tree[3]["children"]] == [
        "/bcp/monitoring",
        "/bcp/manage",
        "/bcp/approval",
    ]
    assert [child["route"] for child in tree[4]["children"]] == [
        "/ra/monitoring",
        "/ra/manage",
        "/ra/approval",
    ]
    assert [child["route"] for child in tree[5]["children"]] == [
        "/ra-branch/monitoring",
        "/ra-branch/manage",
        "/ra-branch/approval",
    ]
    # Sites: the building map, then Disaster and Incident under it, each with its Guidebook.
    sites = tree[6]
    assert sites["label"] == "Sites"
    assert [child["code"] for child in sites["children"]] == [
        "locations.map",
        "disaster",
        "incident",
    ]
    assert [child["route"] for child in sites["children"][1]["children"]] == [
        "/disasters/monitoring",
        "/disasters",
        "/disasters/approval",
        "/disasters/guidebook",
    ]
    assert [child["route"] for child in sites["children"][2]["children"]] == [
        "/incidents/monitoring",
        "/incidents",
        "/incidents/approval",
        "/incidents/guidebook",
    ]

    sign_in(client, ALAN, roles=["bcm_management"])
    tree = client.get("/api/me/menu").json["items"]
    assert [child["code"] for child in tree[1]["children"]] == [
        "scca.monitoring",
        "scca.manage",
        "scca.approval",
    ]

    sign_in(client, ALAN, roles=["administrator"])
    tree = client.get("/api/me/menu").json["items"]
    assert [item["code"] for item in tree] == [
        "home",
        "scca",
        "bianca",
        "bcp",
        "ra",
        "ra_branch",
        "locations",
        "tasks",
        "admin",
    ]
    # Task Management is one page, across every module.
    assert (tree[7]["route"], tree[7]["children"]) == ("/tasks", [])
    assert [child["code"] for child in tree[8]["children"]] == [
        "admin.users",
        "admin.roles",
        "admin.menus",
        "admin.mail",
        "admin.organization",
        "admin.masterdata",
        "admin.applications",
        "admin.scca_config",
        "admin.scca_migration",
        "admin.ra_config",
        "admin.ra_migration",
        "admin.sites_config",
        "admin.audit",
        "admin.bianca-config",
        "admin.bcp-config",
    ]
    # BIA configuration is a group: one submenu per tab of /admin/bianca-config.
    config = next(child for child in tree[8]["children"] if child["code"] == "admin.bianca-config")
    assert config["route"] is None
    assert [(child["code"], child["route"]) for child in config["children"]] == [
        (f"bianca_config.{tab}", f"/admin/bianca-config?tab={tab}")
        for tab in (
            "versions",
            "personnel",
            "lists",
            "impact",
            "locations",
            "guides",
            "steps",
            "windows",
            "reminders",
            "email-templates",
            "changes",
        )
    ]
    sign_in(client, ALAN, roles=["bcm_admin"])
    tree = client.get("/api/me/menu").json["items"]
    admin = next(item for item in tree if item["code"] == "admin")
    master_data = next(child for child in admin["children"] if child["code"] == "admin.masterdata")
    assert any(
        child["code"] == "masterdata.building" and child["route"] == "/masterdata/masterbuilding"
        for child in master_data["children"]
    )
    bia_cfg = next(child for child in admin["children"] if child["code"] == "admin.bianca-config")
    assert [child["code"] for child in bia_cfg["children"]] == [
        "bianca_config.reminders",
    ]
    bcp_cfg = next(child for child in admin["children"] if child["code"] == "admin.bcp-config")
    assert [child["code"] for child in bcp_cfg["children"]] == [
        "bcp_config.reminders",
        "bcp_config.email-templates",
    ]


def test_photo_upload(app, client):
    sign_in(client, ALAN)
    assert client.get("/api/me/photo").status_code == 404
    bad = client.put(
        "/api/me/photo",
        data={"photo": (b"x", "a.txt", "text/plain")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 422
    import io

    ok = client.put(
        "/api/me/photo",
        data={"photo": (io.BytesIO(b"\x89PNG fake"), "me.png", "image/png")},
        content_type="multipart/form-data",
    )
    assert ok.status_code == 200
    assert client.get("/api/me/photo").data == b"\x89PNG fake"
    assert client.get("/api/me/profile").json["has_photo"] is True
    assert client.delete("/api/me/photo").status_code == 204


def test_profile_shows_the_hr_fields_and_the_direct_supervisor(app, client):
    from app.models import User

    sign_in(client, ALAN)
    make_user(RINA, roles=[])
    with app.app_context():
        boss = db.session.scalars(db.select(User).filter_by(email=RINA["email"])).one()
        boss.employee_id = "N0002"
        me = db.session.scalars(db.select(User).filter_by(email=ALAN["email"])).one()
        me.employee_id, me.org_level, me.directorate = "N0001", "D-3", "OTAAI"
        me.sub_directorate, me.org_group, me.division = "IT", "IT Ops", "Infra"
        me.city, me.province = "Jakarta", "DKI Jakarta"
        me.supervisor_nip, me.supervisor_name, me.supervisor_email = "N0002", "Rina", RINA["email"]
        users.link_supervisor(me)
        db.session.commit()
        boss_id = boss.id
    profile = client.get("/api/me/profile").json
    assert profile["employee_id"] == "N0001"
    assert (profile["directorate"], profile["sub_directorate"], profile["org_group"]) == (
        "OTAAI",
        "IT",
        "IT Ops",
    )
    assert (profile["division"], profile["org_level"]) == ("Infra", "D-3")
    assert (profile["city"], profile["province"]) == ("Jakarta", "DKI Jakarta")
    assert profile["supervisor_nip"] == "N0002"
    assert profile["supervisor_name"] == "Rina"
    assert profile["supervisor_email"] == RINA["email"]
    assert profile["supervisor"]["id"] == boss_id
    assert profile["supervisor"]["email"] == RINA["email"]


def test_user_search_lists_active_users_and_filters_by_permission(app, client):
    sign_in(client, ALAN)
    make_user(RINA, roles=[])
    ghost = make_user({"email": "ghost@example.co.id", "name": "Ghost"})
    ghost.is_active = False
    db.session.commit()
    names = [row["display_name"] for row in client.get("/api/users").json["items"]]
    assert names == ["Alan Alkalifa", "Rina"]
    names = [
        row["display_name"] for row in client.get("/api/users?permission=scca.access").json["items"]
    ]
    assert names == ["Alan Alkalifa"]


@pytest.mark.parametrize("role", ["ra_hq_user", "ra_branch_user"])
def test_ra_only_users_can_search_signers(app, client, role):
    """Without SCCA, an RA or RA Branch user still picks signers, the LIC and the LICOM."""
    sign_in(client, ALAN, roles=[role])
    assert "scca.access" not in client.get("/api/me").json["permissions"]
    side = "ra.access" if role == "ra_hq_user" else "ra_branch.access"
    response = client.get(f"/api/users?q=alan&permission={side}")
    assert response.status_code == 200
    assert [row["display_name"] for row in response.json["items"]] == ["Alan Alkalifa"]


def test_csrf_header_constant_matches_fixture():
    assert CSRF


def test_sync_deletes_retired_menus_and_nests_the_crisis_groups(app):
    """An older build sharing the database adds Location > Buildings and Sites > Guidebook back
    and Disaster and Incident at the top level; the next sync puts it right."""
    from app.models import Menu
    from app.services.admin import rbac

    rbac.sync()
    sites = db.session.scalar(db.select(Menu).filter_by(code="locations"))
    db.session.add(Menu(code="locations.register", label="Buildings", parent_id=sites.id))
    db.session.add(Menu(code="locations.guidebook", label="Guidebook", parent_id=sites.id))
    disaster = db.session.scalar(db.select(Menu).filter_by(code="disaster"))
    disaster.parent_id, disaster.sort_order = None, 44
    db.session.commit()

    rbac.sync()
    for code in ("locations.register", "locations.guidebook"):
        assert db.session.scalar(db.select(Menu).filter_by(code=code)) is None
    assert (disaster.parent_id, disaster.sort_order) == (sites.id, 50)
