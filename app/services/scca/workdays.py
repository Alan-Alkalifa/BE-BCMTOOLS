"""Working days for the approval clock: Monday to Friday in WIB (UTC+7, no daylight saving).

Public holidays count as working days (no holiday calendar yet). Times in the database are
naive UTC, as everywhere in the app.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

LOCAL_OFFSET = timedelta(hours=7)  # WIB


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def local(moment: datetime) -> datetime:
    """A naive UTC time as WIB wall-clock time."""
    return moment + LOCAL_OFFSET


def local_today(now: datetime | None = None) -> date:
    return local(now or now_utc()).date()


def _weekdays_after(start: date, end: date) -> int:
    """Mon–Fri dates d with start < d <= end."""
    days = (end - start).days
    if days <= 0:
        return 0
    weeks, rest = divmod(days, 7)
    count = weeks * 5
    for offset in range(1, rest + 1):
        if (start + timedelta(days=weeks * 7 + offset)).weekday() < 5:
            count += 1
    return count


def working_days_between(start: datetime | None, end: datetime | None) -> int:
    """Whole working days from `start` to `end`: a step pending since Monday has waited 3
    working days on Thursday, and still 0 on the Saturday after a Friday start."""
    if start is None or end is None:
        return 0
    return _weekdays_after(local(start).date(), local(end).date())


def in_window(now: datetime, start_hour: int, end_hour: int) -> bool:
    """True on a weekday between `start_hour` and `end_hour` WIB."""
    moment = local(now)
    return moment.weekday() < 5 and start_hour <= moment.hour < end_hour
