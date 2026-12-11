"""BIANCA assessment window emails, sent by `flask bianca run-reminders` for Annual review
windows (Initial assessment windows send none).

- **Open**: once per window run, to the coordinator/alternate/owner of each final BIA due by
  the window's `due_by` cut-off that does not have an open draft/approval yet.
- **Reminder**: on each configured `reminder_days` before the window closes, for those Groups
  not started yet and for unsubmitted drafts started in the window.

Recorded in `bianca_window_notices` (window key, kind, days_before, user_id) so each notice is
sent at most once per run.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from html import escape

from flask import current_app

from ...extensions import db
from ...models import BiancaAssessment, BiancaWindowNotice, User
from ..admin import mail
from ..scca.workdays import local_today
from . import config as bianca_config
from . import organization, renewal, windows


def _day(value) -> str:
    return value.strftime("%d %b %Y") if value else "—"


def _sent(window, kind: str, day: int) -> set[int]:
    return set(
        db.session.scalars(
            db.select(BiancaWindowNotice.user_id).where(
                BiancaWindowNotice.window_key == window.notice_key,
                BiancaWindowNotice.kind == kind,
                BiancaWindowNotice.days_before == day,
            )
        )
    )


def _record(window, kind: str, day: int, user: User, now: datetime) -> None:
    db.session.add(
        BiancaWindowNotice(
            window_key=window.notice_key, kind=kind, days_before=day, user_id=user.id, sent_at=now
        )
    )


def _owners_of(bia: BiancaAssessment) -> list[User]:
    """Active coordinator/creator/assigned Group owner users with emails."""
    seen: dict[int, User] = {}
    for candidate in (bia.coordinator_user, bia.created_by, organization.assigned_owner(bia)):
        if candidate is not None and candidate.is_active and candidate.email:
            seen[candidate.id] = candidate
    return list(seen.values())


def _due_by_user(window) -> tuple[dict[int, list], dict[int, User]]:
    cutoff = window.due_by or window.ends_on
    finals = db.session.scalars(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.status == "final")
        .order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc())
    ).all()
    latest_by_group: dict[tuple[str, str, str], BiancaAssessment] = {}
    for row in finals:
        key = (
            (row.directorate or "").strip().casefold(),
            (row.sub_directorate or "").strip().casefold(),
            (row.org_group or "").strip().casefold(),
        )
        if key[2] and key not in latest_by_group:
            latest_by_group[key] = row

    open_groups = {
        (
            (row.directorate or "").strip().casefold(),
            (row.sub_directorate or "").strip().casefold(),
            (row.org_group or "").strip().casefold(),
        )
        for row in db.session.scalars(
            db.select(BiancaAssessment).where(BiancaAssessment.status.in_(("draft", "in_approval")))
        ).all()
    }

    due: dict[int, list] = defaultdict(list)
    people: dict[int, User] = {}
    for key, final_bia in latest_by_group.items():
        if key in open_groups:
            continue
        r_due = renewal.due_date(final_bia)
        if r_due is None or r_due > cutoff:
            continue
        item = (final_bia.ref_no or "—", final_bia.org_group or "—", r_due)
        for user in _owners_of(final_bia):
            due[user.id].append(item)
            people[user.id] = user
    return due, people


def _send_open_email(user: User, window, label: str, groups: list) -> bool:
    if not user.email:
        return False
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    items_html = "".join(
        f"<li><b>{escape(grp)}</b> ({escape(ref)}) — due {_day(due_dt)}</li>"
        for ref, grp, due_dt in sorted(groups, key=lambda g: (g[2], g[1]))[:30]
    )
    body = (
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> is open from "
        f"{_day(window.starts_on)} to <b>{_day(window.ends_on)}</b>.</p>"
        f"<p>Please initiate and submit the annual BIA review for the Group(s) below due by "
        f"{_day(window.due_by or window.ends_on)}:</p><ul>{items_html}</ul>"
    )
    return bool(
        mail.send(
            [user.email],
            f"{label} window open: {window.name}",
            mail.layout(
                f"{label} window open: {window.name}",
                body,
                f"{base}/bianca/manage",
                "Open BIA Manage",
            ),
        )
    )


def _send_reminder_email(
    user: User, window, label: str, days_left: int, groups: list, drafts: list
) -> bool:
    if not user.email:
        return False
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    parts = [
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> closes on "
        f"<b>{_day(window.ends_on)}</b> (in {days_left} day{'s' if days_left != 1 else ''}).</p>"
    ]
    if groups:
        rows = "".join(
            f"<li><b>{escape(grp)}</b> ({escape(ref)}) — due {_day(due_dt)}</li>"
            for ref, grp, due_dt in sorted(groups, key=lambda g: (g[2], g[1]))[:30]
        )
        parts.append(f"<p>Not started yet:</p><ul>{rows}</ul>")
    if drafts:
        rows = "".join(
            f"<li>{escape(ref or '—')} · <b>{escape(grp or '—')}</b> — submit by {_day(until)}</li>"
            for ref, grp, until in drafts[:30]
        )
        parts.append(f"<p>Drafts waiting for submission:</p><ul>{rows}</ul>")
    return bool(
        mail.send(
            [user.email],
            f"{label} window closes in {days_left} days: {window.name}",
            mail.layout(
                f"{label} window reminder: {window.name}",
                "".join(parts),
                f"{base}/bianca/manage",
                "Open BIA Manage",
            ),
        )
    )


def run(now: datetime) -> int:
    """Send due BIANCA Annual review window emails; returns count sent."""
    version = bianca_config.active_version()
    if version is None:
        return 0
    cfg = bianca_config.Configuration(version.payload, version.id, version.code)
    annual = "annual_review"
    if not windows.windowed(cfg, annual):
        return 0
    label = windows.REASON_LABELS[annual]
    today = local_today(now)
    sent = 0
    runs = [
        run
        for row in version.windows
        if annual in (row.reasons or [])
        for run in windows.occurrences(row, today)
        if run.starts_on <= today <= run.ends_on
    ]
    for window in runs:
        days_left = (window.ends_on - today).days
        due, people = _due_by_user(window)
        applicable = [day for day in (window.reminder_days or []) if 0 < days_left <= day]
        reminder_day = min(applicable) if applicable else None
        opened = _sent(window, "open", 0)
        just_opened: set[int] = set()
        for user_id, user in list(people.items()):
            if user_id in opened:
                continue
            if _send_open_email(user, window, label, due[user_id]):
                sent += 1
            _record(window, "open", 0, user, now)
            just_opened.add(user_id)
        if reminder_day is None:
            continue
        drafts: dict[int, list] = defaultdict(list)
        for draft in windows.drafts_started_in(window):
            if draft.submitted_at is not None or draft.in_revision:
                continue
            entry = (draft.ref_no, draft.org_group, draft.edit_until)
            for person in _owners_of(draft):
                drafts[person.id].append(entry)
                people[person.id] = person
        reminded = _sent(window, "reminder", reminder_day)
        for user_id, user in people.items():
            if user_id in reminded:
                continue
            if user_id in just_opened:
                _record(window, "reminder", reminder_day, user, now)
                continue
            apps, mine = due.get(user_id, []), drafts.get(user_id, [])
            if not apps and not mine:
                continue
            if _send_reminder_email(user, window, label, days_left, apps, mine):
                sent += 1
            _record(window, "reminder", reminder_day, user, now)
    db.session.flush()
    return sent
