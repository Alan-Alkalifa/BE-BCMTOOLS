"""BIANCA > Window exceptions (BCM Admin, `bianca.window.exception`): open one Group for one
reason outside the assessment windows, until `ends_on` (with no maximum).

- Initial assessment (`new_group`) and Annual review (`annual_review`) exceptions target a
  registered organization Group `(directorate, sub_directorate, org_group)`.
- An Annual review exception ignores the window's `due_by` cut-off.
- At most one active exception per Group and reason. Revoking one ends it at once; unsubmitted
  drafts already started under it keep their `edit_until` until it passes.

Every change is in the audit log: `bianca.window_exception_granted`,
`bianca.window_exception_changed`, `bianca.window_exception_revoked`.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaWindowException, User
from ...models.bianca import BIA_WINDOW_REASONS
from ...schemas.bianca.window import BiancaExceptionCreate, BiancaExceptionUpdate
from ..admin import audit
from ..scca.workdays import local_today, now_utc
from . import config as bianca_config
from . import lookups, windows

STATUSES = ("active", "ended", "revoked", "all")


def _cfg():
    return bianca_config.load()


def get(exception_id: int) -> BiancaWindowException:
    row = db.session.get(BiancaWindowException, exception_id)
    if row is None:
        raise NotFound("No such window exception.")
    return row


def listing(status: str = "active", reason: str | None = None, q: str | None = None) -> list:
    today = local_today()
    query = db.select(BiancaWindowException)
    if status == "active":
        query = query.where(
            BiancaWindowException.revoked_at.is_(None), BiancaWindowException.ends_on >= today
        )
    elif status == "ended":
        query = query.where(
            BiancaWindowException.revoked_at.is_(None), BiancaWindowException.ends_on < today
        )
    elif status == "revoked":
        query = query.where(BiancaWindowException.revoked_at.is_not(None))
    if reason:
        query = query.where(BiancaWindowException.reason == reason)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            db.or_(
                BiancaWindowException.directorate.ilike(like),
                BiancaWindowException.sub_directorate.ilike(like),
                BiancaWindowException.org_group.ilike(like),
                BiancaWindowException.note.ilike(like),
            )
        )
    query = query.order_by(BiancaWindowException.ends_on.desc(), BiancaWindowException.id.desc())
    return [windows.exception_view(row) for row in db.session.scalars(query.limit(500))]


def reasons() -> list[dict]:
    """The reasons marked Windows only in the active BIA configuration."""
    cfg = _cfg()
    found = []
    for code, label in BIA_WINDOW_REASONS:
        if windows.windowed(cfg, code):
            found.append(
                {
                    "code": code,
                    "label": label,
                    "kind": "annual" if code == "annual_review" else "new",
                    "availability": windows.availability(cfg, code),
                }
            )
    return found


def _detail(row: BiancaWindowException) -> dict:
    return {
        "reason": row.reason,
        "directorate": row.directorate,
        "sub_directorate": row.sub_directorate,
        "org_group": row.org_group,
        "ends_on": row.ends_on.isoformat(),
        "note": row.note,
    }


def grant(data: BiancaExceptionCreate, actor: User | None) -> BiancaWindowException:
    errors: dict[str, str] = {}
    allowed = {item["code"]: item for item in reasons()}
    reason_meta = allowed.get(data.reason)
    if reason_meta is None:
        errors["reason"] = "Pick a reason marked Windows only in BIA configuration."
    if data.ends_on < local_today():
        errors["ends_on"] = "The end date is today or later."
    sub_dir = data.sub_directorate or ""
    if not lookups.org_exists(data.directorate, sub_dir, data.org_group):
        errors["org_group"] = "Pick a valid Directorate, Sub Directorate and Group from the list."
    if errors:
        raise ValidationFailed(errors)
    if windows.active_exception(data.reason, data.directorate, sub_dir, data.org_group):
        raise Conflict(
            "This Group already has an active exception for this reason. Change its end date"
            " instead."
        )
    row = BiancaWindowException(
        reason=data.reason,
        directorate=data.directorate,
        sub_directorate=sub_dir,
        org_group=data.org_group,
        ends_on=data.ends_on,
        note=data.note,
        granted_by=actor,
        granted_at=now_utc(),
    )
    db.session.add(row)
    db.session.flush()
    audit.record(
        "bianca.window_exception_granted",
        actor,
        target=row,
        detail=_detail(row) | {"reason_label": windows.REASON_LABELS.get(row.reason, row.reason)},
    )
    db.session.commit()
    return row


def update(
    row: BiancaWindowException, data: BiancaExceptionUpdate, actor: User | None
) -> BiancaWindowException:
    if row.revoked_at is not None:
        raise Conflict("This exception was revoked. Grant a new one.")
    errors: dict[str, str] = {}
    if data.ends_on is not None and data.ends_on < local_today():
        errors["ends_on"] = "The end date is today or later. Revoke the exception to end it now."
    if errors:
        raise ValidationFailed(errors)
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
        row.updated_at = now_utc()
        audit.record(
            "bianca.window_exception_changed",
            actor,
            target=row,
            detail=_detail(row) | {"changes": changes},
        )
    db.session.commit()
    return row


def revoke(row: BiancaWindowException, actor: User | None) -> BiancaWindowException:
    if row.revoked_at is not None:
        return row
    row.revoked_by = actor
    row.revoked_at = now_utc()
    audit.record("bianca.window_exception_revoked", actor, target=row, detail=_detail(row))
    db.session.commit()
    return row
