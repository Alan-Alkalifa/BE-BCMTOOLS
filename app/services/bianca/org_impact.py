"""What an organization change does to the BIAs: the hook between Master data and the BIA module.

Master data > Organization structure calls `structure_changed()` each time a change that ends a
unit's current path is recorded: `rename`, `move` or `closed` (a Record change, a confirmed
Detected change, or the Edit form renaming or deactivating a BIA-only unit). `new` never calls it.

Rule agreed with the supervisor (2026-11-24): every running BIA (Draft or In approval) of the
changed unit, *and of every unit under it*, becomes Invalid and must be entered again for the new
unit; a Final BIA keeps its validity. Invalid means: kept read-only for audit with the reason
(the change, its reference and date), its waiting sign-off steps closed, no more reminders, out
of Manage and Approval, still in Monitoring with an Invalid badge; the BIA's creator and the
Group's assigned user are told by email to start a new BIA.

OWNED BY THE BIA MODULE. Master data only finds the BIAs (`affected()`, read only) and calls the
hook; marking them Invalid is left to the BIA module, in `structure_changed()` below.
See docs/superpowers/specs/2026-11-24-organization-bia-invalid-handoff.md.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...extensions import db
from ...models import BiancaAssessment

if TYPE_CHECKING:
    from ...models import OrganizationChange

# The statuses a structure change ends (models/bianca/constants.py STATUSES).
RUNNING = ("draft", "in_approval")
FIELDS = ("directorate", "sub_directorate", "org_group")


def affected(path) -> list[BiancaAssessment]:
    """The running BIAs at `path` (directorate, sub directorate, group) or any unit under it.

    Names match as the database compares them (case and trailing spaces ignored)."""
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


def structure_changed(change: OrganizationChange, bias: list[BiancaAssessment]) -> None:
    """Called in the same transaction, after the change is written and before it commits.

    `bias` are `affected(previous path of the change)`. TODO (BIA module): mark them Invalid
    as the module docstring says. Until then a structure change leaves the BIAs as they are.
    Raising here rolls the whole change back.
    """
    return None
