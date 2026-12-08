"""What an organization change does to the BIAs: the hook between Master data and the BIA module.

Master data > Organization structure calls `structure_changed()` each time a change that ends a
unit's current path is recorded: `rename`, `move` or `closed` (a Record change, a confirmed
import or Detected change, or the Edit form renaming or deactivating a unit). `new` never calls it.

Rule (D19, 2026-11-24; details decided 2026-12-05): every running BIA (Draft or In approval) of
the changed unit, *and of every unit under it*, becomes Invalid and is entered again as a new BIA
for the new unit; a Final BIA keeps its validity. Invalid means: read-only, kept with the reason
(the change, its date and reference), its waiting sign-off steps closed, no more reminders or
approval links, still listed in Manage (with an Invalid badge) and in Monitoring, where it does
not count as the Group's running BIA. No email is sent (a later proposal, with the BCP's T9).

Master data finds the BIAs (`affected()`) and calls the hook in the same transaction as the
change; nothing here commits. The BCP module has the same rule in services/bcp/org_impact.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff
from ..admin import audit

if TYPE_CHECKING:
    from ...models import OrganizationChange

# The statuses a structure change ends (models/bianca/constants.py STATUSES).
RUNNING = ("draft", "in_approval")
FIELDS = ("directorate", "sub_directorate", "org_group")
VERBS = {"rename": "renamed", "move": "moved", "closed": "closed"}


def affected(path, *, lock: bool = False) -> list[BiancaAssessment]:
    """The running BIAs at `path` (directorate, sub directorate, group) or any unit under it.

    Names match as the database compares them (case and trailing spaces ignored). `lock` is for
    the change itself: the rows are locked and read again before they are made invalid."""
    values = [(value or "").strip() for value in path]
    size = sum(1 for value in values if value)
    if not size:
        return []
    query = (
        db.select(BiancaAssessment)
        .where(
            BiancaAssessment.status.in_(RUNNING),
            *[
                getattr(BiancaAssessment, field) == value
                for field, value in zip(FIELDS[:size], values[:size], strict=True)
            ],
        )
        .order_by(BiancaAssessment.id)
    )
    if lock:
        # A Submit or an approval committed after this transaction's first read must be seen
        # (its status and pending step), not the snapshot.
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.session.scalars(query))


def summary(bia: BiancaAssessment) -> dict:
    creator = bia.created_by if hasattr(bia, "created_by") else None
    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "status": bia.status,
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "created_by": (creator.display_name or creator.username) if creator else None,
    }


def reason(change: OrganizationChange) -> str:
    """The line kept on an invalid BIA, e.g. "Organization change: IT / Payments renamed on
    05 Dec 2026 (SK-12/2026)"."""
    previous = " / ".join(
        value for value in (getattr(change, f"prev_{field}") for field in FIELDS) if value
    )
    text = (
        f"Organization change: {previous} {VERBS.get(change.kind, change.kind)}"
        f" on {change.effective_date:%d %b %Y}"
    )
    return text + (f" ({change.reference})" if change.reference else "")


def structure_changed(change: OrganizationChange, bias: list[BiancaAssessment]) -> None:
    """Make `bias` (the running BIAs `affected()` found at the change's previous path) invalid.

    Called in the same transaction, after the change is written and before it commits; raising
    here rolls the whole change back."""
    if not bias:
        return
    text = reason(change)
    # An UPDATE acts on the latest rows, whatever this session loaded before.
    db.session.execute(
        db.update(BiancaSignoff)
        .where(
            BiancaSignoff.assessment_id.in_([bia.id for bia in bias]),
            BiancaSignoff.status == "pending",
        )
        .values(status="closed")
        .execution_options(synchronize_session=False)
    )
    for bia in bias:
        db.session.expire(bia, ["signoffs"])
        bia.status = "invalid"
        bia.invalid_reason = text
        bia.pending_role = None
        bia.events.append(
            BiancaApprovalEvent(action="invalidated", actor_id=change.recorded_by_id, note=text)
        )
        audit.record(
            "bianca.invalidated",
            None,
            target=bia,
            detail={"ref_no": bia.ref_no, "change_id": change.id, "reason": text},
        )
