"""Auth hardening (security review 30 Nov 2026, AUTH-02 to AUTH-09)."""

import io
import json
import re
import time

import pytest

from app import create_app
from app.extensions import db
from app.models import AuditEvent, EmailOutbox, PasswordResetToken, Role
from app.services.auth import passwords, users
from tests.conftest import ALAN, PASSWORD, RINA, make_user, sign_in

ADMIN = {"email": "root@example.co.id", "name": "Root"}


def login(client, username=ALAN["email"], password=PASSWORD):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def forgot(client, username):
    response = client.post("/api/auth/forgot", json={"username": username})
    response.close()  # the email goes when the server closes the answer
    return response


def reset_token(message) -> str:
    html = message.get_body(("html",)).get_content()
    return re.search(r"reset-password#token=([\w-]+)", html).group(1)


# --- AUTH-02: a new password or ID ends the user's other sessions ---------------------------


def test_changing_the_password_signs_out_the_other_sessions(app, client):
    make_user(ALAN, password=PASSWORD)
    other = app.test_client()
    assert login(other).status_code == 200
    token = login(client).json["csrf_token"]

    changed = client.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "password": "Brand-new-pass-77"},
        headers={"X-CSRF-Token": token},
    )
    assert changed.status_code == 200
    assert changed.json["csrf_token"] != token  # a new session for the one that changed it
    assert client.get("/api/me").status_code == 200
    assert other.get("/api/me").status_code == 401


def test_a_reset_link_signs_out_every_session_and_voids_older_links(app, client, outbox):
    make_user(ALAN, password=PASSWORD)
    other = app.test_client()
    assert login(other).status_code == 200
    forgot(client, ALAN["email"])
    forgot(client, ALAN["email"])
    first, second = (reset_token(message) for message in outbox)

    done = client.post("/api/auth/reset", json={"token": second, "password": "Brand-new-pass-77"})
    assert done.status_code == 204
    assert other.get("/api/me").status_code == 401
    older = client.post("/api/auth/reset", json={"token": first, "password": "Another-pass-88"})
    assert older.status_code == 422
    assert all(row.used_at for row in db.session.scalars(db.select(PasswordResetToken)))


def test_an_admin_changing_a_users_id_or_password_signs_them_out(app, client):
    rina = make_user(RINA, password=PASSWORD)
    rina_client = app.test_client()
    assert login(rina_client, RINA["email"]).status_code == 200
    sign_in(client, ADMIN, roles=["administrator"])

    url = f"/api/admin/users/{rina.id}"
    assert client.put(url, json={"email": "rina.new@example.co.id"}).status_code == 200
    assert rina_client.get("/api/me").status_code == 401

    assert login(rina_client, "rina.new@example.co.id").status_code == 200
    reset = client.post(f"{url}/reset-password", json={"password": "Temporary-pass-9"})
    assert reset.status_code == 200
    assert rina_client.get("/api/me").status_code == 401


def test_an_admin_changing_their_own_password_stays_signed_in(app, client):
    root = sign_in(client, ADMIN, roles=["administrator"])
    url = f"/api/admin/users/{root.id}/reset-password"
    assert client.post(url, json={"password": "Temporary-pass-9"}).status_code == 200
    assert client.get("/api/me").status_code == 200


# --- AUTH-06: an absolute session limit -------------------------------------------------------


def test_a_session_ends_after_the_maximum_age_however_active(app, client):
    sign_in(client, ALAN)
    assert client.get("/api/me").status_code == 200
    with client.session_transaction() as session:
        session["login_at"] = int(time.time()) - 13 * 3600
    assert client.get("/api/me").status_code == 401


# --- AUTH-03: no user enumeration --------------------------------------------------------------


def test_an_unknown_id_costs_a_password_check_and_locks_like_a_real_one(app, client, monkeypatch):
    make_user(ALAN, password=PASSWORD)
    checks = []
    real_verify = passwords.verify
    monkeypatch.setattr(
        passwords,
        "verify",
        lambda hashed, password: checks.append(1) or real_verify(hashed, password),
    )
    assert login(client, "ghost@example.co.id").json["error"] == "invalid_credentials"
    assert len(checks) == 1

    for username in (ALAN["email"], "nobody@example.co.id"):
        answers = [login(client, username, "wrong-password-1").json["error"] for _ in range(5)]
        assert answers == ["invalid_credentials"] * 5
        assert login(client, username, "wrong-password-1").json["error"] == "locked", username


def test_forgot_is_limited_per_id(app, client, outbox):
    make_user(ALAN, password=PASSWORD)
    for _ in range(3):
        forgot(client, ALAN["email"])
    assert len(outbox) == 3
    assert forgot(client, ALAN["email"]).status_code == 202
    assert len(outbox) == 3


# --- AUTH-08: guesses of the current password are limited -------------------------------------


def test_change_password_attempts_are_limited(app, client):
    make_user(ALAN, password=PASSWORD)
    token = login(client).json["csrf_token"]
    codes = [
        client.post(
            "/api/auth/password",
            json={"current_password": f"Guess-number-{n}", "password": "Brand-new-pass-77"},
            headers={"X-CSRF-Token": token},
        ).status_code
        for n in range(6)
    ]
    assert codes == [422] * 5 + [429]


# --- AUTH-09: sent reset emails keep no token -------------------------------------------------


def test_a_sent_reset_email_is_stored_without_its_token(app, client, outbox):
    make_user(ALAN, password=PASSWORD)
    forgot(client, ALAN["email"])
    token = reset_token(outbox[0])
    row = db.session.scalars(db.select(EmailOutbox)).one()
    assert row.status == "sent" and token not in row.html_body
    assert "reset-password#token=[redacted]" in row.html_body


# --- AUTH-04: managing users doesn't reach Administrator --------------------------------------


@pytest.fixture
def helpdesk(app, client):
    """A client signed in as Rina, whose role can manage users but not roles."""
    admin = app.test_client()
    sign_in(admin, ADMIN, roles=["administrator"])
    created = admin.post(
        "/api/admin/roles",
        json={"name": "Helpdesk", "permissions": ["admin.users.manage", "scca.access"]},
    )
    assert created.status_code == 201
    sign_in(client, RINA, roles=["helpdesk"])
    return client


def _role(code: str) -> int:
    return db.session.scalars(db.select(Role.id).filter_by(code=code)).one()


def test_a_user_manager_cannot_grant_roles_beyond_their_own(app, helpdesk):
    rina = users.get_by_username(RINA["email"])
    me = f"/api/admin/users/{rina.id}"
    escalate = helpdesk.put(me, json={"role_ids": [_role("helpdesk"), _role("administrator")]})
    assert escalate.status_code == 422 and "role_ids" in escalate.json["details"]
    created = helpdesk.post(
        "/api/admin/users",
        json={"email": "x@example.co.id", "display_name": "X", "role_ids": [_role("bcm_user")]},
    )
    assert created.status_code == 422  # BCM User holds permissions Helpdesk doesn't
    viewer_like = helpdesk.post(
        "/api/admin/users",
        json={"email": "y@example.co.id", "display_name": "Y", "role_ids": [_role("helpdesk")]},
    )
    assert viewer_like.status_code == 201


def test_a_user_manager_cannot_take_over_an_administrator(app, helpdesk):
    root = users.get_by_username(ADMIN["email"])
    url = f"/api/admin/users/{root.id}"
    for response in (
        helpdesk.post(f"{url}/reset-password", json={"password": "Temporary-pass-9"}),
        helpdesk.put(url, json={"email": "mine@example.co.id"}),
        helpdesk.put(url, json={"is_active": False}),
    ):
        assert response.status_code == 422, response.json
    assert users.get_by_username(ADMIN["email"]).is_active
    plain = make_user({"email": "p@example.co.id", "name": "P"}, roles=["helpdesk"])
    ok = helpdesk.post(
        f"/api/admin/users/{plain.id}/reset-password", json={"password": "Temporary-pass-9"}
    )
    assert ok.status_code == 200


# --- AUTH-05: the client IP behind several proxies ---------------------------------------------


def test_the_client_ip_is_read_behind_the_configured_number_of_proxies(app):
    behind_two = create_app(
        {**app.config, "TRUSTED_PROXY_HOPS": 2, "SQLALCHEMY_DATABASE_URI": "sqlite://"}
    )
    with behind_two.app_context():
        db.create_all()
        client = behind_two.test_client()
        client.post(
            "/api/auth/login",
            json={"username": "ghost@example.co.id", "password": "x"},
            headers={"X-Forwarded-For": "203.0.113.7, 76.76.21.21"},
        )
        row = db.session.scalars(db.select(AuditEvent)).one()
        assert row.ip == "203.0.113.7"
        db.session.remove()
        db.drop_all()


def test_hr_import_by_a_user_manager_keeps_an_administrators_email(app, helpdesk):
    root = users.get_by_username(ADMIN["email"])
    root.employee_id = "9001"
    db.session.commit()
    csv = b"NIP,Emp Name,Email Address\n9001,Root,attacker@example.co.id\n"
    response = helpdesk.post(
        "/api/admin/users/import",
        data={"file": (io.BytesIO(csv), "hr.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.json
    row = response.json["rows"][0]
    assert "email" not in row["changes"] and row["remark"].startswith("Email not changed")
    assert users.get_by_username(ADMIN["email"]) is not None


def test_a_kept_email_does_not_hide_the_rows_unit_warning(app, helpdesk):
    root = users.get_by_username(ADMIN["email"])
    root.employee_id = "9001"
    db.session.commit()
    csv = (
        b"NIP,Emp Name,Email Address,Directorate,Sub Directorate,Group\n"
        b"9001,Root,attacker@example.co.id,Nowhere,Lost,Team\n"
    )
    response = helpdesk.post(
        "/api/admin/users/import",
        data={"file": (io.BytesIO(csv), "hr.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.json
    assert response.json["unit_warnings"] == 1
    (row,) = response.json["rows"]
    assert row["unit_warning"] is True
    assert row["remark"].startswith("Unit not in the organization structure; Email not changed")


# --- Round 2 (R2-01 to R2-06, I1, I3) ----------------------------------------------------------


def test_unknown_ids_answer_like_real_accounts_over_time(app, client, monkeypatch):
    """R2-01: failures count until a lock (not a short window), then lock for 15 minutes."""
    from app.services.auth import ratelimit

    make_user(ALAN, password=PASSWORD)
    clock = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    answers = {}
    for username in (ALAN["email"], "nobody@example.co.id"):
        for _ in range(4):
            login(client, username, "wrong-password-1")
        clock[0] += 16 * 60  # 16 minutes later
        answers[username] = [
            login(client, username, "wrong-password-1").json["error"] for _ in range(2)
        ]
    assert answers[ALAN["email"]] == ["invalid_credentials", "locked"]
    assert answers["nobody@example.co.id"] == ["invalid_credentials", "locked"]
    clock[0] += 16 * 60  # the lock is over
    assert login(client, "nobody@example.co.id", "x").json["error"] == "invalid_credentials"


def test_the_audit_log_keeps_only_the_shape_of_unknown_ids(app, client):
    """R2-03: a password typed in the ID field never reaches the audit log."""
    login(client, "My-secret-password-1", "x")
    login(client, "ghost@example.co.id", "x")
    forgot(client, "Another-secret-2")
    names = [row.username for row in db.session.scalars(db.select(AuditEvent))]
    assert names == ["[not an account]", "g***@example.co.id", "[not an account]"]
    assert users.masked_id("a b@c.d") == "[not an account]"


def test_ldap_accounts_cost_the_same_password_check(app, client, monkeypatch):
    """R2-04."""
    alan = make_user(ALAN, password=PASSWORD)
    alan.auth_provider = "ldap"
    db.session.commit()
    calls = []
    real = passwords.verify
    monkeypatch.setattr(passwords, "verify", lambda h, p: calls.append(1) or real(h, p))
    assert login(client).status_code == 401
    assert len(calls) == 1


def test_a_rate_count_and_its_expiry_go_in_one_round_trip(app):
    """R2-05: INCR and EXPIRE NX in one pipeline, on every hit."""
    from app.services.auth import ratelimit

    calls = []

    class Pipe:
        def incr(self, key):
            calls.append(("incr", key))

        def expire(self, key, seconds, nx=False):
            calls.append(("expire", key, seconds, nx))

        def execute(self):
            return [len([c for c in calls if c[0] == "incr"]), True]

    class Client:
        def pipeline(self):
            return Pipe()

    app.config.update(SESSION_TYPE="redis", SESSION_REDIS=Client())
    assert ratelimit.hit("k", 2, 60) and ratelimit.hit("k", 2, 60)
    assert not ratelimit.hit("k", 2, 60)
    assert calls.count(("expire", "bcm:rate:k", 60, True)) == 3


def test_reset_links_carry_the_token_in_the_fragment(app, client, outbox):
    """R2-06: the fragment never reaches a server's request log."""
    make_user(ALAN, password=PASSWORD)
    forgot(client, ALAN["email"])
    html = outbox[0].get_body(("html",)).get_content()
    assert "/reset-password#token=" in html and "?token=" not in html


def test_api_docs_need_a_sign_in_on_a_deployed_server(monkeypatch):
    """I1."""
    from cachelib import SimpleCache

    from app.services.admin import rbac

    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", "x" * 32)
    deployed = create_app(
        {"TESTING": True, "SESSION_TYPE": "cachelib", "SESSION_CACHELIB": SimpleCache()}
    )
    with deployed.app_context():
        db.create_all()
        rbac.sync()
        client = deployed.test_client()
        assert client.get("/api/docs/").status_code == 401
        assert client.get("/api/docs/openapi.yaml").status_code == 401
        sign_in(client, ALAN)
        assert client.get("/api/docs/").status_code == 200
        db.session.remove()
        db.drop_all()


def test_csp_reports_are_logged_with_tokens_redacted(app, client, caplog):
    """I3: both report formats; oversized bodies are dropped."""
    legacy = {
        "csp-report": {
            "document-uri": "https://bcm.example/reset-password#token=SECRET1",
            "effective-directive": "script-src-elem",
            "blocked-uri": "https://evil.example/x.js",
        }
    }
    modern = [
        {
            "type": "csp-violation",
            "body": {"documentURL": "https://bcm.example/?token=SECRET2", "blockedURL": "inline"},
        }
    ]
    with caplog.at_level("WARNING", logger="bcm.csp"):
        first = client.post(
            "/api/csp-report", data=json.dumps(legacy), content_type="application/csp-report"
        )
        second = client.post(
            "/api/csp-report", data=json.dumps(modern), content_type="application/reports+json"
        )
        big = client.post(
            "/api/csp-report", data="x" * 20_000, content_type="application/csp-report"
        )
    assert first.status_code == second.status_code == big.status_code == 204
    text = caplog.text
    assert text.count("CSP violation") == 2
    assert "evil.example" in text and "SECRET" not in text


# --- review 30 Nov 2026: reset audit rows keep the client; login errors are not shared --------


def test_a_reset_request_is_audited_with_the_client_ip_and_user_agent(app, client, outbox):
    make_user(ALAN, password=PASSWORD)
    response = client.post(
        "/api/auth/forgot",
        json={"username": ALAN["email"]},
        headers={"User-Agent": "reset-test/1.0"},
        environ_base={"REMOTE_ADDR": "203.0.113.7"},
    )
    response.close()  # the lookup, audit and email run when the answer is closed
    with app.app_context():
        row = db.session.scalars(
            db.select(AuditEvent).filter_by(event="auth.reset_requested")
        ).one()
    assert row.ip == "203.0.113.7"
    assert row.user_agent == "reset-test/1.0"


def test_each_failed_sign_in_raises_a_new_error(app):
    make_user(ALAN, password=PASSWORD)
    errors = []
    with app.app_context():
        for username in (ALAN["email"], ALAN["email"], "nobody@example.co.id"):
            with pytest.raises(users.LoginError) as caught:
                users.authenticate(username, "Wrong-password-1")
            errors.append(caught.value)
    assert len({id(error) for error in errors}) == 3
    assert {error.code for error in errors} == {"invalid_credentials"}
