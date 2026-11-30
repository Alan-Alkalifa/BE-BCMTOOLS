"""What an organization change does to the BCPs (D39, D50): every running BCP (Draft or In
approval) of the changed unit, and of every unit under it, becomes Invalid; a Final BCP keeps its
validity. Invalid means read-only with the reason, its waiting sign-off steps closed, and the
Group back in "Waiting to start" when its final BIA still calls for a BCP.

Master data › Organization structure calls `structure_changed()` (services/bianca/org_changes.py)
in the same transaction as the change; nothing here commits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...extensions import db
from ...models import BcpEvent, BcpPlan, BcpSignoff
from ..admin import audit
from .plans import PATH, _normalised

if TYPE_CHECKING:
    from ...models import OrganizationChange

RUNNING = ("draft", "in_approval")
VERBS = {"rename": "renamed", "move": "moved", "closed": "closed"}


def affected(path) -> list[BcpPlan]:
    """The running BCPs at `path` (directorate, sub directorate, group) or any unit under it."""
    values = [(value or "").strip() for value in path]
    size = sum(1 for value in values if value)
    if not size:
        return []
    query = (
        db.select(BcpPlan)
        .where(
            BcpPlan.status.in_(RUNNING),
            *[
                _normalised(getattr(BcpPlan, field)) == value
                for field, value in zip(PATH[:size], values[:size], strict=True)
            ],
        )
        .order_by(BcpPlan.id)
        # Lock and re-read the rows: a Submit committed after this transaction's first read
        # must be seen (its status and pending step), not the snapshot.
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(query))


def reason(change: OrganizationChange) -> str:
    previous = " / ".join(
        value for value in (getattr(change, f"prev_{field}") for field in PATH) if value
    )
    text = (
        f"Organization change: {previous} {VERBS.get(change.kind, change.kind)}"
        f" on {change.effective_date:%d %b %Y}"
    )
    return text + (f" ({change.reference})" if change.reference else "")


def structure_changed(change: OrganizationChange) -> None:
    previous = tuple(getattr(change, f"prev_{field}") for field in PATH)
    text = reason(change)
    plans = affected(previous)
    if plans:
        # An UPDATE acts on the latest rows, whatever this session loaded before.
        db.session.execute(
            db.update(BcpSignoff)
            .where(
                BcpSignoff.plan_id.in_([plan.id for plan in plans]),
                BcpSignoff.status == "pending",
            )
            .values(status="closed")
            .execution_options(synchronize_session=False)
        )
    for plan in plans:
        db.session.expire(plan, ["signoffs"])
        plan.status = "invalid"
        plan.invalid_reason = text
        plan.pending_step = None
        # An open tab of this BCP then gets 409/403 instead of saving over the invalid state.
        plan.revision += 1
        plan.events.append(
            BcpEvent(
                action="invalidated",
                actor_id=change.recorded_by_id,
                detail={"change_id": change.id, "reason": text},
            )
        )
        audit.record(
            "bcp.invalidated",
            None,
            target=plan,
            detail={"ref_no": plan.ref_no, "change_id": change.id, "reason": text},
        )
