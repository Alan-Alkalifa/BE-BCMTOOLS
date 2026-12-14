"""Task Management (services/tasks.py), one tab per module, and the Home overview.

- `GET /api/tasks?module=scca|ra|ra_branch|bia|bcp|sites`: the tasks of one module the user sees
  (`tabs`; another module falls back to the first). BCM of the module sees all of them, everyone
  else what waits for them and what they started. Filters: `view` (mine: Waiting for me,
  approval: In approval), `type`, `level` (stuck, overdue, due) and `q`. `counts` are the cards
  (services/tasks.py `counts`), the same as on Home.
- `GET /api/tasks/summary`: each module at a glance, for the Home overview.

Task Management sends no reminders.
"""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_permissions, current_user, login_required
from ...services import tasks
from .. import api_bp
from ..ra.workflow import _page


@api_bp.get("/tasks")
@login_required
def tasks_list():
    user, permissions = current_user(), current_permissions()
    tabs = tasks.tabs(permissions)
    module = request.args.get("module")
    if module not in tabs:
        module = tabs[0] if tabs else None
    type_ = request.args.get("type") or None
    level = request.args.get("level") or None
    view = request.args.get("view") if request.args.get("view") in tasks.VIEWS else None
    q = request.args.get("q", "").strip() or None
    rows = tasks.collect(user, permissions) if tabs else []
    own = [task for task in rows if task["module"] == module]
    shown = [row for row in own if tasks.matches(row, None, type_, level, q, view)]
    oversees = module in tasks.overseen(permissions, user)
    return jsonify(
        **_page(shown, lambda task: task),
        module=module,
        tabs=[
            {"module": name, "total": sum(task["module"] == name for task in rows)} for name in tabs
        ],
        oversees=oversees,
        counts={
            "total": len(own),
            **{kind: sum(task["type"] == kind for task in own) for kind in tasks.TYPES},
            **(
                tasks.counts(rows, module, oversees, tasks.MASTER in set(permissions))
                if module
                else {}
            ),
        },
    )


@api_bp.get("/tasks/summary")
@login_required
def tasks_summary():
    return jsonify(tasks.summary(current_user(), current_permissions()))
