"""RA activity in the audit log (Administration > Audit log > RA activity), like SCCA's.

Every change to a building (its details, pin, emergency contacts, occupants, recovery team and
call tree, its approval), an RA (created, edited, ratings, sign-off steps, deleted), an
incident (declared, approved, updated, closed) and the guidebook is an `ra.*` audit event.
Each event's detail names the record the way the log shows and searches it: `building` and
`building_id` (the building the change is about), `code` (the building ID), `ref_no` (the RA or
incident), `kind` (head_office or branch), plus what changed.
"""

from __future__ import annotations

from ...extensions import db
from ...models import RaAssessment, RaCrisisEvent, RaLocation, User
from ..admin import audit


def _about(target) -> dict:
    if isinstance(target, RaLocation):
        return {
            "building": target.name,
            "building_id": target.id,
            "code": target.code,
            "kind": target.kind,
        }
    if isinstance(target, RaAssessment):
        location = target.location
        return {
            "ref_no": target.ref_no,
            "building": location.name if location else None,
            "building_id": target.location_id,
            "kind": target.formula_version.kind if target.formula_version else None,
            "period": target.period_year,
        }
    if isinstance(target, RaCrisisEvent):
        location = target.location
        return {
            "ref_no": target.ref_no,
            "hazard": target.hazard_code,
            "building": location.name if location else None,
            "building_id": location.id if location else None,
        }
    return {}


def record(event: str, user: User | None, target=None, **detail) -> None:
    """An `ra.<event>` audit event about `target` (a building, an RA or an incident)."""
    db.session.flush()
    about = {key: value for key, value in _about(target).items() if value is not None}
    audit.record(
        f"ra.{event}",
        user,
        target=target,
        detail={**about, **{key: value for key, value in detail.items() if value is not None}},
    )


def changed(before: dict, after: dict) -> list[str]:
    """The fields whose value differs, in a stable order."""
    return sorted(key for key in after if before.get(key) != after.get(key))
