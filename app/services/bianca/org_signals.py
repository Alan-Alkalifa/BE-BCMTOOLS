"""The signal an organization change sends to the modules that use the units (D98 Q10, D99).

Administration > Organization structure owns the units; BIA, BCP and the master business
functions (other modules) decide what a change means for their records. Every change
`org_changes.record()` writes sends one `UnitChangeSignal` to the named listeners, in the same
transaction: a listener that raises rolls the whole change back.

The supervisor's rule (directive 2, working assumption Q1): when the structure changes but the
BIA's business functions stay the same, the BIA needs an update; when they differ, it is invalid.
The structure cannot tell which: the master business functions can, once they exist, by setting
a check (`set_function_check`). Until then `business_functions_same` is None and the BIA and BCP
listeners keep today's rule (D19, D50): running BIAs and BCPs at and below the unit become Invalid.
The BIA module can replace its listener (`subscribe("bia", ...)`) when it has a "needs update"
state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from typing import TYPE_CHECKING

from ...extensions import db
from ...models import OrganizationUnit

if TYPE_CHECKING:
    from ...models import OrganizationChange

FIELDS = ("directorate", "sub_directorate", "org_group")
# The kinds that end a unit's current path: the BIA and BCP listeners act on these only.
ENDING = ("rename", "move", "closed")


@dataclass(frozen=True)
class UnitChangeSignal:
    change_id: int
    kind: str
    level: str
    # The unit's ID: a renamed or moved unit keeps it (D98 Q9). None only if the row is gone.
    unit_id: int | None
    # The unit and every unit under it.
    unit_ids: tuple[int, ...]
    previous: tuple[str, ...]
    current: tuple[str, ...]
    effective_date: date
    reference: str | None
    recorded_by_id: int | None
    # Whether the BIA's business functions stay the same; None while no check is set, and for
    # a new or closed unit (nothing to compare with).
    business_functions_same: bool | None

    def as_detail(self) -> dict:
        """For the audit log: plain JSON values."""
        detail = asdict(self)
        detail["effective_date"] = self.effective_date.isoformat()
        detail["previous"] = list(self.previous)
        detail["current"] = list(self.current)
        detail["unit_ids"] = list(self.unit_ids)
        return detail


Listener = Callable[[UnitChangeSignal, "OrganizationChange"], None]
FunctionCheck = Callable[[UnitChangeSignal], bool | None]


def _bia(signal: UnitChangeSignal, change: OrganizationChange) -> None:
    """Running BIAs at/under the unit become Need Update on rename/move, or Cancelled on close."""
    if signal.kind not in ENDING:
        return
    from . import org_impact

    org_impact.structure_changed(
        change,
        org_impact.affected(signal.previous, lock=True, exclude_change_id=change.id),
    )


def _bcp(signal: UnitChangeSignal, change: OrganizationChange) -> None:
    """The BCP module's own hook (D50): its running BCPs below the unit become Invalid."""
    if signal.kind not in ENDING:
        return
    from ..bcp import org_impact as bcp_org_impact

    bcp_org_impact.structure_changed(change)


DEFAULT_LISTENERS: dict[str, Listener] = {"bia": _bia, "bcp": _bcp}
_listeners: dict[str, Listener] = dict(DEFAULT_LISTENERS)
_function_check: FunctionCheck | None = None


def subscribe(name: str, listener: Listener) -> None:
    """Add a listener, or replace the one with this name ("bia", "bcp"). Called in order of
    first registration."""
    _listeners[name] = listener


def set_function_check(check: FunctionCheck | None) -> None:
    """The master business functions' answer to "do the business functions stay the same?"."""
    global _function_check
    _function_check = check


def reset() -> None:
    """Back to the default listeners and no check (tests)."""
    global _function_check
    _listeners.clear()
    _listeners.update(DEFAULT_LISTENERS)
    _function_check = None


def _units(path: tuple[str, ...], size: int) -> list[OrganizationUnit]:
    return list(
        db.session.scalars(
            db.select(OrganizationUnit)
            .where(
                *[
                    getattr(OrganizationUnit, field) == value
                    for field, value in zip(FIELDS[:size], path, strict=False)
                ]
            )
            .order_by(OrganizationUnit.id)
        )
    )


def build(change: OrganizationChange) -> UnitChangeSignal:
    """The signal for a change already applied to the structure (rows moved, opened or closed)."""
    previous = tuple(getattr(change, f"prev_{field}") or "" for field in FIELDS)
    current = tuple(getattr(change, field) or "" for field in FIELDS)
    size = FIELDS.index(change.level) + 1
    # Where the unit is now: a closed unit stays at its previous path, inactive.
    rows = _units(previous if change.kind == "closed" else current, size)
    unit = next(
        (row for row in rows if all(getattr(row, field) == "" for field in FIELDS[size:])), None
    )
    signal = UnitChangeSignal(
        change_id=change.id,
        kind=change.kind,
        level=change.level,
        unit_id=unit.id if unit else None,
        unit_ids=tuple(row.id for row in rows),
        previous=previous,
        current=current,
        effective_date=change.effective_date,
        reference=change.reference,
        recorded_by_id=change.recorded_by_id,
        business_functions_same=None,
    )
    if _function_check is not None and change.kind in ("rename", "move"):
        signal = UnitChangeSignal(
            **{**asdict(signal), "business_functions_same": _function_check(signal)}
        )
    return signal


def send(signal: UnitChangeSignal, change: OrganizationChange) -> None:
    for listener in list(_listeners.values()):
        listener(signal, change)
