"""SCCA assessment windows: what is open today (New assessment, Renewals) and the window
exceptions BCM Admin grants (SCCA > Window exceptions)."""

from __future__ import annotations

from flask import jsonify, request
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...schemas.scca.window import ExceptionCreate, ExceptionRevoke, ExceptionUpdate
from ...services.scca import config as scca_config
from ...services.scca import window_exceptions, windows
from ...services.scca.formula import active_version
from .. import api_bp

PERMISSION = "scca.window.exception"


def _body(schema):
    return schema.model_validate(request.get_json(silent=True) or {})


@api_bp.get("/scca/windows/current")
@require_permission("scca.access")
def scca_windows_current():
    version = active_version()
    if version is None:
        raise Conflict("There is no active SCCA configuration version.")
    return jsonify(windows.current(scca_config.for_version(version)))


@api_bp.get("/scca/window-exceptions")
@require_permission(PERMISSION)
def scca_window_exceptions():
    status = request.args.get("status") or "active"
    if status not in window_exceptions.STATUSES:
        raise ValidationFailed({"status": "active, expiring, ended, used, unused, revoked or all."})
    items = window_exceptions.listing(
        status, request.args.get("reason") or None, request.args.get("q") or None
    )
    return jsonify(items=items, reasons=window_exceptions.reasons())


@api_bp.post("/scca/window-exceptions")
@require_permission(PERMISSION)
def scca_window_exception_grant():
    row = window_exceptions.grant(_body(ExceptionCreate), current_user())
    return jsonify(window_exceptions.views([row])[0]), 201


@api_bp.put("/scca/window-exceptions/<int:exception_id>")
@require_permission(PERMISSION)
def scca_window_exception_update(exception_id: int):
    row = window_exceptions.update(
        window_exceptions.get(exception_id), _body(ExceptionUpdate), current_user()
    )
    return jsonify(window_exceptions.views([row])[0])


@api_bp.delete("/scca/window-exceptions/<int:exception_id>")
@require_permission(PERMISSION)
def scca_window_exception_revoke(exception_id: int):
    note = _body(ExceptionRevoke).note
    row = window_exceptions.revoke(window_exceptions.get(exception_id), current_user(), note)
    return jsonify(window_exceptions.views([row])[0])
