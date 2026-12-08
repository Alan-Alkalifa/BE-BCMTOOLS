"""Need revision and In revision: the two states of a rejected SCCA draft.

A draft a signer rejected is *Need revision* until someone saves a change to its content, then
*In revision* until it is submitted again. The two never overlap: every screen (Manage list,
record header, Monitoring register, renewals, filters, cards and exports) asks this module.

A change is any saved edit to the SCCA's content (`scca.updated`, `scca.ratings_saved`,
`scca.interdependencies_saved` in the audit log). Comments, signer reassignments and opening
the record are not changes: comments come from the approvers, not the assessor.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from ...extensions import db
from ...models import AuditEvent, SccaAssessment, SccaSignoff

NEED_REVISION = "need_revision"
IN_REVISION = "in_revision"
LABELS = {NEED_REVISION: "Need revision", IN_REVISION: "In revision"}
EDIT_EVENTS = ("scca.updated", "scca.ratings_saved", "scca.interdependencies_saved")


def states(rejected_ids: Iterable[int]) -> dict[int, str]:
    """need_revision or in_revision for each id of a rejected draft (one query for all)."""
    ids = sorted(set(rejected_ids))
    if not ids:
        return {}
    events = db.session.execute(
        db.select(AuditEvent.target_id, AuditEvent.event, AuditEvent.created_at)
        .where(
            AuditEvent.target_type == SccaAssessment.__tablename__,
            AuditEvent.target_id.in_(ids),
            AuditEvent.event.in_(("scca.rejected", *EDIT_EVENTS)),
        )
        .order_by(AuditEvent.id)
    ).all()
    seen_reject: set[int] = set()
    edit_after: dict[int, bool] = {}
    latest_edit_at: dict[int, datetime] = {}
    for target_id, event, created_at in events:
        if event == "scca.rejected":
            seen_reject.add(target_id)
            edit_after[target_id] = False
        else:
            if target_id in seen_reject:
                edit_after[target_id] = True
            latest_edit_at[target_id] = created_at
    # A rejection from before the audit log recorded it: compare with the sign-off's date.
    missing = [aid for aid in ids if aid not in seen_reject]
    rejected_at: dict[int, datetime] = {}
    if missing:
        for aid, decided_at in db.session.execute(
            db.select(SccaSignoff.assessment_id, db.func.max(SccaSignoff.decided_at))
            .where(SccaSignoff.assessment_id.in_(missing), SccaSignoff.status == "rejected")
            .group_by(SccaSignoff.assessment_id)
        ):
            if decided_at:
                rejected_at[aid] = decided_at
    result = {}
    for aid in ids:
        if aid in seen_reject:
            changed = edit_after.get(aid, False)
        elif aid in rejected_at and aid in latest_edit_at:
            changed = latest_edit_at[aid] > rejected_at[aid]
        else:
            changed = False
        result[aid] = IN_REVISION if changed else NEED_REVISION
    return result


def rejected(assessment: SccaAssessment) -> bool:
    """A draft a signer rejected, not resubmitted yet (Submit resets the sign-off rows)."""
    return assessment.status == "draft" and any(
        row.status == "rejected" for row in assessment.signoffs
    )


def state(assessment: SccaAssessment | None, known: dict[int, str] | None = None) -> str | None:
    """need_revision, in_revision or None (not a rejected draft)."""
    if assessment is None or not rejected(assessment):
        return None
    if known is not None and assessment.id in known:
        return known[assessment.id]
    return states([assessment.id]).get(assessment.id, NEED_REVISION)


def states_for(items: Iterable[SccaAssessment | None]) -> dict[int, str]:
    """The states of the rejected drafts among `items`, for a list in one query."""
    return states(row.id for row in items if row is not None and rejected(row))


def fields(value: str | None) -> dict:
    """The API fields: revision_state plus the two exclusive flags."""
    return {
        "revision_state": value,
        "need_revision": value == NEED_REVISION,
        "in_revision": value == IN_REVISION,
    }


def status_text(status: str | None, value: str | None) -> str:
    """The status in words for the Excel exports."""
    if value in LABELS:
        return LABELS[value].lower()
    return (status or "").replace("_", " ")
