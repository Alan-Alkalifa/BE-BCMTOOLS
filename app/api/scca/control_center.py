"""SCCA > BCM Control Center (PRD 10 Dec 2026): the Overview tab in one request. The BCM
board and Window exceptions tabs use their own routes (`/scca/approvals/board`,
`/scca/window-exceptions`) and keep their permissions."""

from __future__ import annotations

from flask import jsonify

from ...auth import current_permissions, current_user, require_permission
from ...services.scca import control_center
from .. import api_bp
from .workflow import _filters

PERMISSION = "scca.control_center.view"


@api_bp.get("/scca/control-center/overview")
@require_permission(PERMISSION)
def scca_control_center_overview():
    """Filters: directorate, sub_directorate, division, department, category (repeatable or
    comma-separated) and reason, as in Monitoring."""
    return jsonify(control_center.overview(_filters(), current_user(), set(current_permissions())))
