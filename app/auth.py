"""Session-based sign-in guard, CSRF check and permission checks.

The session (Redis) holds the user id, a CSRF token, the user's permission codes with the
`permissions_version` they were read at, an auth stamp and the sign-in time. Each request reloads
the user, so a deactivated user is signed out and a role change takes effect on the next request.

The auth stamp is an HMAC of the user's ID (email) and password hash. A new password (change,
reset link, admin) or a new ID changes it, which signs out every other session of that user. A
session also ends `SESSION_MAX_HOURS` after sign-in, however active it is.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from functools import wraps

from flask import current_app, g, jsonify, request, session

from .models import User
from .services.admin import rbac
from .services.auth import users

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "X-CSRF-Token"
# What a user who must change their password may still call.
PASSWORD_CHANGE_ENDPOINTS = {"api.me", "api.my_menu", "api.auth_change_password", "api.auth_logout"}


def session_stamp(user: User) -> str:
    """Changes when the user's ID or password changes (module docstring)."""
    message = f"{user.id}\x00{user.username}\x00{user.password_hash or ''}".encode()
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def start_session(user: User, regenerate=None) -> None:
    """A new session (new ID, new CSRF token) for `user`: at sign-in, and after the user changed
    their own password or ID, so the session that made the change stays signed in."""
    # Flask-Session's interface adds regenerate(); Flask's base SessionInterface type lacks it.
    (regenerate or current_app.session_interface.regenerate)(session)  # type: ignore[attr-defined]
    session.clear()
    session["user"] = {"id": user.id}
    session["csrf"] = secrets.token_urlsafe(32)
    session["auth"] = session_stamp(user)
    session["login_at"] = int(time.time())
    _refresh_permissions(user)


def keep_signed_in(user: User) -> None:
    """After an admin changed their own ID or password: this session stays valid (same ID and
    CSRF token, so the open page keeps working); their other sessions end."""
    current = g.get("user")
    if current is not None and current.id == user.id:
        session["auth"] = session_stamp(user)


def _expired() -> bool:
    login_at = session.get("login_at")
    max_age = current_app.config.get("SESSION_MAX_HOURS", 12) * 3600
    return not isinstance(login_at, int) or time.time() - login_at > max_age


def _refresh_permissions(user: User) -> None:
    session["permissions"] = rbac.permission_codes(user)
    session["pv"] = user.permissions_version


def current_user() -> User | None:
    return g.get("user")


def current_permissions() -> list[str]:
    return g.get("permissions", [])


def _unauthenticated():
    return jsonify(error="unauthenticated"), 401


def _load_user():
    """Put the signed-in user in `g`, or return the error response."""
    data = session.get("user")
    if not data:
        return _unauthenticated()
    user = users.get(data.get("id"))
    if (
        user is None
        or not user.is_active
        or not hmac.compare_digest(session.get("auth", ""), session_stamp(user))
        or _expired()
    ):
        session.clear()
        return _unauthenticated()
    if session.get("pv") != user.permissions_version:
        _refresh_permissions(user)
    g.user = user
    g.permissions = session.get("permissions", [])
    if request.method not in SAFE_METHODS:
        token = request.headers.get(CSRF_HEADER, "")
        # Compared as bytes: compare_digest raises TypeError on a non-ASCII str, which turned a
        # forged header into a 500 instead of a 403.
        expected = str(session.get("csrf", "")).encode()
        if not token or not secrets.compare_digest(token.encode("utf-8", "replace"), expected):
            return jsonify(error="csrf_failed", message="Refresh the page and try again."), 403
    if user.must_change_password and request.endpoint not in PASSWORD_CHANGE_ENDPOINTS:
        return jsonify(
            error="password_change_required", message="Set a new password to continue."
        ), 403
    return None


def check_signed_in():
    """None when a user is signed in (and `g.user` is set), else the 401/403 response. For
    blueprints that guard every route with before_request."""
    return _load_user()


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if (error := _load_user()) is not None:
            return error
        return view(*args, **kwargs)

    return wrapper


def require_permission(*codes: str):
    """Signed in and holding any of `codes`."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            if not rbac.has(current_permissions(), *codes):
                return jsonify(error="forbidden", message="You don't have access to this."), 403
            return view(*args, **kwargs)

        return wrapper

    return decorator
