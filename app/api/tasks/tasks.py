"""Task Management across every module (services/tasks.py), and the Home overview.

- `GET /api/tasks?scope=mine|all`: my tasks (everyone), or every task of the modules the user
  oversees (BCM). Filters: `module`, `type`, `level` (stuck, overdue, due) and `q`.
- `GET /api/tasks/summary`: the counts for the Home overview.
- `POST /api/tasks/{remind}/{id}/remind`: remind whoever must act now (a sign-off step's signer,
  or the approvers of a building or incident). It counts as a reminder.
"""

from __future__ import annotations

from flask import abort, jsonify, request
from werkzeug.exceptions import Conflict, Forbidden

from ...auth import current_permissions, current_user, login_required
from ...extensions import db
from ...models import RaAssessment, SccaAssessment
from ...services import tasks
from ...services.ra import approvals as ra_approvals
from ...services.ra import reminders as ra_reminders
from ...services.ra.access import APPROVE, is_manager
from ...services.scca import approval as scca_approval
from .. import api_bp
from ..ra.workflow import _page


@api_bp.get("/tasks")
@login_required
def tasks_list():
    user, permissions = current_user(), current_permissions()
    scope = (
        "all" if request.args.get("scope") == "all" and tasks.can_see_all(permissions) else "mine"
    )
    module = request.args.get("module") or None
    type_ = request.args.get("type") or None
    level = request.args.get("level") or None
    q = request.args.get("q", "").strip() or None
    rows = tasks.collect(user, permissions, scope)
    counts = {
        "total": len(rows),
        **{kind: sum(task["type"] == kind for task in rows) for kind in tasks.TYPES},
        **{name: sum(task["module"] == name for task in rows) for name in tasks.MODULES},
    }
    shown = [row for row in rows if tasks.matches(row, module, type_, level, q)]
    return jsonify(
        **_page(shown, lambda task: task),
        scope=scope,
        counts=counts,
        can_see_all=tasks.can_see_all(permissions),
        modules=tasks.all_modules(permissions),
    )


@api_bp.get("/tasks/summary")
@login_required
def tasks_summary():
    return jsonify(tasks.summary(current_user(), current_permissions()))


@api_bp.post("/tasks/<remind>/<int:record_id>/remind")
@login_required
def tasks_remind(remind: str, record_id: int):
    user, permissions = current_user(), current_permissions()
    if remind in ("building", "incident"):
        if not (APPROVE in permissions or is_manager(permissions)):
            raise Forbidden("You can't remind the approvers.")
        task = ra_approvals.find(remind, record_id)
        if task is None:
            abort(404)
        sent = ra_approvals.remind(task, user)
        db.session.commit()
    elif remind == "ra_signoff":
        assessment = db.get_or_404(RaAssessment, record_id)
        if not is_manager(permissions, assessment.formula_version.kind):
            raise Forbidden("Only BCM can remind the signer.")
        if assessment.status != "in_signoff":
            raise Conflict("This RA is not waiting for a sign-off.")
        sent = ra_reminders.nudge(assessment, user)
    elif remind == "scca_signoff":
        if "scca.approval.manage" not in permissions:
            raise Forbidden("Only BCM can remind the approver.")
        assessment = db.get_or_404(SccaAssessment, record_id)
        if assessment.status != "in_approval":
            raise Conflict("This SCCA is not waiting for approval.")
        sent = scca_approval.nudge(assessment, user).email_sent
    else:
        abort(404)
    return jsonify(sent=bool(sent))
