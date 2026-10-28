"""Administration > Users."""

from __future__ import annotations

from flask import jsonify, request
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import (
    User,
    UserRole,
)
from ...schemas.admin.users import PasswordResetIn, UserCreate, UserUpdate
from ...services.auth import users
from .. import api_bp
from .common import _body, _iso, _page

# --- users -------------------------------------------------------------------------------


def _user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "given_name": user.given_name,
        "surname": user.surname,
        "job_title": user.job_title,
        "department": user.department,
        "company_name": user.company_name,
        "office_location": user.office_location,
        "employee_id": user.employee_id,
        "mobile_phone": user.mobile_phone,
        "preferred_language": user.preferred_language,
        "auth_provider": user.auth_provider,
        "is_active": user.is_active,
        "is_locked": users.is_locked(user),
        "has_password": user.password_hash is not None,
        "must_change_password": user.must_change_password,
        "roles": [{"id": role.id, "code": role.code, "name": role.name} for role in user.roles],
        "last_login_at": _iso(user.last_login_at),
        "created_at": _iso(user.created_at),
    }


@api_bp.get("/admin/users")
@require_permission("admin.users.manage")
def admin_list_users():
    query = db.select(User).order_by(User.display_name, User.id)
    if term := request.args.get("q", "").strip():
        like = f"%{term}%"
        query = query.where(
            User.display_name.ilike(like) | User.username.ilike(like) | User.department.ilike(like)
        )
    if role_id := request.args.get("role_id", type=int):
        query = query.where(
            User.id.in_(db.select(UserRole.user_id).where(UserRole.role_id == role_id))
        )
    status = request.args.get("status")
    if status == "active":
        query = query.where(User.is_active.is_(True))
    elif status == "inactive":
        query = query.where(User.is_active.is_(False))
    elif status == "no_role":
        query = query.where(User.id.not_in(db.select(UserRole.user_id)))
    page, meta = _page(query)
    return jsonify(items=[_user(user) for user in page.items], **meta)


@api_bp.post("/admin/users")
@require_permission("admin.users.manage")
def admin_create_user():
    data = _body(UserCreate, sealed="user_password")
    fields = data.model_dump(exclude={"role_ids", "password"})
    user, invited = users.create(fields, data.role_ids, current_user(), data.password)
    return jsonify(user=_user(user), invitation_sent=invited), 201


@api_bp.get("/admin/users/<int:user_id>")
@require_permission("admin.users.manage")
def admin_get_user(user_id: int):
    return jsonify(_user(db.get_or_404(User, user_id)))


@api_bp.put("/admin/users/<int:user_id>")
@require_permission("admin.users.manage")
def admin_update_user(user_id: int):
    user = db.get_or_404(User, user_id)
    data = _body(UserUpdate)
    fields = data.model_dump(exclude_unset=True, exclude={"role_ids"})
    if fields.get("is_active") is None:
        fields.pop("is_active", None)
    return jsonify(_user(users.update(user, fields, data.role_ids, current_user())))


@api_bp.post("/admin/users/<int:user_id>/unlock")
@require_permission("admin.users.manage")
def admin_unlock_user(user_id: int):
    user = db.get_or_404(User, user_id)
    users.unlock(user, current_user())
    return jsonify(_user(user))


@api_bp.post("/admin/users/<int:user_id>/reset-password")
@require_permission("admin.users.manage")
def admin_reset_password(user_id: int):
    user = db.get_or_404(User, user_id)
    if user.auth_provider != "local":
        raise Conflict("This user signs in through LDAP; their password is managed there.")
    data = _body(PasswordResetIn, sealed="user_password")
    sent = users.admin_reset(user, current_user(), data.password)
    return jsonify(user=_user(user), email_sent=sent)
