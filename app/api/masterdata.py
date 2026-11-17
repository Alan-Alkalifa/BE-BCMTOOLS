"""Administration > Master data: the masters BCM keeps for the modules. For now the MTD master
of BIANCA (/masterdata/mtds); the building master keeps its own endpoints (/ra/locations)."""

from flask import abort, jsonify, request

from ..auth import current_user, require_permission
from ..extensions import db
from ..models import BiancaMtd
from ..schemas.bianca.mtd import MtdIn
from ..services.bianca import mtd
from . import api_bp


def _body() -> MtdIn:
    return MtdIn.model_validate(request.get_json(silent=True) or {})


@api_bp.get("/masterdata/mtds")
@require_permission("masterdata.access", "master.mtd.manage")
def masterdata_list_mtds():
    """Every MTD choice in its order, active or not (`active=1` or `0` to filter; `q` searches
    the name, code and category)."""
    query = db.select(BiancaMtd)
    if (active := request.args.get("active")) in {"1", "0"}:
        query = query.where(BiancaMtd.is_active.is_(active == "1"))
    if q := request.args.get("q", "").strip():
        term = f"%{q}%"
        query = query.where(
            BiancaMtd.name.ilike(term) | BiancaMtd.code.ilike(term) | BiancaMtd.category.ilike(term)
        )
    rows = db.session.scalars(query.order_by(BiancaMtd.sort_order, BiancaMtd.id)).all()
    return jsonify(items=[mtd.mtd_dict(row) for row in rows])


@api_bp.post("/masterdata/mtds")
@require_permission("master.mtd.manage")
def masterdata_create_mtd():
    row = mtd.save(None, _body(), current_user())
    db.session.commit()
    return jsonify(mtd.mtd_dict(row)), 201


@api_bp.put("/masterdata/mtds/<int:mtd_id>")
@require_permission("master.mtd.manage")
def masterdata_update_mtd(mtd_id: int):
    """Changes a choice. BIAs keep the name they chose; inactive choices are no longer offered."""
    row = db.session.get(BiancaMtd, mtd_id)
    if row is None:
        abort(404)
    mtd.save(row, _body(), current_user())
    db.session.commit()
    return jsonify(mtd.mtd_dict(row))
