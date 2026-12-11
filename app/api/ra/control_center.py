"""RA HO and RA Branch > BCM Control Center, as SCCA's: the Overview tab in one request
(`kind=head_office|branch`). The BCM board and Window exceptions tabs use their own routes
(`/ra/approvals/board`, `/ra/window-exceptions`) and keep their permissions."""

from __future__ import annotations

from flask import jsonify
from werkzeug.exceptions import Forbidden

from ...auth import current_permissions, require_permission
from ...services.ra import control_center
from .. import api_bp
from .common import kind_arg
from .workflow import _filters, _signoff

PERMISSIONS = {
    "head_office": "ra.control_center.view",
    "branch": "ra_branch.control_center.view",
}


@api_bp.get("/ra/control-center/overview")
@require_permission(*PERMISSIONS.values())
def ra_control_center_overview():
    """Filters as RA Monitoring's: directorate, sub_directorate, org_group, division,
    department, region, level (highest residual) and reason."""
    kind = kind_arg()
    if PERMISSIONS[kind] not in current_permissions():
        module = "RA Branch" if kind == "branch" else "RA"
        raise Forbidden(f"You can't open the BCM Control Center of {module}.")
    return jsonify(
        control_center.overview(_filters(), set(current_permissions()), serialise=_signoff)
    )
