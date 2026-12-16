"""What an organization change does to the BIAs: the hook between Master data and the BIA module.

Master data > Organization structure calls `structure_changed()` each time a change that ends a
unit's current path is recorded: `rename`, `move` or `closed` (a Record change, a confirmed
import or Detected change, or the Edit form renaming or deactivating a unit). `new` never calls it.

Rule: when a unit is renamed or moved, running BIAs (Draft or In approval) stay active and are
flagged `Need Update` (`needs_update=True`) so owners and approvers can align them; when a unit is
closed, running BIAs become `Cancelled` (read-only, pending sign-off steps closed).

Master data finds the BIAs (`affected()`) and calls the hook in the same transaction as the
change; nothing here commits. The BCP module has its own rule in services/bcp/org_impact.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff
from ..admin import audit
from ..scca.workdays import now_utc

if TYPE_CHECKING:
    from ...models import OrganizationChange

# The statuses a structure change ends (models/bianca/constants.py STATUSES).
RUNNING = ("draft", "in_approval")
FIELDS = ("directorate", "sub_directorate", "org_group")
VERBS = {"rename": "renamed", "move": "moved", "closed": "closed"}


def _same_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    return len(a) == len(b) and all(x.casefold() == y.casefold() for x, y in zip(a, b, strict=True))


def _resolves_under(
    bia: BiancaAssessment,
    target_prefix: tuple[str, ...],
    changes: list[OrganizationChange],
) -> bool:
    """True if `bia`'s path (or subsequent rename/move target) matches `target_prefix`."""
    size = len(target_prefix)
    cur = tuple((getattr(bia, field) or "").strip() for field in FIELDS)
    if not all(cur):
        return False
    if _same_prefix(cur[:size], target_prefix):
        return True
    for row in changes:
        prev = tuple((getattr(row, f"prev_{field}") or "").strip() for field in FIELDS)
        nxt = tuple((getattr(row, field) or "").strip() for field in FIELDS)
        c_size = sum(1 for value in prev if value)
        if not c_size or c_size != sum(1 for value in nxt if value):
            continue
        if _same_prefix(cur[:c_size], prev[:c_size]):
            cur = nxt[:c_size] + cur[c_size:]
            if _same_prefix(cur[:size], target_prefix):
                return True
    return False


def _affected_by_status(
    path,
    statuses: tuple[str, ...],
    *,
    lock: bool = False,
    exclude_change_id: int | None = None,
) -> list[BiancaAssessment]:
    from ...models import OrganizationChange

    values = tuple((value or "").strip() for value in path)
    size = sum(1 for value in values if value)
    if not size:
        return []
    target_prefix = values[:size]
    query = (
        db.select(BiancaAssessment)
        .where(BiancaAssessment.status.in_(statuses))
        .order_by(BiancaAssessment.id)
    )
    if lock:
        # A Submit or an approval committed after this transaction's first read must be seen
        # (its status and pending step), not the snapshot.
        query = query.with_for_update().execution_options(populate_existing=True)
    candidates = list(db.session.scalars(query))
    if not candidates:
        return []
    change_query = db.select(OrganizationChange).where(
        OrganizationChange.kind.in_(("rename", "move"))
    )
    if exclude_change_id is not None:
        change_query = change_query.where(OrganizationChange.id < exclude_change_id)
    changes = list(db.session.scalars(change_query.order_by(OrganizationChange.id)))
    return [bia for bia in candidates if _resolves_under(bia, target_prefix, changes)]


def affected(
    path, *, lock: bool = False, exclude_change_id: int | None = None
) -> list[BiancaAssessment]:
    """The running BIAs at `path` (directorate, sub directorate, group) or any unit under it."""
    return _affected_by_status(path, RUNNING, lock=lock, exclude_change_id=exclude_change_id)


def affected_final(
    path, *, lock: bool = False, exclude_change_id: int | None = None
) -> list[BiancaAssessment]:
    """The final BIAs at `path` (directorate, sub directorate, group) or any unit under it."""
    return _affected_by_status(path, ("final",), lock=lock, exclude_change_id=exclude_change_id)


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
    """Update running BIAs (`draft` / `in_approval`) affected by an organization change.

    - `closed`: cancels the running BIAs and closes pending sign-offs.
    - `rename` / `move`: keeps them running and flags them `Need Update`.

    Called in the same transaction, after the change is written and before it commits; raising
    here rolls the whole change back."""
    if not bias:
        return
    text = reason(change)
    now = now_utc()
    if change.kind == "closed":
        # An UPDATE acts on the latest rows, whatever this session loaded before.
        db.session.execute(
            db.update(BiancaSignoff)
            .where(
                BiancaSignoff.assessment_id.in_([bia.id for bia in bias]),
                BiancaSignoff.status == "pending",
            )
            .values(status="closed", action_token_jti=None, pending_since=None)
            .execution_options(synchronize_session=False)
        )
        for bia in bias:
            db.session.expire(bia, ["signoffs"])
            prior_status = bia.status
            bia.status = "cancelled"
            bia.invalid_reason = text
            bia.cancel_reason = text
            bia.cancelled_at = now
            bia.cancelled_by_id = change.recorded_by_id
            bia.pending_role = None
            bia.needs_update = False
            bia.events.append(
                BiancaApprovalEvent(action="cancelled", actor_id=change.recorded_by_id, note=text)
            )
            audit.record(
                "bianca.cancelled",
                None,
                target=bia,
                detail={"ref_no": bia.ref_no, "change_id": change.id, "reason": text},
            )
            from . import shared

            shared.ensure_link_for_cancelled(
                bia, reason=text, actor_id=change.recorded_by_id, prior_status=prior_status
            )
        return

    for bia in bias:
        bia.needs_update = True
        bia.needs_update_reason = text
        bia.needs_update_at = now
        bia.needs_update_change_id = change.id
        bia.events.append(
            BiancaApprovalEvent(action="need_update", actor_id=change.recorded_by_id, note=text)
        )
        audit.record(
            "bianca.need_update_flagged",
            None,
            target=bia,
            detail={"ref_no": bia.ref_no, "change_id": change.id, "reason": text},
        )


def flag_final_for_change(change: OrganizationChange) -> list[BiancaAssessment]:
    """Flag Final BIAs at/under `change`'s previous path as Need Update after a rename or move."""
    if change.kind not in ("rename", "move"):
        return []
    prev = tuple(getattr(change, f"prev_{field}") for field in FIELDS)
    final_bias = affected_final(prev, lock=True, exclude_change_id=change.id)
    if not final_bias:
        return []
    text = reason(change)
    now = now_utc()
    for bia in final_bias:
        bia.needs_update = True
        bia.needs_update_reason = text
        bia.needs_update_at = now
        bia.needs_update_change_id = change.id
        bia.events.append(
            BiancaApprovalEvent(action="need_update", actor_id=change.recorded_by_id, note=text)
        )
        audit.record(
            "bianca.need_update_flagged",
            None,
            target=bia,
            detail={"ref_no": bia.ref_no, "change_id": change.id, "reason": text},
        )
    return final_bias
