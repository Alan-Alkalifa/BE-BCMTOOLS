"""BIA > BCM Control Center (MoM 14 Dec), as SCCA's and RA's: the Overview tab in one request.
The BCM board and Window exceptions tabs use their own routes (`/bianca/approvals/board`,
`/bianca/window-exceptions`) and keep their permissions."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...services.bianca import control_center, monitoring
from .. import api_bp

PERMISSION = "bianca.control_center.view"


def _text(name: str) -> str | None:
    value = request.args.get(name, "").strip()
    return value or None


@api_bp.get("/bianca/control-center/overview")
@require_permission(PERMISSION)
def bianca_control_center_overview():
    """Filters as BIA Monitoring's: directorate, sub_directorate, org_group, category (Business
    Critical, Important, Others) and reason (new_group, annual_review)."""
    filters = monitoring.Filters(
        directorate=_text("directorate"),
        sub_directorate=_text("sub_directorate"),
        org_group=_text("org_group"),
        category=_text("category"),
        reason=_text("reason"),
        user=current_user(),
        permissions=current_permissions(),
    )
    actor = current_user()
    assert actor is not None  # require_permission signed them in
    return jsonify(control_center.overview(filters, actor, set(current_permissions())))
