"""Sign-in, the signed-in user (/me, menu, profile, photo) and the user search for pickers."""

from flask import current_app, jsonify, make_response, request, session

from ...auth import (
    current_permissions,
    current_user,
    login_required,
    require_permission,
    start_session,
)
from ...errors import ValidationFailed
from ...extensions import db
from ...models import User
from ...schemas.auth.account import ChangePasswordIn, ForgotIn, LoginIn, ResetIn
from ...services.admin import audit, rbac
from ...services.auth import ratelimit, sealing, users
from .. import api_bp

PHOTO_TYPES = {"image/png", "image/jpeg", "image/webp"}
PHOTO_MAX_BYTES = 2 * 1024 * 1024
LOGIN_LIMIT_PER_MINUTE = 10
SEAL_LIMIT_PER_MINUTE = 60
FORGOT_PER_ID_PER_HOUR = 3
CHANGE_PASSWORD_PER_15_MIN = 5


def _body(schema, sealed: str | None = None):
    body = request.get_json(silent=True) or {}
    if sealed is not None:
        body = sealing.unseal(body, sealed)
    return schema.model_validate(body)


def _too_many():
    return jsonify(
        error="too_many_requests", message="Too many attempts. Wait a minute and try again."
    ), 429


def me_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "email": user.email,
        "job_title": user.job_title,
        "department": user.department,
        "has_photo": user.photo_content_type is not None,
        "roles": [{"code": role.code, "name": role.name} for role in user.roles],
        "permissions": current_permissions() or rbac.permission_codes(user),
        "must_change_password": user.must_change_password,
        "csrf_token": session.get("csrf"),
    }


# --- sign-in -----------------------------------------------------------------------------


@api_bp.get("/auth/seal-key")
def auth_seal_key():
    """The public key and a one-time nonce for sealing a password (services/auth/sealing)."""
    if not ratelimit.hit(ratelimit.client_key("seal-ip"), SEAL_LIMIT_PER_MINUTE):
        return _too_many()
    response = jsonify(sealing.issue())
    response.cache_control.no_store = True
    return response


@api_bp.post("/auth/login")
def auth_login():
    if not ratelimit.hit(ratelimit.client_key("login-ip"), LOGIN_LIMIT_PER_MINUTE * 2):
        return _too_many()
    data = _body(LoginIn, sealed="login")
    if not ratelimit.hit(f"login-id:{users.normalize(data.username)}", LOGIN_LIMIT_PER_MINUTE):
        return _too_many()
    try:
        user = users.authenticate(data.username, data.password)
    except users.LoginError as error:
        return jsonify(error=error.code, message=error.message), 401
    start_session(user)
    return jsonify(me_payload(user))


@api_bp.post("/auth/logout")
@login_required
def auth_logout():
    audit.record("auth.logout", current_user())
    db.session.commit()
    session.clear()
    return "", 204


@api_bp.post("/auth/password")
@login_required
def auth_change_password():
    data = _body(ChangePasswordIn, sealed="change_password")
    user = current_user()
    # The current password is checked here too: without a limit, a stolen session could guess
    # it at full speed.
    if not ratelimit.hit(f"change-password:{user.id}", CHANGE_PASSWORD_PER_15_MIN, 900):
        return _too_many()
    users.change_password(user, data.current_password, data.password)
    # The new password signs out the user's other sessions (auth.session_stamp); this one gets a
    # new ID and CSRF token and stays signed in.
    start_session(user)
    return jsonify(me_payload(user))


@api_bp.post("/auth/forgot")
def auth_forgot():
    data = _body(ForgotIn)
    response = jsonify(message="If the ID belongs to an account, a reset link is on its way.")
    if ratelimit.hit(ratelimit.client_key("forgot-ip"), 5) and ratelimit.hit(
        f"forgot-id:{users.normalize(data.username)}", FORGOT_PER_ID_PER_HOUR, 3600
    ):
        # Looked up and emailed after the answer is sent: the response time is the same whether
        # or not the ID has an account (sending over SMTP takes long).
        app = current_app._get_current_object()
        username = data.username
        # The request is closed when the callback runs, so the audit row's IP and user agent
        # are captured now.
        client = (request.remote_addr, (request.user_agent.string or "")[:255] or None)
        response.call_on_close(lambda: _send_reset(app, username, client))
    return response, 202


def _send_reset(app, username: str, client: tuple[str | None, str | None]) -> None:
    with app.app_context():
        try:
            users.request_reset(username, client=client)
        except Exception:  # noqa: BLE001 - the answer is already sent; log, don't raise
            app.logger.exception("Couldn't send the password reset email")
            db.session.rollback()


@api_bp.post("/auth/reset")
def auth_reset():
    if not ratelimit.hit(ratelimit.client_key("reset-ip"), 10):
        return _too_many()
    data = _body(ResetIn, sealed="reset_password")
    users.reset_with_token(data.token, data.password)
    return "", 204


# --- me ----------------------------------------------------------------------------------


@api_bp.get("/me")
@login_required
def me():
    return jsonify(me_payload(current_user()))


@api_bp.get("/me/menu")
@login_required
def my_menu():
    tree = rbac.menu_tree(current_permissions())
    return jsonify(items=[node.as_dict() for node in tree])


@api_bp.get("/me/profile")
@login_required
def my_profile():
    user = current_user()
    return jsonify(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        given_name=user.given_name,
        surname=user.surname,
        email=user.email,
        job_title=user.job_title,
        department=user.department,
        company_name=user.company_name,
        office_location=user.office_location,
        employee_id=user.employee_id,
        mobile_phone=user.mobile_phone,
        business_phones=user.business_phones or [],
        preferred_language=user.preferred_language,
        directorate=user.directorate,
        sub_directorate=user.sub_directorate,
        org_group=user.org_group,
        division=user.division,
        org_level=user.org_level,
        city=user.city,
        province=user.province,
        district=user.district,
        supervisor_nip=user.supervisor_nip,
        supervisor_name=user.supervisor_name,
        supervisor_email=user.supervisor_email,
        # The direct supervisor's BCM Tools account, linked when a user has the DS NIP.
        supervisor=(
            {"id": user.supervisor.id, "name": user.supervisor.name, "email": user.supervisor.email}
            if user.supervisor
            else None
        ),
        auth_provider=user.auth_provider,
        roles=[{"code": role.code, "name": role.name} for role in user.roles],
        permissions=current_permissions(),
        has_photo=user.photo_content_type is not None,
        password_changed_at=_iso(user.password_changed_at),
        last_login_at=_iso(user.last_login_at),
    )


def _iso(value):
    return value.isoformat() + "Z" if value else None


@api_bp.get("/me/photo")
@login_required
def my_photo():
    user = current_user()
    if user.photo_content_type is None:
        return jsonify(error="not_found"), 404
    response = make_response(user.photo)
    response.content_type = user.photo_content_type
    response.cache_control.private = True
    response.cache_control.no_cache = True
    response.add_etag()
    return response.make_conditional(request)


@api_bp.put("/me/photo")
@login_required
def upload_my_photo():
    file = request.files.get("photo")
    if file is None:
        raise ValidationFailed({"photo": "Choose an image."})
    if file.mimetype not in PHOTO_TYPES:
        raise ValidationFailed({"photo": "Use a PNG, JPEG or WebP image."})
    data = file.read(PHOTO_MAX_BYTES + 1)
    if len(data) > PHOTO_MAX_BYTES:
        raise ValidationFailed({"photo": "Use an image of 2 MB or less."})
    user = current_user()
    user.photo, user.photo_content_type = data, file.mimetype
    db.session.commit()
    return jsonify(has_photo=True)


@api_bp.delete("/me/photo")
@login_required
def delete_my_photo():
    user = current_user()
    user.photo, user.photo_content_type = None, None
    db.session.commit()
    return "", 204


# --- user search (pickers) ---------------------------------------------------------------

# Who may search users: every module whose screens pick a person.
SEARCH_PERMISSIONS = (
    "scca.access",
    "ra.access",
    "ra_branch.access",
    "bianca.access",
    "bianca.config.manage",
    "admin.users.manage",
)


def _search_scope() -> tuple[str | None, list[str] | None, dict[str, str]]:
    """The query parameters both user search routes take: `permission` (an unknown code is
    ignored), `levels` (comma-separated or repeated) and the filters (empty ones are ignored)."""
    permission = request.args.get("permission") or None
    if permission is not None and permission not in rbac.PERMISSIONS:
        permission = None
    levels = [level for value in request.args.getlist("levels") for level in value.split(",")]
    filters = {name: value for name in users.SEARCH_FILTERS if (value := request.args.get(name))}
    return permission, levels or None, filters


@api_bp.get("/users")
@require_permission(*SEARCH_PERMISSIONS)
def list_users():
    """User search for the pickers: SCCA approvers, RA and RA Branch signers, LIC and LICOM.
    `permission` narrows it to the users holding that permission."""
    term = request.args.get("q", "").strip()
    permission, levels, filters = _search_scope()
    rows = users.search(term, permission, levels=levels, filters=filters)
    return jsonify(
        items=[
            {
                "id": user.id,
                "display_name": user.display_name,
                "email": user.email,
                "job_title": user.job_title,
                "department": user.department,
                "mobile_phone": user.mobile_phone,
                # The directory's office numbers: BCP › Manage fills a picked person's office
                # phone from the first one (D28).
                "business_phones": user.business_phones or [],
                "division": user.division,
                "directorate": user.directorate,
                "org_level": user.org_level,
                "sub_directorate": user.sub_directorate,
                "org_group": user.org_group,
                "province": user.province,
                "city": user.city,
                "district": user.district,
            }
            for user in rows
        ],
        total=users.search_total(term, permission, levels, filters),
    )


@api_bp.get("/users/filter-options")
@require_permission(*SEARCH_PERMISSIONS)
def user_filter_options():
    """The values of the user search's filters, each list narrowed by the other picks."""
    return jsonify(users.filter_options(*_search_scope()))
