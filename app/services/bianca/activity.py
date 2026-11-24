"""A BIA's activity log: what happened to it, by whom and when.

Kept with the approval history (`bianca_approval_events`): submitted, approved, rejected and
finalised come from approval.py and submit.py; this module adds the draft's own events. Saves
are folded: a save by the same person within `SAVE_WINDOW` of their last one updates that row
instead of adding another, so typing for an hour is one line, not hundreds.
"""

from __future__ import annotations

from datetime import timedelta

from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, User
from ..scca.workdays import now_utc

SAVE_WINDOW = timedelta(minutes=30)

# action -> what the log says (the approval actions keep their own wording in the UI)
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
}


def log(
    bia: BiancaAssessment, action: str, user: User | None, note: str | None = None
) -> BiancaApprovalEvent | None:
    """Add `action` to the BIA's log (a save close to the same person's last one is folded)."""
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
    return event
