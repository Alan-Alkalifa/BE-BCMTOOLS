"""Task Management: the buildings and incidents waiting for approval, for the approvers
(`ra.location.approve`) and BCM admin. They are approved or rejected on the record's own page;
here they are listed, and their approvers can be reminded."""

from __future__ import annotations

from flask import abort, jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...extensions import db
from ...services.ra import approvals
from ...services.ra.access import APPROVE
from .. import api_bp
from .workflow import _page

ALLOWED = (APPROVE, "ra.manage", "ra_branch.manage")
TYPES = {"building", "register", "deactivate", "incident"}


@api_bp.get("/ra/tasks")
@require_permission(*ALLOWED)
def ra_tasks():
    type_ = request.args.get("type") or None
    kind = request.args.get("kind") or None
    q = request.args.get("q", "").strip() or None
    rows = approvals.tasks(
        type_ if type_ in TYPES else None,
        kind if kind in ("head_office", "branch") else None,
        q,
    )
    user, permissions = current_user(), current_permissions()
    return jsonify(
        **_page(rows, lambda task: approvals.view(task, user, permissions)),
        counts=approvals.counts(),
    )


@api_bp.post("/ra/tasks/<task_type>/<int:record_id>/remind")
@require_permission(*ALLOWED)
def ra_task_remind(task_type: str, record_id: int):
    if task_type not in ("building", "incident"):
        abort(404)
    task = approvals.find(task_type, record_id)
    if task is None:
        abort(404)
    sent = approvals.remind(task, current_user())
    db.session.commit()
    task = approvals.find(task_type, record_id)
    return jsonify(
        task=approvals.view(task, current_user(), current_permissions()), email_sent=sent
    )
