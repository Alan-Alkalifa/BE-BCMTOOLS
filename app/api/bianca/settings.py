"""BIANCA live settings & email templates endpoints."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...services.bianca import email_templates, reminders, settings
from .. import api_bp


@api_bp.get("/bianca/settings")
@require_permission("bianca.approval.manage")
def bianca_get_settings():
    return jsonify(settings.get())


@api_bp.put("/bianca/settings")
@require_permission("bianca.approval.manage")
def bianca_save_settings():
    body = request.get_json(silent=True) or {}
    return jsonify(settings.save(body, current_user()))


@api_bp.post("/bianca/settings/run-reminders")
@require_permission("bianca.approval.manage")
def bianca_run_reminders_now():
    result = reminders.run(ignore_window=True)
    return jsonify(result.as_dict())


@api_bp.get("/bianca/email-templates")
@require_permission("bianca.config.view")
def bianca_get_email_templates():
    return jsonify(email_templates.get())


@api_bp.post("/bianca/email-templates/preview")
@require_permission("bianca.config.view")
def bianca_preview_email_template():
    body = request.get_json(silent=True) or {}
    return jsonify(email_templates.preview(body))
