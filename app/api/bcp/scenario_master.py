"""Master data > BCP scenario and procedure, edited live (no draft)."""

from flask import jsonify

from ...auth import current_user, require_permission
from ...extensions import db
from ...services.bcp import scenario_master
from .. import api_bp
from ..admin.common import _body

VIEW = "masterdata.bcp_scenario.view"
MANAGE = "masterdata.bcp_scenario.manage"


def _view(scenarios: list[dict]) -> dict:
    conditions, version = scenario_master.conditions()
    return {"scenarios": scenarios, "conditions": conditions, "version": version}


@api_bp.get("/masterdata/bcp-scenarios")
@require_permission(VIEW, MANAGE)
def bcp_scenarios_get():
    scenarios = scenario_master.current()
    db.session.commit()  # the first read fills the master
    return jsonify(_view(scenarios))


@api_bp.put("/masterdata/bcp-scenarios")
@require_permission(MANAGE)
def bcp_scenarios_save():
    scenarios = scenario_master.save(_body(scenario_master.ScenarioList), current_user())
    return jsonify(_view(scenarios))
