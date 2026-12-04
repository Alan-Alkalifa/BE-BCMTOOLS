"""Assessment window emails, sent by the reminder job (`flask scca run-reminders`), only for
the Annual review windows (a New application window sends none).

- **Open**: once per window, to each user who can create SCCAs and whose access scope opens
  applications due by the window's cut-off (BCM, who see every application, get none).
- **Reminder**: on each reminder day (days before the end), to those users for the
  applications they have not started, and to the assessor and contributor of each draft
  started in the window.

Each email is recorded as an `scca_window_notices` row (window key, kind, day, user), so it
goes out once, also after a new configuration version is published. A yearly window has a key
per year, so each year's run sends its own.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from ...extensions import db
from ...models import SccaWindowNotice, User
from ..admin import rbac
from . import config as scca_config
from . import notifications, scope, windows
from .formula import active_version
from .workdays import local_today


def _sent(window, kind: str, day: int) -> set[int]:
    return set(
        db.session.scalars(
            db.select(SccaWindowNotice.user_id).where(
                SccaWindowNotice.window_key == window.notice_key,
                SccaWindowNotice.kind == kind,
                SccaWindowNotice.days_before == day,
            )
        )
    )


def _record(window, kind: str, day: int, user: User, now: datetime) -> None:
    db.session.add(
        SccaWindowNotice(
            window_key=window.notice_key, kind=kind, days_before=day, user_id=user.id, sent_at=now
        )
    )


def _creators() -> list[User]:
    """Active users who can create SCCAs and are limited by an access scope (not BCM)."""
    bcm = set()
    for code in scope.BCM_PERMISSIONS:
        bcm |= set(db.session.scalars(rbac.users_with(code)))
    users = db.session.scalars(
        db.select(User).where(User.id.in_(rbac.users_with("scca.create")), User.is_active)
    ).all()
    return [user for user in users if user.id not in bcm and user.email]


def _due_by_user(window, annual: str, today) -> dict[int, list]:
    """Per user: the applications their scope opens for an Annual review, final, active, due
    by the cut-off and not started yet."""
    cutoff = window.due_by or window.ends_on
    due = [
        state
        for state in scope.app_states().values()
        if state.application.is_active
        and state.final_id is not None
        and state.due_date is not None
        and state.due_date <= cutoff
        and state.open_id is None
    ]
    if not due:
        return {}
    rules = scope.active_rules(today)
    found: dict[int, list] = {}
    for user in _creators():
        mine = [rule for rule in rules if scope.applies_to(rule, user)]
        apps = [
            (s.application.application_code, s.application.application_name, s.due_date)
            for s in due
            if any(scope.opens(rule, user, s, annual) for rule in mine)
        ]
        if apps:
            found[user.id] = sorted(apps, key=lambda a: (a[2], a[0] or ""))
    return found


def run(now: datetime) -> int:
    """Send the window emails due today; returns how many went out."""
    version = active_version()
    if version is None:
        return 0
    cfg = scca_config.for_version(version)
    annual = next((i.code for i in cfg.items("assessment_reason") if i.attrs.get("renewal")), None)
    if not annual or not windows.windowed(cfg, annual):
        return 0
    label = cfg.label("assessment_reason", annual)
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
        due = _due_by_user(window, annual, today)
        users = {user.id: user for user in _creators() if user.id in due}
        applicable = [day for day in (window.reminder_days or []) if 0 < days_left <= day]
        reminder_day = min(applicable) if applicable else None
        opened = _sent(window, "open", 0)
        just_opened: set[int] = set()
        for user_id, user in users.items():
            if user_id in opened:
                continue
            if notifications.window_open_notice(user, window, label, due[user_id]):
                sent += 1
            _record(window, "open", 0, user, now)
            just_opened.add(user_id)
        if reminder_day is None:
            continue
        drafts: dict[int, list] = defaultdict(list)
        people: dict[int, User] = dict(users)
        for draft in windows.drafts_started_in(window):
            row = (draft.ref_no, draft.application_name, draft.edit_until)
            for person in {draft.created_by, draft.contributor} - {None}:
                if person.is_active and person.email:
                    drafts[person.id].append(row)
                    people[person.id] = person
        reminded = _sent(window, "reminder", reminder_day)
        for user_id, user in people.items():
            if user_id in reminded:
                continue
            if user_id in just_opened:
                # The open email went out today: it stands for this reminder.
                _record(window, "reminder", reminder_day, user, now)
                continue
            apps, mine = due.get(user_id, []), drafts.get(user_id, [])
            if not apps and not mine:
                continue
            if notifications.window_reminder_notice(user, window, label, days_left, apps, mine):
                sent += 1
            _record(window, "reminder", reminder_day, user, now)
    db.session.flush()
    return sent
