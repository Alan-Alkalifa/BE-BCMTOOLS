"""The application master: Administration > Applications, and the lookup the SCCA forms use."""

from __future__ import annotations

from flask import abort, jsonify, request

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import Application
from ...schemas.admin.applications import ApplicationCreate, ApplicationUpdate
from ...services.admin import applications
from ...services.scca import config as scca_config
from ...services.scca.formula import active_version
from .. import api_bp
from .common import _body, _iso, _page

# Fields that can't be emptied: null in an update body means "leave as it is".
REQUIRED = {"application_code", "application_name", "is_active"}


def _cfg():
    version = active_version()
    return scca_config.for_version(version) if version is not None else None


def _person(user) -> str | None:
    return (user.display_name or user.email) if user else None


def _application(row: Application, with_characteristics: bool = False) -> dict:
    final = row.final_assessment
    body = {
        "id": row.id,
        "application_code": row.application_code,
        "application_name": row.application_name,
        "category": row.category,
        "rto_hours": row.rto_hours,
        "rpo": row.rpo,
        "description": row.description,
        "directorate": row.directorate,
        "is_active": row.is_active,
        "final_assessment": (
            {"id": final.id, "ref_no": final.ref_no, "finalised_at": _iso(final.finalised_at)}
            if final
            else None
        ),
        "in_use": applications.in_use(row),
        "created_by": _person(row.created_by),
        "updated_by": _person(row.updated_by),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }
    if with_characteristics:
        body["characteristics"] = applications.characteristics(row, _cfg())
    return body


def _flag(name: str) -> bool | None:
    value = request.args.get(name)
    if value in {"1", "true"}:
        return True
    if value in {"0", "false"}:
        return False
    return None


def _get(application_id: int) -> Application:
    row = db.session.get(Application, application_id)
    if row is None:
        abort(404)
    return row


@api_bp.get("/applications")
@require_permission("scca.access", "scca.application.view", "scca.application.manage")
def list_applications():
    """The master, paged. SCCA forms call it with `active=1` to pick an application."""
    query = applications.search(
        request.args.get("q", "").strip() or None,
        active=_flag("active"),
        category=request.args.get("category") or None,
        exclude_id=request.args.get("exclude", type=int),
    )
    if directorate := request.args.get("directorate"):
        query = query.where(Application.directorate == directorate)
    if request.args.get("no_directorate") in {"1", "true"}:
        query = query.where(Application.directorate.is_(None))
    page, meta = _page(query, default=20)
    full = request.args.get("characteristics") in {"1", "true"}
    return jsonify(items=[_application(row, full) for row in page.items], **meta)


@api_bp.get("/applications/<int:application_id>")
@require_permission("scca.access", "scca.application.view", "scca.application.manage")
def get_application(application_id: int):
    return jsonify(_application(_get(application_id), with_characteristics=True))


@api_bp.post("/applications")
@require_permission("scca.application.manage")
def create_application():
    data = _body(ApplicationCreate)
    row = applications.create(data.model_dump(), current_user(), _cfg())
    return jsonify(_application(row)), 201


@api_bp.patch("/applications/<int:application_id>")
@require_permission("scca.application.manage")
def update_application(application_id: int):
    row = _get(application_id)
    data = _body(ApplicationUpdate)
    values = {
        field: getattr(data, field)
        for field in data.model_fields_set
        if not (field in REQUIRED and getattr(data, field) is None)
    }
    row = applications.update(row, values, current_user(), _cfg())
    return jsonify(_application(row))


@api_bp.delete("/applications/<int:application_id>")
@require_permission("scca.application.manage")
def delete_application(application_id: int):
    applications.delete(_get(application_id), current_user())
    return "", 204
