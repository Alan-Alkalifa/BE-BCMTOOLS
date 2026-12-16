"""A BIA's activity log: what happened to it, by whom and when.

Kept both in `bianca_approval_events` (for the BIA's inline Activity timeline) and in
`audit_events` (`bianca.*`, for Administration > Audit log > BIANCA activity and its reports).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, EmailOutbox, User
from ..admin import audit, mail
from ..scca.workdays import now_utc
from . import calculator as calc

SAVE_WINDOW = timedelta(minutes=30)
NOTE_LIMIT = 300

# action -> what the inline Activity dialog says
LABELS = {
    "created": "Created the BIA",
    "uploaded": "Uploaded the Excel workbook",
    "saved": "Saved the draft",
    "attached": "Attached the organisation structure",
    "detached": "Removed the organisation structure",
    "renewal_started": "Started the renewal",
    "renewal_created": "Renewal draft created",
    "exported": "Exported to Excel",
    "commented": "Commented",
    "submitted": "Submitted for approval",
    "approved": "Approved",
    "approved_on_behalf": "Approved on behalf",
    "rejected": "Returned for changes",
    "finalised": "Final",
    "reassigned": "Reassigned",
    "nudged": "Reminded",
    "cancelled": "Cancelled after an organization change",
    "invalidated": "Cancelled after an organization change",
    "need_update": "Marked as Need Update",
    "need_update_cleared": "Cleared Need Update",
    "update_started": "Started BIA update",
    "update_created": "Update draft created",
    "update_completed": "Update completed",
    "shared_submitted": "Requested Shared BIA approval",
    "shared_approved": "Approved Shared BIA step",
    "shared_approved_on_behalf": "Approved Shared BIA step on behalf",
    "shared_activated": "Activated Shared BIA link",
    "shared_rejected": "Returned Shared BIA request",
    "shared_nudged": "Reminded Shared BIA approver",
    "shared_reassigned": "Reassigned Shared BIA step",
    "shared_closed_only": "Marked cancelled BIA as Closed Only",
    "shared_unlinked": "Unlinked Shared BIA",
}

IGNORED_COLUMNS = {
    "id",
    "config_version_id",
    "ref_no",
    "status",
    "invalid_reason",
    "needs_update",
    "needs_update_reason",
    "needs_update_at",
    "needs_update_change_id",
    "pending_role",
    "input_method",
    "submitted_at",
    "finalised_at",
    "renewal_of_id",
    "created_by_id",
    "updated_by_id",
    "created_at",
    "updated_at",
    "group_description",
}

RA_FIELDS = {
    "ra_considers_bc",
    "ra_tools",
    "ra_controls_included",
    "ra_justification",
    "staff_senior",
    "staff_middle",
    "staff_manager",
    "staff_non_staff",
    "staff_others",
    "staff_others_note",
    "personnel_counts",
    "personnel_notes",
    "ra_completed",
}
APPROVAL_FIELDS = {"signoff_users", "bcm_coordinator_id", "bcm_alternate_id"}
FUNCTION_FIELDS = {
    "functions",
    "loss_formula",
    "justification_regulatory",
    "justification_customer",
    "justification_rto",
    "justification_dependency",
}
SECTION_ORDER = ("signoff", "ra", "functions", "approval")


def short(text: str | None) -> str | None:
    if not text:
        return None
    clean = text.strip()
    if not clean:
        return None
    return clean if len(clean) <= NOTE_LIMIT else clean[: NOTE_LIMIT - 1] + "…"


def record(
    event: str,
    bia: BiancaAssessment | None,
    actor: User | None = None,
    **detail: Any,
) -> None:
    """Write a `bianca.<event>` row into `audit_events`."""
    if bia is not None and bia.id is None:
        db.session.flush()
    payload: dict[str, Any] = {}
    if bia is not None:
        payload.update(
            {
                "ref_no": bia.ref_no,
                "org_group": bia.org_group,
                "directorate": bia.directorate,
                "status": bia.status,
            }
        )
    for key, value in detail.items():
        if value not in (None, [], ""):
            payload[key] = value
    clean_payload = {k: v for k, v in payload.items() if v not in (None, [], "")}
    audit.record(
        event if event.startswith("bianca.") else f"bianca.{event}",
        actor,
        target=bia,
        detail=clean_payload or None,
    )


def last_mail_error(
    recipients: list[str] | None,
    target: object | None = None,
    *,
    fallback: str | None = None,
) -> str:
    """Best human-readable reason why a notification email for `target` failed."""
    clean = [e.strip().lower() for e in (recipients or []) if e and "@" in e]
    target_id = getattr(target, "id", None)
    related_type = getattr(type(target), "__tablename__", None)
    if target is not None and target_id is not None and isinstance(related_type, str):
        outbox = db.session.scalar(
            db.select(EmailOutbox)
            .where(
                EmailOutbox.related_type == related_type,
                EmailOutbox.related_id == target_id,
            )
            .order_by(EmailOutbox.id.desc())
            .limit(1)
        )
        if outbox is not None and outbox.status == "failed" and outbox.last_error:
            return short(outbox.last_error) or "Email delivery failed."
    if not clean:
        return "No recipient email address."
    real, dummy = mail.split_recipients(clean)
    if not real and dummy:
        if mail.active_provider() is None:
            return (
                "Email is off: no SMTP provider is active. Choose one in Administration >"
                " Email settings."
            )
        return "Recipient uses a placeholder email address."
    return short(fallback) or "Email could not be delivered."


def record_failure(
    event: str,
    bia: BiancaAssessment | None,
    actor: User | None = None,
    *,
    error: str | None = None,
    persist: bool = False,
    **detail: Any,
) -> None:
    """Record a failed BIANCA action (`outcome='failed'`) with a short failure reason.

    Pass `persist=True` right before raising an HTTP error (e.g. ValidationFailed 422) so
    half-applied changes are rolled back while the failed audit entry still commits.
    """
    bia_id = bia.id if bia is not None else None
    actor_id = actor.id if actor is not None else None
    target = bia
    who = actor
    if persist:
        db.session.rollback()
        target = db.session.get(BiancaAssessment, bia_id) if bia_id is not None else None
        who = db.session.get(User, actor_id) if actor_id is not None else None
    record(
        event,
        target,
        who,
        outcome="failed",
        error=short(error) or "Action failed.",
        **detail,
    )
    if persist:
        db.session.commit()


def _row_values(row) -> tuple[str, ...]:
    return tuple(
        str(getattr(row, column))
        for column in row.__table__.columns.keys()
        if column not in {"id", "function_id"}
    )


def snapshot(bia: BiancaAssessment) -> dict[str, Any]:
    """Capture editable BIA fields and nested functions so edits can be diffed."""
    values: dict[str, Any] = {
        col.key: getattr(bia, col.key)
        for col in BiancaAssessment.__table__.columns
        if col.key not in IGNORED_COLUMNS
    }
    values["functions"] = [
        (
            fn.seq,
            fn.name,
            fn.expected_mtd,
            fn.suggested_mtd,
            fn.category,
            fn.planned_capacity,
            fn.total_staff,
            fn.staff_required,
            fn.recovery_level,
            fn.prioritization_strategy,
            fn.outstanding_strategy,
            fn.alt_site_strategy,
            fn.critical_activity,
            list(fn.loss or []),
            list(fn.regulatory_scores or []),
            list(fn.customer_scores or []),
            [_row_values(it) for it in fn.it_dependencies],
            [_row_values(dep) for dep in fn.dependencies],
        )
        for fn in bia.functions
    ]
    return values


def _section_for(field: str) -> str:
    if field in RA_FIELDS:
        return "ra"
    if field in APPROVAL_FIELDS:
        return "approval"
    if field in FUNCTION_FIELDS:
        return "functions"
    return "signoff"


def log_changes(
    bia: BiancaAssessment,
    actor: User | None,
    before: dict[str, Any],
    category_before: str | None,
) -> None:
    """Record `bianca.updated` in `audit_events` when any field changed since `before`."""
    after = snapshot(bia)
    fields = sorted(key for key in after if after[key] != before.get(key))
    category_after = calc.highest_category([fn.category for fn in bia.functions])
    if not fields and category_after == category_before:
        return
    sections = {_section_for(field) for field in fields}
    record(
        "updated",
        bia,
        actor,
        sections=[sec for sec in SECTION_ORDER if sec in sections],
        fields=fields,
        category_from=category_before if category_after != category_before else None,
        category_to=category_after if category_after != category_before else None,
    )


def log(
    bia: BiancaAssessment,
    action: str,
    user: User | None,
    note: str | None = None,
    *,
    mirror_audit: bool = True,
) -> BiancaApprovalEvent | None:
    """Add `action` to the BIA's log (`bianca_approval_events`) and optionally `audit_events`."""
    if bia.id is None:
        db.session.flush()
    now = now_utc()
    if action == "saved" and user is not None:
        last = db.session.scalar(
            db.select(BiancaApprovalEvent)
            .where(BiancaApprovalEvent.assessment_id == bia.id)
            .order_by(BiancaApprovalEvent.id.desc())
            .limit(1)
        )
        if (
            last is not None
            and last.action in {"saved", "created"}
            and last.actor_id == user.id
            and last.created_at is not None
            and now - last.created_at < SAVE_WINDOW
        ):
            if last.action == "saved":
                last.created_at = now
            return last
    event = BiancaApprovalEvent(
        assessment_id=bia.id,
        action=action[:24],
        actor_id=user.id if user else None,
        note=note,
        created_at=now,
    )
    db.session.add(event)
    db.session.flush()
    if mirror_audit and action != "saved":
        record(action, bia, user, note=short(note))
    return event
