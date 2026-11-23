"""Master data > Master MTD: the MTD choices of the BIA, edited live (no draft)."""

from flask import jsonify

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import BiancaConfigVersion
from ...services.bianca import config, mtd_master
from .. import api_bp
from ..admin.common import _body

VIEW = "masterdata.mtd.view"
MANAGE = "masterdata.mtd.manage"


def _context() -> dict:
    """What the page shows next to the master: the versions that hold a copy of it, the rule
    that pins Suggested MTD, and the time conversion of the converted hours."""
    active = config.active_version()
    draft = db.session.scalar(
        db.select(BiancaConfigVersion).where(BiancaConfigVersion.slot == "draft")
    )
    cfg = config.load()
    return {
        "active_version": active.code if active else None,
        "draft_version": draft.code if draft else None,
        "rule_users": mtd_master.rule_users(),
        "hours_per_day": cfg.HOURS_PER_DAY,
        "days_per_week": cfg.DAYS_PER_WEEK,
    }


@api_bp.get("/masterdata/mtd")
@require_permission(VIEW, MANAGE)
def mtd_master_get():
    master = mtd_master.current()
    db.session.commit()  # the first read fills the master
    return jsonify(**master, **_context())


@api_bp.put("/masterdata/mtd/suggested")
@require_permission(MANAGE)
def mtd_master_save_suggested():
    master = mtd_master.save_suggested(_body(mtd_master.SuggestedList), current_user())
    return jsonify(**master, **_context())


@api_bp.put("/masterdata/mtd/options")
@require_permission(MANAGE)
def mtd_master_save_options():
    master = mtd_master.save_options(_body(mtd_master.OptionList), current_user())
    return jsonify(**master, **_context())
