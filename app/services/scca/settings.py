"""SCCA reminder, escalation and renewal-notice rules (one row in `scca_settings`)."""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaSettings, User
from ..admin import audit

FIELDS = (
    "reminders_enabled",
    "reminder_after_days",
    "reminder_every_days",
    "escalate_after_days",
    "extra_escalation_emails",
    "escalate_to_supervisor",
    "renewal_notice_days",
    "overdue_repeat_days",
    "window_start_hour",
    "window_end_hour",
)


def get() -> SccaSettings:
    row = db.session.scalars(db.select(SccaSettings).order_by(SccaSettings.id)).first()
    if row is None:
        row = SccaSettings(extra_escalation_emails=[], renewal_notice_days=[90, 30, 7])
        db.session.add(row)
        db.session.flush()
    return row


def view(row: SccaSettings) -> dict:
    return {
        **{field: getattr(row, field) for field in FIELDS},
        "updated_at": row.updated_at.isoformat() + "Z" if row.updated_at else None,
        "updated_by": row.updated_by.name if row.updated_by else None,
    }


def save(data: dict, actor: User | None) -> SccaSettings:
    if data["escalate_after_days"] < data["reminder_after_days"]:
        raise ValidationFailed({"escalate_after_days": "Escalate on or after the first reminder."})
    if data["window_end_hour"] <= data["window_start_hour"]:
        raise ValidationFailed({"window_end_hour": "End the window after it starts."})
    row = get()
    before = view(row)
    for field in FIELDS:
        setattr(row, field, data[field])
    row.updated_by_id = actor.id if actor else None
    db.session.flush()
    after = view(row)
    changed = {
        key: {"from": before[key], "to": after[key]} for key in FIELDS if before[key] != after[key]
    }
    if changed:
        audit.record("scca.settings_updated", actor, target=row, detail={"changed": changed})
    return row
