"""BIANCA assessment windows: what is open today and the window exceptions BCM Admin grants
(`BIANCA > Window exceptions`)."""

from __future__ import annotations

from datetime import date

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...schemas.bianca.window import BiancaExceptionCreate, BiancaExceptionUpdate
from ...services.bianca import config as bianca_config
from ...services.bianca import window_exceptions, windows
from .. import api_bp

PERMISSION = "bianca.window.exception"


def _body(schema):
    return schema.model_validate(request.get_json(silent=True) or {})


@api_bp.get("/bianca/windows/current")
@require_permission("bianca.access")
def bianca_windows_current():
    return jsonify(windows.current(bianca_config.load()))


@api_bp.get("/bianca/window-exceptions")
@require_permission(PERMISSION)
def bianca_window_exceptions():
    status = request.args.get("status") or "active"
    if status not in window_exceptions.STATUSES:
        raise ValidationFailed({"status": "active, ended, revoked or all."})
    items = window_exceptions.listing(
        status, request.args.get("reason") or None, request.args.get("q") or None
    )
    return jsonify(items=items, reasons=window_exceptions.reasons())


@api_bp.post("/bianca/window-exceptions")
@require_permission(PERMISSION)
def bianca_window_exception_grant():
    row = window_exceptions.grant(_body(BiancaExceptionCreate), current_user())
    return jsonify(windows.exception_view(row)), 201


@api_bp.put("/bianca/window-exceptions/<int:exception_id>")
@require_permission(PERMISSION)
def bianca_window_exception_update(exception_id: int):
    row = window_exceptions.update(
        window_exceptions.get(exception_id), _body(BiancaExceptionUpdate), current_user()
    )
    return jsonify(windows.exception_view(row))


@api_bp.delete("/bianca/window-exceptions/<int:exception_id>")
@require_permission(PERMISSION)
def bianca_window_exception_revoke(exception_id: int):
    row = window_exceptions.revoke(window_exceptions.get(exception_id), current_user())
    return jsonify(windows.exception_view(row))


@api_bp.post("/admin/bianca-config/window-transition")
@require_permission("bianca.config.manage")
def bianca_window_transition():
    body = request.get_json(silent=True) or {}
    raw_until = str(body.get("until") or "").strip()
    try:
        until = date.fromisoformat(raw_until)
    except ValueError as error:
        raise ValidationFailed({"until": "Use an ISO date (YYYY-MM-DD)."}) from error
    return jsonify(windows.transition(until, current_user()))
