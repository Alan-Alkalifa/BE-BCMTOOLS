"""BCP live settings: the reminder, escalation and renewal-notice rules (Administration > BCP
configuration > Reminders and escalation), as BIANCA's /bianca/settings. Only who holds
bcp.reminders.manage (BCM admin) reads and changes them: BCM management holds
bcp.approval.manage for the approval board, not for these rules."""

from __future__ import annotations

from flask import abort, jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...services.bcp import email_templates, reminders, settings
from .. import api_bp


def _require_template_editor() -> None:
    perms = set(current_permissions())
    if not perms & {"bcp.config.manage", "bcp.reminders.manage", "bcp.approval.manage"}:
        abort(403, "Only BCP configuration or BCM administrators can edit email templates.")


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


@api_bp.get("/bcp/email-templates")
@require_permission("bcp.config.view", "bcp.reminders.manage", "bcp.approval.manage")
def bcp_get_email_templates():
    return jsonify(email_templates.get())


@api_bp.put("/bcp/email-templates")
@require_permission("bcp.config.view", "bcp.reminders.manage", "bcp.approval.manage")
def bcp_save_email_templates():
    _require_template_editor()
    body = request.get_json(silent=True) or {}
    return jsonify(email_templates.save(body, current_user()))


@api_bp.post("/bcp/email-templates/preview")
@require_permission("bcp.config.view", "bcp.reminders.manage", "bcp.approval.manage")
def bcp_preview_email_template():
    body = request.get_json(silent=True) or {}
    return jsonify(email_templates.preview(body))
