"""BIANCA live settings endpoint (Reminders, Escalation & Renewal notices)."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...services.bianca import reminders, settings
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
