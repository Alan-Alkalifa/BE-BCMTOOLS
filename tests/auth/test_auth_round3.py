"""Auth module security review, round 3 (1 Dec 2026): R3-01 to R3-07.

docs/security/auth-review-r3-2026-12-01/result.md describes each finding and its fix.
"""

import threading
import unicodedata

import pytest
import sentry_sdk

import app as app_module
from app.extensions import db
from app.models import PasswordResetToken, User
from app.services.auth import passwords, users
from tests.auth.test_auth_hardening import ADMIN, forgot, helpdesk, login  # noqa: F401
from tests.conftest import ALAN, CSRF, PASSWORD, make_user, sign_in

# --- R3-01: Sentry never receives a password ---------------------------------------------------


def test_a_failed_sign_in_reaches_sentry_without_the_password(app, client, monkeypatch):
    """With SENTRY_DSN set, an error during sign-in is reported without frame variables or the
    request body: sentry-sdk 3 sends both by default, and both held the plaintext password."""
    events = []
    # Built at run time: the event's source context shows this file's lines, not the value.
    guess = "-".join(["Guess", "password", str(41 * 3)])
    real_init = sentry_sdk.init

    def init_with_capture(*args, **kwargs):
        def keep(event, hint):
            events.append(event)
            return None  # never sent anywhere

        return real_init(*args, **{**kwargs, "before_send": keep})

    monkeypatch.setattr(app_module.sentry_sdk, "init", init_with_capture)
    app_module._init_sentry({"SENTRY_DSN": "https://key@o0.ingest.sentry.io/0"})
    try:
        make_user(ALAN, password=PASSWORD)

        def database_down(*args, **kwargs):
            raise RuntimeError("database down")

        monkeypatch.setattr(users.audit, "record", database_down)
        response = login(client, password=guess)
        assert response.status_code == 500
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
    assert events, "the error should still be reported"
    assert guess not in repr(events)


# --- R3-02: parallel wrong passwords all count towards the lock -------------------------------


def test_wrong_passwords_sent_at_the_same_time_all_count(app, monkeypatch):
    """Request B fails and commits while request A is still checking its password: A's failure
    must add to B's, not overwrite it with the count A read before."""
    make_user(ALAN, password=PASSWORD)
    real_verify = passwords.verify
    started = {"b": False}

    def request_b():
        with app.app_context():
            with pytest.raises(users.LoginError):
                users.authenticate(ALAN["email"], "Wrong-password-b1")

    def verify_while_b_runs(password_hash, password):
        if not started["b"]:
            started["b"] = True
            thread = threading.Thread(target=request_b)
            thread.start()
            thread.join()
        return real_verify(password_hash, password)

    monkeypatch.setattr(passwords, "verify", verify_while_b_runs)
    with pytest.raises(users.LoginError):
        users.authenticate(ALAN["email"], "Wrong-password-a1")
    db.session.expire_all()
    alan = users.get_by_username(ALAN["email"])
    assert alan.failed_login_count == 2


def test_a_lock_set_during_the_password_check_still_applies(app, monkeypatch):
    """The right password, but another request locked the account meanwhile: locked."""
    make_user(ALAN, password=PASSWORD)
    real_verify = passwords.verify

    def lock_meanwhile(password_hash, password):
        ok = real_verify(password_hash, password)
        db.session.execute(
            db.update(User)
            .where(User.username == ALAN["email"])
            .values(locked_until=users._now() + users.timedelta(minutes=15))
        )
        return ok

    monkeypatch.setattr(passwords, "verify", lock_meanwhile)
    with pytest.raises(users.LoginError) as error:
        users.authenticate(ALAN["email"], PASSWORD)
    assert error.value.code == "locked"


# --- R3-03: only the exact ID is the account ---------------------------------------------------


@pytest.fixture
def accent_insensitive(monkeypatch):
    """Look IDs up the way MySQL's utf8mb4_0900_ai_ci compares them (accents ignored)."""

    def fold(text: str) -> str:
        return "".join(
            c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
        )

    def lookup(username):
        wanted = fold(users.normalize(username))
        for user in db.session.scalars(db.select(User)):
            if fold(user.username) == wanted:
                return user
        return None

    monkeypatch.setattr(users, "get_by_username", lookup)


def test_an_accented_spelling_is_not_the_account(app, client, accent_insensitive):
    make_user(ALAN, password=PASSWORD)
    variant = "álan@example.co.id"
    assert login(client, variant).json["error"] == "invalid_credentials"
    # Locking the real account doesn't show through the other spelling.
    for _ in range(5):
        login(client, ALAN["email"], "Wrong-password-1")
    assert login(client, ALAN["email"]).json["error"] == "locked"
    assert login(client, variant, "Wrong-password-1").json["error"] == "invalid_credentials"


def test_a_reset_for_an_accented_spelling_sends_nothing(app, client, outbox, accent_insensitive):
    make_user(ALAN, password=PASSWORD)
    assert forgot(client, "álan@example.co.id").status_code == 202
    assert outbox == []
    forgot(client, ALAN["email"])
    assert len(outbox) == 1


# --- R3-04: a forged CSRF header is a 403, never a 500 -----------------------------------------


def test_a_non_ascii_csrf_header_is_refused(app, client):
    sign_in(client, ALAN)
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "é" + CSRF
    response = client.post("/api/auth/logout")
    assert response.status_code == 403
    assert response.json["error"] == "csrf_failed"


# --- R3-05: the ID in a set-password email is escaped ------------------------------------------


def test_the_id_in_a_password_email_is_escaped(app, outbox):
    user = make_user({"email": "<b>x</b>@example.co.id", "name": "X"})
    users.send_password_link(user)
    html = outbox[0].get_body(("html",)).get_content()
    assert "&lt;b&gt;x&lt;/b&gt;@example.co.id" in html
    assert "<b>x</b>@" not in html


# --- R3-06: a set-password link is claimed once ------------------------------------------------


def test_a_link_claimed_by_another_request_is_refused(app, monkeypatch):
    """Another request spends the link after this one read it as unused: the claim fails."""
    alan = make_user(ALAN, password=PASSWORD)
    token = users._issue_token(alan, 30)
    db.session.commit()
    real_execute = db.session.execute
    other = {"done": False}

    def other_request_first(statement, *args, **kwargs):
        table = getattr(statement, "table", None)
        if not other["done"] and getattr(table, "name", None) == "password_reset_tokens":
            other["done"] = True
            real_execute(
                db.update(PasswordResetToken)
                .where(PasswordResetToken.token_hash == users._hash_token(token))
                .values(used_at=users._now())
                .execution_options(synchronize_session=False)
            )
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db.session, "execute", other_request_first)
    with pytest.raises(users.ValidationFailed):
        users.reset_with_token(token, "Another-password-26")


# --- R3-07: unlocking an Administrator is for an Administrator ---------------------------------


def test_a_user_manager_cannot_unlock_an_administrator(app, helpdesk):  # noqa: F811
    root = users.get_by_username(ADMIN["email"])
    response = helpdesk.post(f"/api/admin/users/{root.id}/unlock")
    assert response.status_code == 422
    plain = make_user({"email": "p@example.co.id", "name": "P"}, roles=["helpdesk"])
    assert helpdesk.post(f"/api/admin/users/{plain.id}/unlock").status_code == 200
