"""The users SPAPM's Sites app pulls from BCM Tools (`GET /api/integrations/sites/users`).

BCM Tools is the master of the user master; the Sites app keeps its own roles, passwords and
sign-in, and takes only the HR fields of each user from here. So this export carries the HR
fields and whether the user is active, never roles, permissions, password hashes, the auth
provider, tokens, lockouts or sign-in data.

Users are never deleted in BCM Tools, only deactivated: a deactivated user is sent with
`is_active` false (deactivating changes `updated_at`, so an incremental pull sees it).

The key (SITES_SYNC_KEY, as the buildings, services/ra/sites_export.py) is sent as
`X-Sites-Sync-Key`. The answer holds emails and phone numbers: HTTPS only.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ...extensions import db
from ...models import User

FORMAT = 1
PAGE_SIZE = 500
MAX_PAGE_SIZE = 2000
# The answer's field, and the User column it is read from.
FIELDS = {
    "id": "id",
    "email": "email",
    "name": "display_name",
    "nip": "employee_id",
    "phone": "mobile_phone",
    "directorate": "directorate",
    "sub_directorate": "sub_directorate",
    "org_group": "org_group",
    "division": "division",
    "department": "department",
    "job_name": "job_title",
    "org_level": "org_level",
    "city": "city",
    "province": "province",
    "supervisor_email": "supervisor_email",
    "is_active": "is_active",
    "updated_at": "updated_at",
}


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return f"{value.replace(microsecond=0).isoformat()}Z" if value else None


def export_user(user: User) -> dict:
    item: dict[str, object] = {}
    for name, column in FIELDS.items():
        value = getattr(user, column)
        item[name] = _iso(value) if isinstance(value, datetime) else value
    # Older rows have no separate email: the sign-in ID is the email address.
    item["email"] = (user.email or user.username or "").lower() or None
    item["is_active"] = bool(user.is_active)
    return item


def export(updated_since: datetime | None = None, cursor: int = 0, limit: int = PAGE_SIZE) -> dict:
    """The users changed since `updated_since` (every user without it), by id from `cursor`, one
    page at a time: `next_cursor` is the id to ask from next, null on the last page."""
    generated_at = now()
    query = db.select(User).where(User.id > cursor)
    if updated_since is not None:
        query = query.where(User.updated_at >= updated_since)
    rows = list(db.session.scalars(query.order_by(User.id).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "format": FORMAT,
        "generated_at": _iso(generated_at),
        "users": [export_user(row) for row in rows],
        "next_cursor": rows[-1].id if more and rows else None,
    }
