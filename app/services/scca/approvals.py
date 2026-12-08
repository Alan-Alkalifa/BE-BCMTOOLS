"""The Approval menu's lists: my inbox, coming up, my decision history, and the BCM board."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import or_

from ...extensions import db
from ...models import (
    SccaApprovalEvent,
    SccaAssessment,
    SccaComment,
    SccaSettings,
    SccaSignoff,
    User,
)
from . import config as scca_config
from . import monitoring, revision
from .roles import role_title
from .workdays import now_utc, working_days_between

HISTORY_DECISIONS = {
    "approved": "Approved",
    "rejected": "Rejected",
    "approved_on_behalf": "Approved on my behalf",
    "reassigned": "Reassigned away from me",
    "comment": "Comment",
}


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _thresholds() -> tuple[int, int]:
    config = db.session.scalars(db.select(SccaSettings)).first()
    if config is None:
        return 3, 7
    return config.reminder_after_days, config.escalate_after_days


def _row(assessment: SccaAssessment, step: SccaSignoff, now: datetime) -> dict:
    remind, escalate = _thresholds()
    since = step.pending_since or assessment.submitted_at
    days = working_days_between(since, now)
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "application_name": assessment.application_name,
        "application_code": assessment.application_code,
        "category": assessment.final_category or assessment.computed_category,
        "step": step.role,
        "step_title": role_title(step.role, assessment),
        "submitted_by": assessment.created_by.display_name if assessment.created_by else None,
        "submitted_at": _iso(assessment.submitted_at),
        "waiting_since": _iso(since),
        "working_days_waiting": days,
        "level": "escalated" if days >= escalate else "reminder" if days >= remind else "ok",
        "reminders_sent": step.reminders_sent or 0,
    }


def inbox(user: User, now: datetime | None = None) -> list[dict]:
    """SCCAs whose current step is mine, longest-waiting first."""
    now = now or now_utc()
    rows = db.session.execute(
        db.select(SccaAssessment, SccaSignoff)
        .join(SccaSignoff, SccaSignoff.assessment_id == SccaAssessment.id)
        .where(
            SccaAssessment.status == "in_approval",
            SccaSignoff.role == SccaAssessment.pending_role,
            SccaSignoff.user_id == user.id,
        )
    ).all()
    items = [_row(assessment, step, now) for assessment, step in rows]
    return sorted(items, key=lambda row: -row["working_days_waiting"])


def upcoming(user: User) -> list[dict]:
    """SCCAs in approval where I sign a later step."""
    rows = db.session.execute(
        db.select(SccaAssessment, SccaSignoff)
        .join(SccaSignoff, SccaSignoff.assessment_id == SccaAssessment.id)
        .where(SccaAssessment.status == "in_approval", SccaSignoff.user_id == user.id)
    ).all()
    items = []
    for assessment, step in rows:
        cfg = scca_config.for_assessment(assessment)
        order = {code: index for index, code in enumerate(cfg.step_codes)}
        if step.skipped or order.get(step.role, -1) <= order.get(assessment.pending_role, 99):
            continue
        skipped = {row.role for row in assessment.signoffs if row.skipped}
        between = [
            code
            for code in cfg.step_codes[order[assessment.pending_role] : order[step.role]]
            if code not in skipped
        ]
        items.append(
            {
                "id": assessment.id,
                "ref_no": assessment.ref_no,
                "application_name": assessment.application_name,
                "category": assessment.final_category or assessment.computed_category,
                "my_step": step.role,
                "my_step_title": cfg.title(step.role),
                "current_step": assessment.pending_role,
                "current_step_title": cfg.title(assessment.pending_role),
                "steps_before_mine": len(between),
            }
        )
    return sorted(items, key=lambda row: row["steps_before_mine"])


WAIT_LEVELS = ("ok", "reminder", "escalated")


def history(
    user: User,
    decision: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    *,
    step: str | None = None,
    categories: tuple[str, ...] = (),
    reason: str | None = None,
    q: str | None = None,
) -> list[dict]:
    """Every decision on a step that was mine, and my comments, newest first. Filters: the
    decision, the date range, the step, the SCCA's category and reason, and a search on the
    application code, name or ref. no."""
    events = db.session.execute(
        db.select(SccaApprovalEvent, SccaAssessment)
        .join(SccaAssessment, SccaAssessment.id == SccaApprovalEvent.assessment_id)
        .where(
            or_(
                (SccaApprovalEvent.actor_id == user.id)
                & SccaApprovalEvent.action.in_(("approved", "rejected")),
                (SccaApprovalEvent.from_user_id == user.id)
                & SccaApprovalEvent.action.in_(("approved_on_behalf", "reassigned")),
            )
        )
    ).all()
    items = [
        {
            "kind": event.action,
            "decision": HISTORY_DECISIONS[event.action],
            "by": event.actor.display_name if event.actor and event.actor_id != user.id else None,
            "at": event.created_at,
            "id": assessment.id,
            "ref_no": assessment.ref_no,
            "application_name": assessment.application_name,
            "application_code": assessment.application_code,
            "category": assessment.final_category or assessment.computed_category,
            "reason": assessment.assessment_reason,
            "step": event.role,
            "step_title": role_title(event.role) or None,
            "note": event.note,
            "status_now": assessment.status,
        }
        for event, assessment in events
    ]
    comments = db.session.execute(
        db.select(SccaComment, SccaAssessment)
        .join(SccaAssessment, SccaAssessment.id == SccaComment.assessment_id)
        .where(SccaComment.author_id == user.id)
    ).all()
    items += [
        {
            "kind": "comment",
            "decision": HISTORY_DECISIONS["comment"],
            "by": None,
            "at": comment.created_at,
            "id": assessment.id,
            "ref_no": assessment.ref_no,
            "application_name": assessment.application_name,
            "application_code": assessment.application_code,
            "category": assessment.final_category or assessment.computed_category,
            "reason": assessment.assessment_reason,
            "step": comment.author_role,
            "step_title": role_title(comment.author_role) or None,
            "note": comment.body,
            "tab": comment.tab,
            "status_now": assessment.status,
        }
        for comment, assessment in comments
    ]
    if decision:
        items = [row for row in items if row["kind"] == decision]
    if date_from:
        items = [row for row in items if row["at"] and row["at"].date() >= date_from]
    if date_to:
        items = [row for row in items if row["at"] and row["at"].date() <= date_to]
    if step:
        items = [row for row in items if row["step"] == step]
    if categories:
        items = [row for row in items if row["category"] in categories]
    if reason:
        items = [row for row in items if row["reason"] == reason]
    if q:
        term = q.lower()
        items = [
            row
            for row in items
            if term
            in " ".join(
                filter(None, [row["application_name"], row["application_code"], row["ref_no"]])
            ).lower()
        ]
    items.sort(key=lambda row: row["at"] or datetime.min, reverse=True)
    # Status now: Need revision or In revision for a rejected draft, as everywhere else.
    sccas = {assessment.id: assessment for _, assessment in [*events, *comments]}
    known = revision.states_for(sccas.values())
    for row in items:
        row["at"] = _iso(row["at"])
        row.update(revision.fields(revision.state(sccas[row["id"]], known)))
    return items


def board(
    filters: monitoring.Filters,
    actor: User,
    step: str | None = None,
    approver_id: int | None = None,
    level: str | None = None,
) -> list[dict]:
    """Every SCCA in approval, for BCM, with what this BCM user may do on each. Filters: the
    monitoring ones (category, reason, search, ...), the step, the approver and the waiting
    level (ok, reminder due, escalated)."""
    rows = monitoring.bottlenecks(filters)
    if step:
        rows = [row for row in rows if row["step"] == step]
    if approver_id:
        rows = [row for row in rows if row["approver_id"] == approver_id]
    if level:
        rows = [row for row in rows if row["level"] == level]
    own = set(
        db.session.scalars(
            db.select(SccaAssessment.id).where(
                or_(
                    SccaAssessment.created_by_id == actor.id,
                    SccaAssessment.contributor_id == actor.id,
                )
            )
        )
    )
    for row in rows:
        row["can_act"] = row["id"] not in own
    return rows
