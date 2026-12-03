"""RA and RA Branch assessment window emails, sent by the reminder job (`flask ra
run-reminders`), as SCCA's, only for the Annual review windows (the other reasons send none).

- **Open**: once per window, to each user who can create RAs of the module and whose access
  scope has buildings (branches) due by the window's cut-off (BCM, who see every one, get
  none), with the list.
- **Reminder**: on each reminder day (days before the end), to those users for what isn't
  started yet, and to the assessor (the LIC) of each draft started in the window.

Each email is recorded as an `ra_window_notices` row (module, window key, kind, day, user), so
it goes out once, also after a new configuration version is published. A yearly window has a
key per year, so each year's run sends its own.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from ...extensions import db
from ...models import RaWindowNotice, User
from ...models.ra import KINDS, REASONS, RENEWAL_REASON
from ..admin import rbac
from ..assessment_windows import occurrences
from ..scca.workdays import local_today
from . import access, notifications, scope, signoff, windows
from .formula import active_version


def _sent(kind: str, window, notice: str, day: int) -> set[int]:
    return set(
        db.session.scalars(
            db.select(RaWindowNotice.user_id).where(
                RaWindowNotice.kind == kind,
                RaWindowNotice.window_key == window.notice_key,
                RaWindowNotice.notice == notice,
                RaWindowNotice.days_before == day,
            )
        )
    )


def _record(kind: str, window, notice: str, day: int, user: User, now: datetime) -> None:
    db.session.add(
        RaWindowNotice(
            kind=kind,
            window_key=window.notice_key,
            notice=notice,
            days_before=day,
            user_id=user.id,
            sent_at=now,
        )
    )


def _creators(kind: str) -> list[User]:
    """Active users who can create RAs of the module and are limited by an access scope (not
    BCM)."""
    bcm: set[int] = set()
    for level in ("monitor", "manage"):
        bcm |= set(db.session.scalars(rbac.users_with(access.code(kind, level))))
    users = db.session.scalars(
        db.select(User).where(
            User.id.in_(rbac.users_with(access.code(kind, "edit"))), User.is_active
        )
    ).all()
    return [user for user in users if user.id not in bcm and user.email]


def _due_by_user(kind: str, window, creators: list[User], today: date) -> dict[int, list]:
    """Per user: the buildings (branches) their scope opens for an Annual review, with a final
    RA, due by the cut-off and not started yet."""
    cutoff = window.due_by or window.ends_on
    due = [
        state
        for state in scope.location_states(kind=kind).values()
        if state.location.assessable
        and state.final is not None
        and state.open is None
        and state.due_date is not None
        and state.due_date <= cutoff
    ]
    if not due:
        return {}
    rules = scope.active_rules(today)
    found: dict[int, list] = {}
    for user in creators:
        mine = [rule for rule in rules if scope.applies_to(rule, user)]
        places = [
            (s.location.code, s.location.name, s.due_date)
            for s in due
            if any(scope.opens(rule, user, s, RENEWAL_REASON) for rule in mine)
        ]
        if places:
            found[user.id] = sorted(places, key=lambda p: (p[2], p[1] or ""))
    return found


def run(now: datetime) -> int:
    """Send the window emails of both modules due today; returns how many went out."""
    sent = sum(_run(kind, now) for kind in KINDS)
    db.session.flush()
    return sent


def _run(kind: str, now: datetime) -> int:
    version = active_version(kind)
    if version is None or not windows.windowed(version, RENEWAL_REASON):
        return 0
    label = REASONS[RENEWAL_REASON]
    today = local_today(now)
    runs = [
        run
        for row in version.windows
        if RENEWAL_REASON in (row.reasons or [])
        for run in occurrences(row, today)
        if run.starts_on <= today <= run.ends_on
    ]
    if not runs:
        return 0
    creators = _creators(kind)
    sent = 0
    for window in runs:
        days_left = (window.ends_on - today).days
        due = _due_by_user(kind, window, creators, today)
        users = {user.id: user for user in creators if user.id in due}
        applicable = [day for day in (window.reminder_days or []) if 0 < days_left <= day]
        reminder_day = min(applicable) if applicable else None
        opened = _sent(kind, window, "open", 0)
        just_opened: set[int] = set()
        for user_id, user in users.items():
            if user_id in opened:
                continue
            if notifications.window_open_notice(user, kind, window, label, due[user_id]):
                sent += 1
            _record(kind, window, "open", 0, user, now)
            just_opened.add(user_id)
        if reminder_day is None:
            continue
        drafts: dict[int, list] = defaultdict(list)
        people: dict[int, User] = dict(users)
        for draft in windows.drafts_started_in(kind, window):
            person = signoff.assessor_of(draft)
            if person is not None and person.is_active and person.email:
                drafts[person.id].append((draft.ref_no, draft.location.name, draft.edit_until))
                people[person.id] = person
        reminded = _sent(kind, window, "reminder", reminder_day)
        for user_id, user in people.items():
            if user_id in reminded:
                continue
            if user_id in just_opened:
                # The open email went out today: it stands for this reminder.
                _record(kind, window, "reminder", reminder_day, user, now)
                continue
            places, mine = due.get(user_id, []), drafts.get(user_id, [])
            if not places and not mine:
                continue
            if notifications.window_reminder_notice(
                user, kind, window, label, days_left, places, mine
            ):
                sent += 1
            _record(kind, window, "reminder", reminder_day, user, now)
        db.session.flush()
    return sent
