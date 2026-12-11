"""BIANCA reminder, escalation and renewal-notice rules.

Persisted in the existing `audit_events` table (`event='bianca.settings_updated'`) so no
additional database table or migration is required, while keeping a full audit trail of every
change.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import AuditEvent, User
from ..admin import audit

EVENT_CODE = "bianca.settings_updated"


def _is_valid_email(value: str) -> bool:
    if not value or any(ch.isspace() for ch in value):
        return False
    if value.count("@") != 1:
        return False
    local, domain = value.split("@", 1)
    if not local or "." not in domain:
        return False
    host, tld = domain.rsplit(".", 1)
    return bool(host and tld)


DEFAULTS: dict = {
    "reminders_enabled": True,
    "reminder_after_days": 3,
    "reminder_every_days": 2,
    "escalate_after_days": 7,
    "escalate_to_supervisor": True,
    "extra_escalation_emails": [],
    "renewal_notice_days": [90, 30, 7],
    "overdue_repeat_days": 30,
    "window_start_hour": 8,
    "window_end_hour": 17,
}

FIELDS = tuple(DEFAULTS.keys())


def get() -> dict:
    """Return the active BIANCA reminder settings (latest saved event, or defaults)."""
    latest = db.session.scalars(
        db.select(AuditEvent)
        .where(AuditEvent.event == EVENT_CODE)
        .order_by(AuditEvent.id.desc())
        .limit(1)
    ).first()
    values = dict(DEFAULTS)
    if latest and isinstance(latest.detail, dict):
        saved = latest.detail.get("settings")
        if isinstance(saved, dict):
            for k in FIELDS:
                if k in saved:
                    values[k] = saved[k]
    values["updated_at"] = (
        latest.created_at.isoformat() + "Z" if latest and latest.created_at else None
    )
    values["updated_by"] = (
        (latest.actor.display_name if latest.actor else latest.username) if latest else None
    )
    return values


def _validate(data: dict) -> dict:
    errors: dict[str, str] = {}
    out = dict(DEFAULTS)

    out["reminders_enabled"] = bool(data.get("reminders_enabled", True))
    out["escalate_to_supervisor"] = bool(data.get("escalate_to_supervisor", True))

    for key, low, high, label in (
        ("reminder_after_days", 1, 60, "First reminder"),
        ("reminder_every_days", 1, 30, "Repeat interval"),
        ("escalate_after_days", 1, 90, "Escalation day"),
        ("overdue_repeat_days", 1, 365, "Overdue repeat"),
        ("window_start_hour", 0, 23, "Window start hour"),
        ("window_end_hour", 1, 24, "Window end hour"),
    ):
        val = data.get(key, DEFAULTS[key])
        if not isinstance(val, int) or isinstance(val, bool) or val < low or val > high:
            errors[key] = f"{label} must be a whole number between {low} and {high}."
        else:
            out[key] = val

    if (
        "reminder_after_days" not in errors
        and "escalate_after_days" not in errors
        and out["escalate_after_days"] < out["reminder_after_days"]
    ):
        errors["escalate_after_days"] = "Escalate on or after the first reminder."

    if (
        "window_start_hour" not in errors
        and "window_end_hour" not in errors
        and out["window_end_hour"] <= out["window_start_hour"]
    ):
        errors["window_end_hour"] = "End the window after it starts."

    raw_emails = data.get("extra_escalation_emails", [])
    if not isinstance(raw_emails, list) or not all(isinstance(e, str) for e in raw_emails):
        errors["extra_escalation_emails"] = "Give a list of email addresses."
    else:
        cleaned_emails = [e.strip().lower() for e in raw_emails if e.strip()]
        bad = [e for e in cleaned_emails if not _is_valid_email(e)]
        if bad:
            errors["extra_escalation_emails"] = f"Invalid email address: {bad[0]}."
        else:
            out["extra_escalation_emails"] = cleaned_emails

    raw_days = data.get("renewal_notice_days", DEFAULTS["renewal_notice_days"])
    if (
        not isinstance(raw_days, list)
        or not raw_days
        or any(not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 365 for d in raw_days)
    ):
        errors["renewal_notice_days"] = "Whole numbers of days from 0 to 365, separated by commas."
    else:
        out["renewal_notice_days"] = sorted(set(raw_days), reverse=True)

    if errors:
        raise ValidationFailed(errors)
    return out


def save(data: dict, actor: User | None) -> dict:
    before = get()
    cleaned = _validate(data)
    changed = {
        key: {"from": before[key], "to": cleaned[key]}
        for key in FIELDS
        if before[key] != cleaned[key]
    }
    audit.record(
        EVENT_CODE,
        actor,
        detail={"settings": cleaned, "changed": changed},
    )
    db.session.commit()
    return get()
