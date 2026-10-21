"""Session-based sign-in guard, CSRF check and permission checks.

The session (Redis) holds the user id, a CSRF token and the user's permission codes with the
`permissions_version` they were read at. Each request reloads the user, so a deactivated user
is signed out and a role change takes effect on the next request.
"""

from __future__ import annotations

import secrets
from functools import wraps

from flask import g, jsonify, request, session

from .models import User
from .services.admin import rbac
from .services.auth import users

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "X-CSRF-Token"
# What a user who must change their password may still call.
PASSWORD_CHANGE_ENDPOINTS = {"api.me", "api.my_menu", "api.auth_change_password", "api.auth_logout"}


def start_session(user: User, regenerate) -> None:
    regenerate(session)
    session["user"] = {"id": user.id}
    session["csrf"] = secrets.token_urlsafe(32)
    _refresh_permissions(user)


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
    if user is None or not user.is_active:
        session.clear()
        return _unauthenticated()
    if session.get("pv") != user.permissions_version:
        _refresh_permissions(user)
    g.user = user
    g.permissions = session.get("permissions", [])
    if request.method not in SAFE_METHODS:
        token = request.headers.get(CSRF_HEADER, "")
        if not token or not secrets.compare_digest(token, session.get("csrf", "")):
            return jsonify(error="csrf_failed", message="Refresh the page and try again."), 403
    if user.must_change_password and request.endpoint not in PASSWORD_CHANGE_ENDPOINTS:
        return jsonify(
            error="password_change_required", message="Set a new password to continue."
        ), 403
    return None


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
