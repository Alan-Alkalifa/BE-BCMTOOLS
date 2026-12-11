"""RA > Window exceptions and RA Branch > Window exceptions (BCM Admin, `ra.window.exception` /
`ra_branch.window.exception`), as SCCA's: open one building or branch for one reason outside the
assessment windows, until a date with no maximum.

- Annual review and Structural change exceptions name a building (branch). A New building
  exception may name one that is not registered yet, by its name.
- An Annual review exception ignores the window's due-by cut-off; a Structural change exception
  lets a building whose renewal is overdue take a Structural change.
- At most one active exception per building and reason. Revoking one ends it at once; RAs
  started under it keep their edit-until date until it passes.

Every change is in the audit log: ra.window_exception_granted, ra.window_exception_changed,
ra.window_exception_revoked (with the module).

The BCM Control Center adds SCCA's statuses Expiring (active, ends within 7 days), Used (an RA
was started under it) and Unused (ended, not revoked, no RA started), and lists the RAs started
under each exception.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from werkzeug.exceptions import Conflict, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaLocation, RaWindowException, User
from ...models.ra import FIRST_REASON, REASONS
from ...schemas.ra.window import RaExceptionCreate, RaExceptionUpdate
from ..admin import audit
from ..scca.workdays import local_today
from . import windows

STATUSES = ("active", "ended", "revoked", "all", "expiring", "used", "unused")
EXPIRING_DAYS = 7
# Open all year or not, an exception for it lifts the block on an overdue building.
OVERDUE_REASON = "structural_change"


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def get(kind: str, exception_id: int) -> RaWindowException:
    row = db.session.get(RaWindowException, exception_id)
    if row is None or row.kind != kind:
        raise NotFound("No such window exception.")
    return row


def listing(
    kind: str, status: str = "active", reason: str | None = None, q: str | None = None
) -> list:
    today = local_today()
    query = (
        db.select(RaWindowException)
        .outerjoin(RaLocation, RaWindowException.location_id == RaLocation.id)
        .where(RaWindowException.kind == kind)
    )
    if status == "active":
        query = query.where(
            RaWindowException.revoked_at.is_(None), RaWindowException.ends_on >= today
        )
    elif status == "ended":
        query = query.where(
            RaWindowException.revoked_at.is_(None), RaWindowException.ends_on < today
        )
    elif status == "revoked":
        query = query.where(RaWindowException.revoked_at.is_not(None))
    elif status == "expiring":
        query = query.where(
            RaWindowException.revoked_at.is_(None),
            RaWindowException.ends_on >= today,
            RaWindowException.ends_on <= today + timedelta(days=EXPIRING_DAYS),
        )
    elif status == "used":
        query = query.where(_started.exists())
    elif status == "unused":
        query = query.where(
            RaWindowException.revoked_at.is_(None),
            RaWindowException.ends_on < today,
            ~_started.exists(),
        )
    if reason:
        query = query.where(RaWindowException.reason == reason)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            db.or_(
                RaLocation.code.ilike(like),
                RaLocation.name.ilike(like),
                RaWindowException.location_name.ilike(like),
                RaWindowException.note.ilike(like),
            )
        )
    if status == "expiring":
        query = query.order_by(RaWindowException.ends_on, RaWindowException.id)
    else:
        query = query.order_by(RaWindowException.ends_on.desc(), RaWindowException.id.desc())
    return views(list(db.session.scalars(query.limit(500))), today)


# An RA was started under the exception (correlated with the exception row in the query).
_started = (
    db.select(RaAssessment.id)
    .where(RaAssessment.window_exception_id == RaWindowException.id)
    .correlate(RaWindowException)
)


def started_under(ids: list[int]) -> dict[int, list[dict]]:
    """The RAs started under each exception (id, ref. no., status), oldest first."""
    found: dict[int, list[dict]] = {}
    if not ids:
        return found
    rows = db.session.execute(
        db.select(
            RaAssessment.window_exception_id,
            RaAssessment.id,
            RaAssessment.ref_no,
            RaAssessment.status,
        )
        .where(RaAssessment.window_exception_id.in_(ids))
        .order_by(RaAssessment.id)
    ).all()
    for exception_id, rid, ref_no, status in rows:
        found.setdefault(exception_id, []).append({"id": rid, "ref_no": ref_no, "status": status})
    return found


def state(row: RaWindowException, used: bool, today: date) -> str:
    """revoked, active, expiring (active, ends within 7 days), used (ended after an RA was
    started under it) or unused (ended with none started)."""
    if row.revoked_at is not None:
        return "revoked"
    if row.ends_on >= today:
        return "expiring" if row.ends_on <= today + timedelta(days=EXPIRING_DAYS) else "active"
    return "used" if used else "unused"


def views(rows: list[RaWindowException], today: date | None = None) -> list[dict]:
    """exception_view of each row, with the RAs started under it and its state."""
    today = today or local_today()
    started = started_under([row.id for row in rows])
    items = []
    for row in rows:
        mine = started.get(row.id, [])
        view = windows.exception_view(row) or {}
        view["assessments"] = mine
        view["state"] = state(row, bool(mine), today)
        view["days_left"] = (row.ends_on - today).days
        items.append(view)
    return items


def reasons(kind: str) -> list[dict]:
    """The reasons an exception can be granted for: each Windows-only reason of the module, and
    Structural change (for an overdue building)."""
    return [
        {
            "code": code,
            "label": label,
            "availability": windows.WINDOWS if windows.limited(kind, code) else windows.ALL_YEAR,
        }
        for code, label in REASONS.items()
        if windows.limited(kind, code) or code == OVERDUE_REASON
    ]


def _detail(row: RaWindowException) -> dict:
    view = windows.exception_view(row) or {}
    keys = ("kind", "reason", "reason_label", "location_id", "location_code", "location_name")
    return {key: view.get(key) for key in keys} | {
        "ends_on": row.ends_on.isoformat(),
        "note": row.note,
    }


def grant(kind: str, data: RaExceptionCreate, actor: User | None) -> RaWindowException:
    noun = windows.noun(kind)
    errors: dict[str, str] = {}
    if data.reason not in {item["code"] for item in reasons(kind)}:
        errors["reason"] = "Pick a Windows-only reason or Structural change."
    if data.ends_on < local_today():
        errors["ends_on"] = "The end date is today or later."
    location = None
    name = data.location_name
    if data.location_id is not None:
        location = db.session.get(RaLocation, data.location_id)
        if location is None or location.deleted_at is not None or location.kind != kind:
            errors["location_id"] = f"No such {noun}."
            location = None
        elif not location.is_active:
            errors["location_id"] = f"This {noun} is inactive."
    elif data.reason != FIRST_REASON:
        errors["location_id"] = f"Pick the {noun}."
    elif not name:
        errors["location_name"] = f"Pick the {noun}, or enter the new one's name."
    if errors:
        raise ValidationFailed(errors)
    if location is None and name and _registered(kind, name):
        raise ValidationFailed(
            {"location_name": f"{name} is in the {noun} list. Pick it from the list."}
        )
    if windows.active_exception(
        kind,
        data.reason,
        location.id if location else None,
        location.name if location else name,
    ):
        raise Conflict(
            f"This {noun} already has an active exception for this reason. Change its end date"
            " instead."
        )
    row = RaWindowException(
        kind=kind,
        reason=data.reason,
        location=location,
        location_name=None if location else name,
        ends_on=data.ends_on,
        note=data.note,
        granted_by=actor,
        granted_at=now(),
    )
    db.session.add(row)
    db.session.flush()
    audit.record("ra.window_exception_granted", actor, target=row, detail=_detail(row))
    db.session.commit()
    return row


def _registered(kind: str, name: str) -> bool:
    return (
        db.session.scalar(
            db.select(RaLocation.id)
            .where(
                RaLocation.kind == kind,
                RaLocation.deleted_at.is_(None),
                db.func.lower(RaLocation.name) == " ".join(name.split()).lower(),
            )
            .limit(1)
        )
        is not None
    )


def update(row: RaWindowException, data: RaExceptionUpdate, actor: User | None):
    if row.revoked_at is not None:
        raise Conflict("This exception was revoked. Grant a new one.")
    if data.ends_on is not None and data.ends_on < local_today():
        raise ValidationFailed(
            {"ends_on": "The end date is today or later. Revoke the exception to end it now."}
        )
    changes = {}
    for field in ("ends_on", "note"):
        value = getattr(data, field)
        if value is not None and getattr(row, field) != value:
            before = getattr(row, field)
            changes[field] = {
                "from": before.isoformat() if field == "ends_on" else before,
                "to": value.isoformat() if field == "ends_on" else value,
            }
            setattr(row, field, value)
    if changes:
        row.updated_by = actor
        row.updated_at = now()
        audit.record(
            "ra.window_exception_changed",
            actor,
            target=row,
            detail=_detail(row) | {"changes": changes},
        )
    db.session.commit()
    return row


def revoke(row: RaWindowException, actor: User | None) -> RaWindowException:
    if row.revoked_at is not None:
        return row
    row.revoked_by = actor
    row.revoked_at = now()
    audit.record("ra.window_exception_revoked", actor, target=row, detail=_detail(row))
    db.session.commit()
    return row
