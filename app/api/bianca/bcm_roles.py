"""Maintain appointments in Master Data; offer eligible assignees to BIA steps."""

from flask import jsonify, request
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, NotFound

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import User
from ...models.bianca.bcm_role import BCM_ROLES, BcmRole, BcmRoleAssignment
from ...schemas.common import Schema, text
from ...services.admin import audit, rbac
from ...services.auth import users
from .. import api_bp
from ..admin.common import _body

VIEW = "masterdata.bcm_roles.view"
MANAGE = "masterdata.bcm_roles.manage"


class AssignmentIn(Schema):
    role: BcmRole
    user_id: int = Field(gt=0)
    description: text(500) | None = None
    is_active: bool = True


def _person(user):
    return {
        "id": user.id,
        "display_name": user.display_name,
        "username": user.username,
        "employee_id": user.employee_id,
        "email": user.email,
        "department": user.department,
        "job_title": user.job_title,
        "is_active": user.is_active,
    }


def _row(row, user):
    return {
        "id": row.id,
        "role": row.role,
        "description": row.description,
        "is_active": row.is_active,
        "user": _person(user),
    }


@api_bp.get("/masterdata/bcm-roles")
@require_permission(VIEW, MANAGE)
def bcm_role_register():
    stmt = db.select(BcmRoleAssignment, User).join(User).order_by(User.display_name, User.id)
    role = request.args.get("role")
    if role is not None:
        if role not in BCM_ROLES:
            raise ValidationFailed({"role": "Unknown BCM role."})
        stmt = stmt.where(BcmRoleAssignment.role == role)
    return jsonify(items=[_row(row, user) for row, user in db.session.execute(stmt)])


@api_bp.get("/masterdata/bcm-roles/people")
@require_permission(MANAGE)
def bcm_assignment_people():
    return jsonify(items=[_person(u) for u in users.search(request.args.get("q", "").strip())])


@api_bp.get("/bianca/bcm-roles/<role>/candidates")
@require_permission("bianca.access", "bianca.config.manage", "bianca.config.view")
def bcm_approver_candidates(role):
    if role not in BCM_ROLES:
        raise NotFound()
    stmt = (
        db.select(User)
        .join(BcmRoleAssignment)
        .where(
            BcmRoleAssignment.role == role,
            BcmRoleAssignment.is_active.is_(True),
            User.is_active.is_(True),
            User.id.in_(rbac.users_with("bianca.access")),
        )
    )
    if term := request.args.get("q", "").strip():
        like = f"%{term}%"
        stmt = stmt.where(
            User.display_name.ilike(like)
            | User.email.ilike(like)
            | User.username.ilike(like)
            | User.employee_id.ilike(like)
        )
    return jsonify(
        items=[
            _person(u)
            for u in db.session.scalars(stmt.order_by(User.display_name, User.id).limit(20))
        ]
    )


@api_bp.post("/masterdata/bcm-roles")
@require_permission(MANAGE)
def add_bcm_assignment():
    return _save(BcmRoleAssignment(), create=True)


@api_bp.put("/masterdata/bcm-roles/<int:assignment_id>")
@require_permission(MANAGE)
def edit_bcm_assignment(assignment_id):
    row = db.session.get(BcmRoleAssignment, assignment_id)
    if row is None:
        raise NotFound()
    return _save(row, create=False)


def _save(row, create):
    data = _body(AssignmentIn)
    user = db.session.get(User, data.user_id)
    if user is None or (not user.is_active and (data.is_active or row.user_id != data.user_id)):
        raise ValidationFailed({"user_id": "Choose an active directory user."})
    before = None if create else {k: getattr(row, k) for k in AssignmentIn.model_fields}
    for key, value in data.model_dump().items():
        setattr(row, key, value)
    db.session.add(row)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise Conflict(
            "This user already has an assignment for this role. Edit it instead."
        ) from None
    audit.record(
        "bianca.bcm_role." + ("create" if create else "update"),
        current_user(),
        target=row,
        detail={"before": before, "after": data.model_dump()},
    )
    db.session.commit()
    return jsonify(_row(row, user)), 201 if create else 200
