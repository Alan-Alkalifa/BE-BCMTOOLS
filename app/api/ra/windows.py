"""RA and RA Branch assessment windows, as SCCA's: what is open today (New assessment, Manage,
Renewals) and the window exceptions BCM Admin grants (RA / RA Branch > Window exceptions).
`kind=head_office|branch` picks the module."""

from __future__ import annotations

from flask import jsonify, request
from werkzeug.exceptions import Forbidden

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...schemas.ra.window import RaExceptionCreate, RaExceptionUpdate
from ...services.ra import window_exceptions, windows
from ...services.ra.access import ANY_ACCESS
from .. import api_bp
from .common import body, kind_arg, require_kind

PERMISSIONS = {
    "head_office": "ra.window.exception",
    "branch": "ra_branch.window.exception",
}
ANY_EXCEPTION = tuple(PERMISSIONS.values())
BASE = "/ra/window-exceptions"


def _exception_kind() -> str:
    """The module of `?kind=`, when the user may grant its exceptions."""
    kind = kind_arg()
    if PERMISSIONS[kind] not in current_permissions():
        module = "RA Branch" if kind == "branch" else "RA"
        raise Forbidden(f"You can't manage the window exceptions of {module}.")
    return kind


@api_bp.get("/ra/windows/current")
@require_permission(*ANY_ACCESS)
def ra_windows_current():
    """Per reason for assessment: open all year, or its window today and the next one."""
    return jsonify(windows.current(require_kind(kind_arg(), "access")))


@api_bp.get("/ra/assessment-period")
@require_permission(*ANY_ACCESS)
def ra_assessment_period():
    """Deprecated, for an older frontend: the assessment windows in the shape of the former
    assessment period. The windows themselves are GET /ra/windows/current."""
    return jsonify(windows.period_view(require_kind(kind_arg(), "access")))


@api_bp.get(BASE)
@require_permission(*ANY_EXCEPTION)
def ra_window_exceptions():
    kind = _exception_kind()
    status = request.args.get("status") or "active"
    if status not in window_exceptions.STATUSES:
        raise ValidationFailed({"status": "active, ended, revoked, all, expiring, used or unused."})
    items = window_exceptions.listing(
        kind, status, request.args.get("reason") or None, request.args.get("q") or None
    )
    return jsonify(items=items, reasons=window_exceptions.reasons(kind))


@api_bp.post(BASE)
@require_permission(*ANY_EXCEPTION)
def ra_window_exception_grant():
    kind = _exception_kind()
    row = window_exceptions.grant(kind, body(RaExceptionCreate), current_user())
    return jsonify(windows.exception_view(row)), 201


@api_bp.put(f"{BASE}/<int:exception_id>")
@require_permission(*ANY_EXCEPTION)
def ra_window_exception_update(exception_id: int):
    row = window_exceptions.get(_exception_kind(), exception_id)
    row = window_exceptions.update(row, body(RaExceptionUpdate), current_user())
    return jsonify(windows.exception_view(row))


@api_bp.delete(f"{BASE}/<int:exception_id>")
@require_permission(*ANY_EXCEPTION)
def ra_window_exception_revoke(exception_id: int):
    row = window_exceptions.get(_exception_kind(), exception_id)
    return jsonify(windows.exception_view(window_exceptions.revoke(row, current_user())))
