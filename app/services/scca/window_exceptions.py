"""SCCA > Window exceptions (BCM Admin, `scca.window.exception`): open one application for one
reason outside the assessment windows, until a date with no maximum.

- Annual review and System change exceptions name an application of the application list. A
  New application exception may name one that is not in the list yet, by code and name.
- An Annual review exception ignores the window's due-by cut-off; a System change exception
  lets an overdue application take a System change.
- At most one active exception per application and reason. Revoking one ends it at once; SCCAs
  started under it keep their edit-until date until it passes.

Every change is in the audit log: scca.window_exception_granted, scca.window_exception_changed,
scca.window_exception_revoked.

The BCM Control Center (PRD 10 Dec 2026) adds the statuses Expiring (active, ends within 7
days), Used (an SCCA was started under it) and Unused (ended, not revoked, no SCCA started),
and lists the SCCAs started under each exception.
"""

from __future__ import annotations

from datetime import date, timedelta

from werkzeug.exceptions import Conflict, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import Application, SccaAssessment, SccaWindowException, User
from ...schemas.scca.window import ExceptionCreate, ExceptionUpdate
from ..admin import audit
from . import config as scca_config
from . import scope, windows
from .formula import active_version
from .workdays import local_today, now_utc

STATUSES = ("active", "ended", "revoked", "all", "expiring", "used", "unused")
EXPIRING_DAYS = 7


def _cfg():
    version = active_version()
    if version is None:
        raise Conflict("There is no active SCCA configuration version.")
    return scca_config.for_version(version)


def get(exception_id: int) -> SccaWindowException:
    row = db.session.get(SccaWindowException, exception_id)
    if row is None:
        raise NotFound("No such window exception.")
    return row


def listing(status: str = "active", reason: str | None = None, q: str | None = None) -> list:
    today = local_today()
    query = db.select(SccaWindowException).outerjoin(
        Application, SccaWindowException.application_id == Application.id
    )
    if status == "active":
        query = query.where(
            SccaWindowException.revoked_at.is_(None), SccaWindowException.ends_on >= today
        )
    elif status == "ended":
        query = query.where(
            SccaWindowException.revoked_at.is_(None), SccaWindowException.ends_on < today
        )
    elif status == "revoked":
        query = query.where(SccaWindowException.revoked_at.is_not(None))
    elif status == "expiring":
        query = query.where(
            SccaWindowException.revoked_at.is_(None),
            SccaWindowException.ends_on >= today,
            SccaWindowException.ends_on <= today + timedelta(days=EXPIRING_DAYS),
        )
    elif status == "used":
        query = query.where(_started.exists())
    elif status == "unused":
        query = query.where(
            SccaWindowException.revoked_at.is_(None),
            SccaWindowException.ends_on < today,
            ~_started.exists(),
        )
    if reason:
        query = query.where(SccaWindowException.reason == reason)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(
            db.or_(
                Application.application_code.ilike(like),
                Application.application_name.ilike(like),
                SccaWindowException.application_code.ilike(like),
                SccaWindowException.application_name.ilike(like),
                SccaWindowException.note.ilike(like),
            )
        )
    if status == "expiring":
        query = query.order_by(SccaWindowException.ends_on, SccaWindowException.id)
    else:
        query = query.order_by(SccaWindowException.ends_on.desc(), SccaWindowException.id.desc())
    rows = list(db.session.scalars(query.limit(500)))
    return views(rows, today)


# An SCCA was started under the exception (correlated with the exception row in the query).
_started = (
    db.select(SccaAssessment.id)
    .where(SccaAssessment.exception_id == SccaWindowException.id)
    .correlate(SccaWindowException)
)


def started_under(ids: list[int]) -> dict[int, list[dict]]:
    """The SCCAs started under each exception (id, ref. no., status), oldest first."""
    found: dict[int, list[dict]] = {}
    if not ids:
        return found
    rows = db.session.execute(
        db.select(
            SccaAssessment.exception_id,
            SccaAssessment.id,
            SccaAssessment.ref_no,
            SccaAssessment.status,
        )
        .where(SccaAssessment.exception_id.in_(ids))
        .order_by(SccaAssessment.id)
    ).all()
    for exception_id, sid, ref_no, status in rows:
        found.setdefault(exception_id, []).append({"id": sid, "ref_no": ref_no, "status": status})
    return found


def state(row: SccaWindowException, used: bool, today: date) -> str:
    """revoked, active, expiring (active, ends within 7 days), used (ended after an SCCA was
    started under it) or unused (ended with none started)."""
    if row.revoked_at is not None:
        return "revoked"
    if row.ends_on >= today:
        return "expiring" if row.ends_on <= today + timedelta(days=EXPIRING_DAYS) else "active"
    return "used" if used else "unused"


def views(rows: list[SccaWindowException], today: date | None = None) -> list[dict]:
    """exception_view of each row, with the SCCAs started under it and its state."""
    today = today or local_today()
    sccas = started_under([row.id for row in rows])
    items = []
    for row in rows:
        mine = sccas.get(row.id, [])
        view = windows.exception_view(row) or {}
        view["sccas"] = mine
        view["state"] = state(row, bool(mine), today)
        view["days_left"] = (row.ends_on - today).days
        items.append(view)
    return items


def reasons() -> list[dict]:
    """The reasons an exception can be granted for: each Windows-only reason, and the System
    change kind (for an overdue application)."""
    cfg = _cfg()
    found = []
    for item in cfg.items("assessment_reason"):
        kind = scope.reason_kind(cfg, item.code)
        if windows.windowed(cfg, item.code) or kind == "change":
            found.append(
                {
                    "code": item.code,
                    "label": item.label,
                    "kind": kind,
                    "availability": windows.availability(cfg, item.code),
                }
            )
    return found


def _detail(row: SccaWindowException) -> dict:
    view = windows.exception_view(row) or {}
    return {
        key: view.get(key)
        for key in ("reason", "application_id", "application_code", "application_name")
    } | {"ends_on": row.ends_on.isoformat(), "note": row.note}


def grant(data: ExceptionCreate, actor: User | None) -> SccaWindowException:
    cfg = _cfg()
    errors: dict[str, str] = {}
    allowed = {item["code"]: item for item in reasons()}
    reason = allowed.get(data.reason)
    if reason is None:
        errors["reason"] = "Pick a Windows-only reason or System change."
    if data.ends_on < local_today():
        errors["ends_on"] = "The end date is today or later."
    application = None
    code, name = data.application_code, data.application_name
    if data.application_id is not None:
        application = db.session.get(Application, data.application_id)
        if application is None:
            errors["application_id"] = "No such application."
    elif reason is not None and reason["kind"] != "new":
        errors["application_id"] = "Pick the application."
    elif not code or not name:
        errors["application_code"] = "Pick the application, or enter its code and name."
    if errors:
        raise ValidationFailed(errors)
    if application is not None:
        code, name = application.application_code, application.application_name
        if not application.is_active and reason and reason["kind"] != "new":
            raise ValidationFailed({"application_id": "This application is inactive."})
    elif code and db.session.scalar(
        db.select(Application.id).where(db.func.lower(Application.application_code) == code.lower())
    ):
        raise ValidationFailed(
            {"application_code": f"{code} is in the application list. Pick it from the list."}
        )
    if windows.active_exception(data.reason, application.id if application else None, code):
        raise Conflict(
            "This application already has an active exception for this reason. Change its end"
            " date instead."
        )
    row = SccaWindowException(
        reason=data.reason,
        application=application,
        application_code=None if application else code,
        application_name=None if application else name,
        ends_on=data.ends_on,
        note=data.note,
        granted_by=actor,
        granted_at=now_utc(),
    )
    db.session.add(row)
    db.session.flush()
    audit.record(
        "scca.window_exception_granted",
        actor,
        target=row,
        detail=_detail(row) | {"reason_label": cfg.label("assessment_reason", row.reason)},
    )
    db.session.commit()
    return row


def update(row: SccaWindowException, data: ExceptionUpdate, actor: User | None):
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
            "scca.window_exception_changed",
            actor,
            target=row,
            detail=_detail(row) | {"changes": changes},
        )
    db.session.commit()
    return row


def revoke(
    row: SccaWindowException, actor: User | None, note: str | None = None
) -> SccaWindowException:
    """End the exception now. `note` (why), when given, goes to the audit log."""
    if row.revoked_at is not None:
        return row
    row.revoked_by = actor
    row.revoked_at = now_utc()
    detail = _detail(row) | ({"revoke_note": note} if note else {})
    audit.record("scca.window_exception_revoked", actor, target=row, detail=detail)
    db.session.commit()
    return row
