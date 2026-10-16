from functools import wraps
from urllib.parse import urlencode

import msal
from flask import Blueprint, abort, current_app, jsonify, redirect, request, session

auth_bp = Blueprint("auth", __name__)


def _authority() -> str:
    return f"https://login.microsoftonline.com/{current_app.config['ENTRA_TENANT_ID']}"


def _redirect_uri() -> str:
    return f"{current_app.config['PUBLIC_BASE_URL']}/auth/callback"


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def _load_cache() -> msal.SerializableTokenCache:
    cache = msal.SerializableTokenCache()
    if serialized := session.get("token_cache"):
        cache.deserialize(serialized)
    return cache


def _save_cache(cache: msal.SerializableTokenCache) -> None:
    if cache.has_state_changed:
        session["token_cache"] = cache.serialize()


def _msal_app(cache: msal.SerializableTokenCache | None = None):
    config = current_app.config
    return msal.ConfidentialClientApplication(
        config["ENTRA_CLIENT_ID"],
        authority=_authority(),
        client_credential=config["ENTRA_CLIENT_SECRET"],
        token_cache=cache,
    )


@auth_bp.get("/login")
def login():
    flow = _msal_app().initiate_auth_code_flow(
        current_app.config["GRAPH_SCOPES"], redirect_uri=_redirect_uri()
    )
    session["auth_flow"] = flow
    session["auth_next"] = _safe_next(request.args.get("next"))
    return redirect(flow["auth_uri"])


@auth_bp.get("/callback")
def callback():
    flow = session.pop("auth_flow", None)
    next_url = session.pop("auth_next", "/")
    if not flow:
        return redirect("/login")

    cache = _load_cache()
    try:
        result = _msal_app(cache).acquire_token_by_auth_code_flow(flow, request.args)
    except ValueError:
        current_app.logger.warning("Sign-in callback did not match the pending auth flow")
        return redirect("/login?error=signin_failed")
    if "error" in result:
        current_app.logger.warning("Sign-in failed: %s", result.get("error_description"))
        return redirect("/login?error=signin_failed")

    claims = result["id_token_claims"]
    current_app.session_interface.regenerate(session)
    session["user"] = {
        "id": claims["oid"],
        "name": claims.get("name"),
        "email": claims.get("preferred_username"),
        "roles": claims.get("roles", []),
    }
    _save_cache(cache)
    return redirect(next_url)


@auth_bp.get("/logout")
def logout():
    session.clear()
    query = urlencode(
        {"post_logout_redirect_uri": f"{current_app.config['PUBLIC_BASE_URL']}/login"}
    )
    return redirect(f"{_authority()}/oauth2/v2.0/logout?{query}")


def get_graph_token() -> str:
    cache = _load_cache()
    app = _msal_app(cache)
    accounts = app.get_accounts()
    result = None
    if accounts:
        result = app.acquire_token_silent(current_app.config["GRAPH_SCOPES"], account=accounts[0])
    _save_cache(cache)
    if not result or "access_token" not in result:
        abort(401)
    return result["access_token"]


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if "user" not in session:
            return jsonify(error="unauthenticated"), 401
        return view(*args, **kwargs)

    return wrapper


def require_role(*roles: str):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            if not set(roles) & set(session["user"]["roles"]):
                return jsonify(error="forbidden"), 403
            return view(*args, **kwargs)

        return wrapper

    return decorator
