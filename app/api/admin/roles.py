"""Administration > Roles and permissions."""

from __future__ import annotations

from flask import jsonify
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Permission,
    Role,
    UserRole,
)
from ...schemas.admin.roles import RoleIn
from ...services.admin import audit, rbac
from .. import api_bp
from .common import _body, _slug

# --- roles and permissions ---------------------------------------------------------------


def _role(role: Role, counts: dict[int, int]) -> dict:
    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "is_system": role.is_system,
        "permissions": [perm.code for perm in role.permissions],
        "user_count": counts.get(role.id, 0),
    }


def _role_counts() -> dict[int, int]:
    rows = db.session.execute(
        db.select(UserRole.role_id, db.func.count()).group_by(UserRole.role_id)
    ).all()
    return dict(rows)


def _permissions(codes: list[str]) -> list[Permission]:
    found = db.session.scalars(db.select(Permission).where(Permission.code.in_(codes))).all()
    unknown = set(codes) - {perm.code for perm in found}
    if unknown:
        raise ValidationFailed(
            {"permissions": f"Unknown permission: {', '.join(sorted(unknown))}."}
        )
    return list(found)


def _role_user_ids(role: Role) -> list[int]:
    return list(db.session.scalars(db.select(UserRole.user_id).where(UserRole.role_id == role.id)))


@api_bp.get("/admin/permissions")
@require_permission("admin.roles.manage", "admin.menus.manage")
def admin_list_permissions():
    rows = db.session.scalars(db.select(Permission).order_by(Permission.module, Permission.code))
    return jsonify(
        items=[{"code": p.code, "module": p.module, "description": p.description} for p in rows]
    )


@api_bp.get("/admin/roles")
@require_permission("admin.roles.manage", "admin.users.manage")
def admin_list_roles():
    counts = _role_counts()
    rows = db.session.scalars(db.select(Role).order_by(Role.is_system.desc(), Role.name))
    return jsonify(items=[_role(role, counts) for role in rows])


@api_bp.post("/admin/roles")
@require_permission("admin.roles.manage")
def admin_create_role():
    data = _body(RoleIn)
    code = data.code or _slug(data.name)
    if db.session.scalars(db.select(Role).filter_by(code=code)).first():
        raise ValidationFailed({"code": "A role with this code already exists."})
    role = Role(code=code, name=data.name, description=data.description)
    role.permissions = _permissions(data.permissions)
    db.session.add(role)
    db.session.flush()
    audit.record(
        "admin.role_created",
        current_user(),
        target=role,
        detail={"name": role.name, "permissions": sorted(data.permissions)},
    )
    db.session.commit()
    return jsonify(_role(role, {})), 201


@api_bp.put("/admin/roles/<int:role_id>")
@require_permission("admin.roles.manage")
def admin_update_role(role_id: int):
    role = db.get_or_404(Role, role_id)
    data = _body(RoleIn)
    codes = sorted(set(data.permissions))
    if role.code == rbac.ADMINISTRATOR and set(codes) != set(rbac.PERMISSIONS):
        raise ValidationFailed(
            {"permissions": "The Administrator role always holds every permission."}
        )
    before = [perm.code for perm in role.permissions]
    role.name, role.description = data.name, data.description
    role.permissions = _permissions(codes)
    if before != codes:
        rbac.bump(_role_user_ids(role))
    detail = {"name": role.name}
    if added := sorted(set(codes) - set(before)):
        detail["added"] = added
    if removed := sorted(set(before) - set(codes)):
        detail["removed"] = removed
    audit.record("admin.role_updated", current_user(), target=role, detail=detail)
    db.session.commit()
    return jsonify(_role(role, _role_counts()))


@api_bp.delete("/admin/roles/<int:role_id>")
@require_permission("admin.roles.manage")
def admin_delete_role(role_id: int):
    role = db.get_or_404(Role, role_id)
    if role.is_system:
        raise Conflict("A system role can't be deleted.")
    holders = _role_user_ids(role)
    db.session.execute(db.delete(UserRole).where(UserRole.role_id == role.id))
    rbac.bump(holders)
    audit.record(
        "admin.role_deleted",
        current_user(),
        target=role,
        detail={"code": role.code, "users": holders},
    )
    db.session.delete(role)
    db.session.commit()
    return "", 204
