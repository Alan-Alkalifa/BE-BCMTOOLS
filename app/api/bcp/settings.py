"""BCP live settings: the reminder, escalation and renewal-notice rules (Administration > BCP
configuration > Reminders and escalation), as BIANCA's /bianca/settings. Only who holds
bcp.reminders.manage (BCM admin) reads and changes them: BCM management holds
bcp.approval.manage for the approval board, not for these rules."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...services.bcp import reminders, settings
from .. import api_bp


@api_bp.get("/bcp/settings")
@require_permission("bcp.reminders.manage")
def bcp_get_settings():
    return jsonify(settings.get())


@api_bp.put("/bcp/settings")
@require_permission("bcp.reminders.manage")
def bcp_save_settings():
    body = request.get_json(silent=True) or {}
    return jsonify(settings.save(body, current_user()))


@api_bp.post("/bcp/settings/run-reminders")
@require_permission("bcp.reminders.manage")
def bcp_run_reminders_now():
    return jsonify(reminders.run(ignore_window=True).as_dict())
