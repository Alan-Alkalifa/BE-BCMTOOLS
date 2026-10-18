from flask import jsonify, make_response, request, session

from ..auth import login_required
from ..extensions import db
from ..models import User
from ..services import users
from . import api_bp


def _current_user() -> User | None:
    return users.get_by_oid(session["user"]["id"])


@api_bp.get("/users")
@login_required
def list_users():
    term = request.args.get("q", "").strip()
    query = db.select(User).order_by(User.display_name)
    if term:
        like = f"%{term}%"
        query = query.where(
            User.display_name.ilike(like) | User.email.ilike(like) | User.department.ilike(like)
        )
    rows = db.session.scalars(query.limit(20)).all()
    return jsonify(
        items=[
            {
                "id": user.id,
                "display_name": user.display_name,
                "email": user.email,
                "job_title": user.job_title,
                "department": user.department,
            }
            for user in rows
        ]
    )


@api_bp.get("/me")
@login_required
def me():
    return jsonify(session["user"])


@api_bp.get("/me/profile")
@login_required
def my_profile():
    user = _current_user()
    if user is None:
        return jsonify(error="not_found"), 404
    return jsonify(
        id=user.entra_oid,
        display_name=user.display_name,
        given_name=user.given_name,
        surname=user.surname,
        email=user.email,
        user_principal_name=user.user_principal_name,
        job_title=user.job_title,
        department=user.department,
        company_name=user.company_name,
        office_location=user.office_location,
        employee_id=user.employee_id,
        mobile_phone=user.mobile_phone,
        business_phones=user.business_phones or [],
        preferred_language=user.preferred_language,
        roles=user.roles,
        graph_profile=user.graph_profile or {},
        has_photo=user.photo_content_type is not None,
        last_login_at=user.last_login_at.isoformat() + "Z" if user.last_login_at else None,
    )


@api_bp.get("/me/photo")
@login_required
def my_photo():
    user = _current_user()
    if user is None or user.photo_content_type is None:
        return jsonify(error="not_found"), 404
    response = make_response(user.photo)
    response.content_type = user.photo_content_type
    response.cache_control.private = True
    response.cache_control.no_cache = True
    response.add_etag()
    return response.make_conditional(request)
