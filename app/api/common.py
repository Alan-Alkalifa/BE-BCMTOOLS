"""Request and response helpers shared by the module route files."""

from datetime import date, datetime
from decimal import Decimal

from flask import request, session

from ..models import User
from ..services import users


def json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    if isinstance(value, date):
        return value.isoformat()
    return value


def pick(obj, fields) -> dict:
    return {field: json_value(getattr(obj, field)) for field in fields}


def body(schema):
    """The JSON body validated against a Pydantic schema (invalid input becomes a 422)."""
    return schema.model_validate(request.get_json(silent=True) or {})


def current_user() -> User | None:
    return users.get_by_oid(session["user"]["id"])


def display_name(user: User | None) -> str | None:
    return user.display_name if user else None
