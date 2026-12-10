"""Master business function: the lookup of the BIA form and Master data > Business functions
(services/bianca/function_master.py)."""

from flask import abort, jsonify, request
from pydantic import Field

from ...auth import current_user, require_permission
from ...extensions import db
from ...schemas.common import Schema
from ...services.bianca import function_master
from .. import api_bp
from ..admin.common import _body, _page

VIEW = "masterdata.business_function.view"
MANAGE = "masterdata.business_function.manage"


def _master(master_id: int):
    master = function_master.get(master_id)
    if master is None:
        abort(404)
    return master


@api_bp.get("/bianca/function-masters")
@require_permission("bianca.access")
def bianca_function_masters():
    """The business functions to look up: `q` in the name or the Group; `assessment_id`, the BIA
    asking (its own functions are left out)."""
    function_master.fill_once()
    items = function_master.search(
        request.args.get("q"), request.args.get("assessment_id", type=int)
    )
    return jsonify(items=items)


@api_bp.get("/bianca/function-masters/<int:master_id>/content")
@require_permission("bianca.access")
def bianca_function_master_content(master_id: int):
    """What a function looked up from the row starts with (its latest version)."""
    master = _master(master_id)
    if not master.is_active:
        abort(404)
    data = function_master.content(master, request.args.get("assessment_id", type=int))
    if data is None:
        abort(404)
    return jsonify(function=data, master=function_master.lookup_row(master))


@api_bp.get("/masterdata/business-functions")
@require_permission(VIEW, MANAGE)
def masterdata_business_functions():
    function_master.fill_once()
    query = function_master.admin_query(
        request.args.get("q"), request.args.get("active"), request.args.get("directorate")
    )
    page, meta = _page(query)
    used = function_master.used_by([row.id for row in page.items])
    directorates = db.session.scalars(
        db.select(function_master.BiancaFunctionMaster.directorate)
        .where(function_master.BiancaFunctionMaster.directorate.is_not(None))
        .distinct()
        .order_by(function_master.BiancaFunctionMaster.directorate)
    ).all()
    return jsonify(
        items=[function_master.admin_row(row, used.get(row.id, 0)) for row in page.items],
        directorates=directorates,
        **meta,
    )


@api_bp.get("/masterdata/business-functions/<int:master_id>")
@require_permission(VIEW, MANAGE)
def masterdata_business_function(master_id: int):
    return jsonify(function_master.detail(_master(master_id)))


class MasterChange(Schema):
    name: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None


@api_bp.patch("/masterdata/business-functions/<int:master_id>")
@require_permission(MANAGE)
def masterdata_business_function_change(master_id: int):
    """Rename the row, or take it off the lookup (and back)."""
    master = _master(master_id)
    body = _body(MasterChange)
    if body.name is not None:
        function_master.rename(master, body.name, current_user())
    if body.is_active is not None:
        function_master.set_active(master, body.is_active, current_user())
    db.session.commit()
    return jsonify(function_master.detail(master))
