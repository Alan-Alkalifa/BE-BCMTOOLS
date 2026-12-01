"""BCP reminder, escalation and renewal-notice rules (Administration > BCP configuration >
Reminders and escalation), as BIANCA's (services/bianca/settings.py).

Live for every BCP, whatever its configuration version. Kept in `audit_events`
(`event='bcp.settings_updated'`), so no table or migration is needed and every change is in the
audit log. Monitoring's wait levels (Reminder due, Escalated) read the same numbers.
"""

from __future__ import annotations

import re

from flask import g, has_app_context

from ...errors import ValidationFailed
from ...extensions import db
from ...models import AuditEvent, User
from ..admin import audit

EVENT_CODE = "bcp.settings_updated"
# Linear: no two parts can match the same characters (labels exclude "."), so no backtracking.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$")
_EMAIL_MAX = 254
_CACHE = "bcp_reminder_settings"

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


def _load() -> dict:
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
            for key in FIELDS:
                if key in saved:
                    values[key] = saved[key]
    values["updated_at"] = (
        latest.created_at.isoformat() + "Z" if latest and latest.created_at else None
    )
    values["updated_by"] = (
        (latest.actor.display_name if latest.actor else latest.username) if latest else None
    )
    return values


def get() -> dict:
    """The active rules (the latest saved, or the defaults). Read once per request: Monitoring
    and the approval board ask for every row."""
    if has_app_context() and _CACHE in g:
        return dict(g.get(_CACHE))
    values = _load()
    if has_app_context():
        setattr(g, _CACHE, values)
    return dict(values)


def _forget() -> None:
    if has_app_context() and _CACHE in g:
        g.pop(_CACHE)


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
        cleaned = [e.strip().lower() for e in raw_emails if e.strip()]
        bad = [e for e in cleaned if len(e) > _EMAIL_MAX or not _EMAIL_RE.match(e)]
        if bad:
            errors["extra_escalation_emails"] = f"Invalid email address: {bad[0]}."
        else:
            out["extra_escalation_emails"] = cleaned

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
    audit.record(EVENT_CODE, actor, detail={"settings": cleaned, "changed": changed})
    db.session.commit()
    _forget()
    return get()
