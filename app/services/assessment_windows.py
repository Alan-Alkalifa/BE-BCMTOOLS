"""The date rules of assessment windows, shared by SCCA (services/scca/windows.py) and RA
(services/ra/windows.py): a window's runs (a yearly window runs every year on the same days),
which run is open or comes next, its grace days, what the API shows of it and the checks of a
list of windows.

A window here is any object with `id`, `key`, `name`, `reasons`, `starts_on`, `ends_on`,
`grace_days`, `reminder_days`, `due_by` and `repeat_yearly` (a model row or a request body).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ..errors import ValidationFailed

ALL_YEAR, WINDOWS = "all_year", "windows"


class WindowClosed(ValidationFailed):
    """A "Windows only" reason started outside an open window (422 `window_closed`)."""

    code = "window_closed"


def fmt(value: date | None) -> str:
    return value.strftime("%d %b %Y") if value else "—"


def shift(day: date, years: int) -> date:
    """The same day `years` later (29 Feb becomes 28 Feb). The last year a date can have
    stays the last."""
    year = min(day.year + years, date.max.year)
    try:
        return day.replace(year=year)
    except ValueError:
        return day.replace(year=year, day=28)


@dataclass(frozen=True)
class Occurrence:
    """One run of a window: the window itself, or for a yearly window its run in one year
    (dates and cut-off moved by whole years). Reads like a window everywhere."""

    window: Any
    starts_on: date
    ends_on: date
    due_by: date | None

    @property
    def id(self) -> int:
        return self.window.id

    @property
    def key(self) -> str:
        return self.window.key

    @property
    def name(self) -> str:
        if self.window.repeat_yearly:
            return f"{self.window.name} {self.starts_on.year}"
        return self.window.name

    @property
    def reasons(self) -> list[str]:
        return list(self.window.reasons or [])

    @property
    def grace_days(self) -> int:
        return self.window.grace_days or 0

    @property
    def reminder_days(self) -> list[int]:
        return list(self.window.reminder_days or [])

    @property
    def repeat_yearly(self) -> bool:
        return bool(self.window.repeat_yearly)

    @property
    def notice_key(self) -> str:
        """The window emails' key: the window's, or for a yearly window one per year (so each
        year's open email and reminders go out once)."""
        if not self.window.repeat_yearly:
            return self.window.key
        return hashlib.md5(  # noqa: S324 (a key, not security)
            f"{self.window.key}:{self.starts_on.year}".encode()
        ).hexdigest()


def own_run(window) -> Occurrence:
    """The window's own dates, as a run."""
    return Occurrence(window, window.starts_on, window.ends_on, window.due_by)


def spans(window, first_year: int, last_year: int) -> list[tuple[date, date]]:
    """(start, end) of each run of a window that starts from `first_year` to `last_year`; a
    one-off window has its own dates only."""
    if not getattr(window, "repeat_yearly", False):
        return [(window.starts_on, window.ends_on)]
    base = window.starts_on.year
    return [
        (shift(window.starts_on, offset), shift(window.ends_on, offset))
        for offset in range(max(0, first_year - base), last_year - base + 1)
    ]


def occurrences(window, around: date) -> list[Occurrence]:
    """The window's runs that can matter on `around`: the year before, that year and the
    next (or the window itself when it doesn't repeat)."""
    if not window.repeat_yearly:
        return [own_run(window)]
    found = []
    years = around.year - window.starts_on.year
    # The first run always counts (a window that starts in a later year is the next one).
    for offset in sorted({0} | {o for o in range(years - 1, years + 2) if o >= 0}):
        found.append(
            Occurrence(
                window,
                shift(window.starts_on, offset),
                shift(window.ends_on, offset),
                shift(window.due_by, offset) if window.due_by else None,
            )
        )
    return found


def open_run(reason: str, today: date, windows: Iterable) -> Occurrence | None:
    """The run open for the reason on `today`."""
    for window in windows:
        if reason not in (window.reasons or []):
            continue
        for run in occurrences(window, today):
            if run.starts_on <= today <= run.ends_on:
                return run
    return None


def next_run(reason: str, today: date, windows: Iterable) -> Occurrence | None:
    """The reason's next run that starts after `today`."""
    later = [
        run
        for window in windows
        if reason in (window.reasons or [])
        for run in occurrences(window, today)
        if run.starts_on > today
    ]
    return min(later, key=lambda run: run.starts_on) if later else None


def grace_end(window) -> date:
    """A window's (or a run's) last day to change and submit a draft started in it."""
    try:
        return window.ends_on + timedelta(days=window.grace_days or 0)
    except OverflowError:
        return date.max


def run_of(window, edit_until: date | None) -> Occurrence:
    """The run of a window a draft was started in, from the draft's edit-until date."""
    if not window.repeat_yearly or edit_until is None:
        return own_run(window)
    ends = edit_until - timedelta(days=window.grace_days or 0)
    for run in occurrences(window, ends):
        if run.ends_on == ends:
            return run
    return own_run(window)


def window_view(window) -> dict | None:
    """A window or a run as the API shows it."""
    if window is None:
        return None
    if not isinstance(window, Occurrence):
        window = own_run(window)
    return {
        "id": window.id,
        "key": window.key,
        "name": window.name,
        "reasons": list(window.reasons or []),
        "starts_on": window.starts_on.isoformat(),
        "ends_on": window.ends_on.isoformat(),
        "grace_days": window.grace_days or 0,
        "grace_ends_on": grace_end(window).isoformat(),
        "reminder_days": list(window.reminder_days or []),
        "due_by": window.due_by.isoformat() if window.due_by else None,
        "repeat_yearly": window.repeat_yearly,
    }


def closed_message(label: str, upcoming: Occurrence | None, ask_for: str) -> str:
    """Why a "Windows only" reason can't be started: when the next window opens, or that none
    is planned."""
    if upcoming is not None:
        return (
            f"{label} can only be started in an assessment window. The next one opens on"
            f" {fmt(upcoming.starts_on)} and closes on {fmt(upcoming.ends_on)}."
        )
    return (
        f"{label} can only be started in an assessment window, and no window is planned. Ask"
        f" BCM to open one, or for an exception for this {ask_for}."
    )


def window_errors(windows, reasons: dict[str, str], annual: str | None) -> dict[str, str]:
    """Checks of a list of windows: known reasons, dates, cut-off, names, and no two windows of
    the same reason on the same day (a yearly window counted in every year it runs)."""
    errors: dict[str, str] = {}
    names = [w.name.strip().casefold() for w in windows]
    years = [w.starts_on.year for w in windows] + [w.ends_on.year for w in windows]
    first, last = (min(years), max(years) + 1) if years else (0, 0)
    for index, window in enumerate(windows):
        prefix = f"windows.{index}"
        unknown = [code for code in window.reasons if code not in reasons]
        if unknown:
            errors[f"{prefix}.reasons"] = "Unknown reasons: " + ", ".join(unknown) + "."
        if len(set(window.reasons)) != len(window.reasons):
            errors[f"{prefix}.reasons"] = "Each reason once."
        if window.ends_on < window.starts_on:
            errors[f"{prefix}.ends_on"] = "The end date is on or after the start date."
        elif getattr(window, "repeat_yearly", False) and (
            (window.ends_on - window.starts_on).days >= 365
        ):
            errors[f"{prefix}.ends_on"] = "A window that repeats every year is shorter than a year."
        if names.count(names[index]) > 1:
            errors[f"{prefix}.name"] = "Each window name once."
        if any(day < 1 or day > 365 for day in window.reminder_days or []):
            errors[f"{prefix}.reminder_days"] = "Days before the end: 1 to 365."
        if annual and annual in window.reasons and window.due_by is None:
            errors[f"{prefix}.due_by"] = "An Annual review window needs the due-by cut-off."
        mine = spans(window, first, last)
        for other_index in range(index):
            other = windows[other_index]
            shared = [code for code in window.reasons if code in other.reasons]
            if shared and any(
                start <= other_end and other_start <= end
                for start, end in mine
                for other_start, other_end in spans(other, first, last)
            ):
                labels = ", ".join(reasons.get(code, code) for code in shared)
                errors[f"{prefix}.starts_on"] = (
                    f"Overlaps {other.name} for {labels}. Windows of the same reason can't overlap."
                )
    return errors
