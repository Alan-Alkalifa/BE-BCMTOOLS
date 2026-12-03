"""RA assessment period: when New building and Annual review RAs can be started.

The settings are a live tab of Administration > RA configuration (ra.config.view reads,
ra.config.manage changes); the pages read the state of their module with the RA module's access
permission. The rule and every place that enforces it are in services/ra/assessment_period.py."""

from __future__ import annotations

from flask import jsonify

from ...auth import current_user, require_permission
from ...schemas.ra import AssessmentPeriodIn
from ...services.ra import assessment_period
from ...services.ra.access import ANY_ACCESS
from .. import api_bp
from .common import body, kind_arg, require_kind

BASE = "/admin/ra-config"
VIEW, MANAGE = "ra.config.view", "ra.config.manage"


@api_bp.get(f"{BASE}/assessment-period")
@require_permission(VIEW)
def ra_config_assessment_period():
    """The saved setting of a module (`?kind=head_office|branch`), the module whose setting
    applies (the branch may use the head office's) and a preview with the next open periods."""
    return jsonify(assessment_period.settings_view(kind_arg()))


@api_bp.put(f"{BASE}/assessment-period")
@require_permission(MANAGE)
def ra_config_set_assessment_period():
    kind = kind_arg()
    values = body(AssessmentPeriodIn).model_dump()
    return jsonify(assessment_period.set_settings(kind, values, current_user()))


@api_bp.post(f"{BASE}/assessment-period/preview")
@require_permission(VIEW)
def ra_config_preview_assessment_period():
    """What the setting being typed would say today, for the settings tab: nothing is saved.
    A POST for its body; it needs only `ra.config.view`."""
    kind = kind_arg()
    values = body(AssessmentPeriodIn).model_dump()
    return jsonify(assessment_period.preview(kind, values))


@api_bp.get("/ra/assessment-period")
@require_permission(*ANY_ACCESS)
def ra_assessment_period():
    """Whether New building and Annual review RAs can be started now in a module, until when or
    from when, and the sentences the pages show."""
    kind = require_kind(kind_arg(), "access")
    return jsonify(assessment_period.page_view(kind))
