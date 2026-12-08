"""SCCA assessment windows (PRD "SCCA assessment windows", 3 Dec 2026).

- **Availability**: each reason of the `assessment_reason` list is open all year (the default,
  also when the rule is missing) or only in windows (`attrs.availability = "windows"`).
- **Windows** belong to the published configuration version. A "Windows only" reason can be
  started from a window's start date to its end date. An Annual review also needs the
  application due by the window's cut-off (`due_by`; overdue counts).
- **Exceptions** (BCM Admin, `scca.window.exception`) open one application for one reason until a
  date: outside the windows, without the cut-off, or (System change) despite an overdue renewal.
- **Editing**: an SCCA started in a window can be changed and submitted until the window's end
  plus its grace days (`edit_until`), or under an exception until the exception's end. After
  that it is read-only, until a new window for its reason opens or BCM grants an exception.
- Approval is never limited, and BCM roles get no bypass.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func
from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    SccaAssessment,
    SccaAssessmentWindow,
    SccaFormulaVersion,
    SccaWindowException,
)
from .workdays import local_today

ALL_YEAR, WINDOWS = "all_year", "windows"


class WindowClosed(ValidationFailed):
    """A "Windows only" reason started outside an open window (422 `window_closed`)."""

    code = "window_closed"


@dataclass(frozen=True)
class Start:
    """What an SCCA starts under: a window or an exception, and its last day to change."""

    window: SccaAssessmentWindow | None = None
    exception: SccaWindowException | None = None
    edit_until: date | None = None


# --- reasons -------------------------------------------------------------------------------------


def availability(cfg, reason: str | None) -> str:
    value = cfg.attr("assessment_reason", reason, "availability") if reason else None
    return WINDOWS if value == WINDOWS else ALL_YEAR


def windowed(cfg, reason: str | None) -> bool:
    return availability(cfg, reason) == WINDOWS


def _kind(cfg, reason: str | None) -> str | None:
    from .scope import reason_kind

    return reason_kind(cfg, reason)


def _day(value: date | None) -> str:
    return value.strftime("%d %b %Y") if value else "—"


# --- windows ------------------------------------------------------------------------------------


def _live_version() -> SccaFormulaVersion | None:
    from .formula import active_version

    return active_version()


def _live_cfg():
    """The active version's configuration: it decides which reasons are Windows only, as its
    windows decide when (not the SCCA's own version, nor an unpublished draft)."""
    version = _live_version()
    if version is None:
        return None
    from . import config as scca_config

    return scca_config.for_version(version)


def limited(reason: str | None) -> bool:
    """Whether the active version makes the reason Windows only. A draft whose reason is no
    longer limited keeps no edit-until lock."""
    cfg = _live_cfg()
    return cfg is not None and windowed(cfg, reason)


def live_windows() -> list[SccaAssessmentWindow]:
    version = _live_version()
    return list(version.windows) if version is not None else []


def _shift(day: date, years: int) -> date:
    """The same day `years` later (29 Feb becomes 28 Feb). Past the last year Python can hold
    it stays on date.max (the API keeps window dates to 2000-2100; this guards older rows)."""
    year = day.year + years
    if year > date.max.year:
        return date.max
    try:
        return day.replace(year=year)
    except ValueError:
        return day.replace(year=year, day=28)


@dataclass(frozen=True)
class Occurrence:
    """One run of a window: the window itself, or for a yearly window its run in one year
    (dates and cut-off moved by whole years). Reads like a window everywhere."""

    window: SccaAssessmentWindow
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


def spans(window, first_year: int, last_year: int) -> list[tuple[date, date]]:
    """(start, end) of each run of a window (a row or a WindowIn) that starts from
    `first_year` to `last_year`; a one-off window has its own dates only."""
    if not getattr(window, "repeat_yearly", False):
        return [(window.starts_on, window.ends_on)]
    base = window.starts_on.year
    return [
        (_shift(window.starts_on, offset), _shift(window.ends_on, offset))
        for offset in range(max(0, first_year - base), last_year - base + 1)
    ]


def occurrences(window: SccaAssessmentWindow, around: date) -> list[Occurrence]:
    """The window's runs that can matter on `around`: the year before, that year and the
    next (or the window itself when it doesn't repeat)."""
    if not window.repeat_yearly:
        return [Occurrence(window, window.starts_on, window.ends_on, window.due_by)]
    found = []
    years = around.year - window.starts_on.year
    # The first run always counts (a window that starts in a later year is the next one).
    for offset in sorted({0} | {o for o in range(years - 1, years + 2) if o >= 0}):
        found.append(
            Occurrence(
                window,
                _shift(window.starts_on, offset),
                _shift(window.ends_on, offset),
                _shift(window.due_by, offset) if window.due_by else None,
            )
        )
    return found


def open_window(reason: str, today: date | None = None, windows=None) -> Occurrence | None:
    today = today or local_today()
    for window in windows if windows is not None else live_windows():
        if reason not in (window.reasons or []):
            continue
        for run in occurrences(window, today):
            if run.starts_on <= today <= run.ends_on:
                return run
    return None


def next_window(reason: str, today: date | None = None, windows=None) -> Occurrence | None:
    today = today or local_today()
    later = [
        run
        for window in (windows if windows is not None else live_windows())
        if reason in (window.reasons or [])
        for run in occurrences(window, today)
        if run.starts_on > today
    ]
    return min(later, key=lambda run: run.starts_on) if later else None


def grace_end(window) -> date:
    """A window's (or a run's) last day to change and submit a draft started in it."""
    try:
        return window.ends_on + timedelta(days=window.grace_days or 0)
    except OverflowError:  # an end date near 9999-12-31 (older rows; the API refuses them now)
        return date.max


def occurrence_of(assessment: SccaAssessment) -> Occurrence | None:
    """The run of its window the SCCA was started in (from its edit-until date)."""
    window = assessment.window
    if window is None:
        return None
    if not window.repeat_yearly or assessment.edit_until is None:
        return Occurrence(window, window.starts_on, window.ends_on, window.due_by)
    ends = assessment.edit_until - timedelta(days=window.grace_days or 0)
    for run in occurrences(window, ends):
        if run.ends_on == ends:
            return run
    return Occurrence(window, window.starts_on, window.ends_on, window.due_by)


def window_view(window) -> dict | None:
    if window is None:
        return None
    if isinstance(window, SccaAssessmentWindow):
        window = Occurrence(window, window.starts_on, window.ends_on, window.due_by)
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


# --- exceptions ---------------------------------------------------------------------------------


def _same_code(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return a.strip().casefold() == b.strip().casefold()


def active_exception(
    reason: str | None,
    application_id: int | None,
    application_code: str | None,
    today: date | None = None,
) -> SccaWindowException | None:
    """The exception that opens this application for this reason today: matched by the
    application, or for a new application not in the list yet, by its code."""
    if not reason:
        return None
    today = today or local_today()
    rows = db.session.scalars(
        db.select(SccaWindowException)
        .where(
            SccaWindowException.reason == reason,
            SccaWindowException.revoked_at.is_(None),
            SccaWindowException.ends_on >= today,
        )
        .order_by(SccaWindowException.ends_on.desc())
    ).all()
    for row in rows:
        if application_id is not None and row.application_id == application_id:
            return row
        if _same_code(row.application_code, application_code) and (
            row.application_id is None or application_id is None
        ):
            return row
    return None


def exception_application_ids(reason: str | None, today: date | None = None) -> set[int]:
    """Applications an active exception opens for this reason (the application picker)."""
    if not reason:
        return set()
    today = today or local_today()
    return set(
        db.session.scalars(
            db.select(SccaWindowException.application_id).where(
                SccaWindowException.reason == reason,
                SccaWindowException.revoked_at.is_(None),
                SccaWindowException.ends_on >= today,
                SccaWindowException.application_id.is_not(None),
            )
        )
    )


def exception_view(row: SccaWindowException | None) -> dict | None:
    if row is None:
        return None

    def iso(value):
        return value.isoformat() + "Z" if value else None

    return {
        "id": row.id,
        "reason": row.reason,
        "application_id": row.application_id,
        "application_code": row.application.application_code
        if row.application
        else row.application_code,
        "application_name": row.application.application_name
        if row.application
        else row.application_name,
        "ends_on": row.ends_on.isoformat(),
        "note": row.note,
        "granted_by": row.granted_by.name if row.granted_by else None,
        "granted_at": iso(row.granted_at),
        "updated_by": row.updated_by.name if row.updated_by else None,
        "updated_at": iso(row.updated_at),
        "revoked_by": row.revoked_by.name if row.revoked_by else None,
        "revoked_at": iso(row.revoked_at),
        "active": row.revoked_at is None and row.ends_on >= local_today(),
    }


# --- starting an SCCA ---------------------------------------------------------------------------


def _application_id(assessment: SccaAssessment) -> int | None:
    return assessment.application.id if assessment.application else assessment.application_id


def _due_date(application_id: int | None) -> date | None:
    """The renewal due date of the application's latest final SCCA."""
    if application_id is None:
        return None
    from .scope import app_states

    state = app_states([application_id]).get(application_id)
    return state.due_date if state else None


def closed_message(cfg, reason: str, today: date | None = None) -> str:
    label = cfg.label("assessment_reason", reason)
    upcoming = next_window(reason, today)
    if upcoming is not None:
        return (
            f"{label} can only be started in an assessment window. The next one opens on"
            f" {_day(upcoming.starts_on)} and closes on {_day(upcoming.ends_on)}."
        )
    return (
        f"{label} can only be started in an assessment window, and no window is planned. Ask"
        " BCM to open one, or for an exception for this application."
    )


def check_start(cfg, assessment: SccaAssessment, today: date | None = None) -> Start | None:
    """Whether the SCCA's reason may be started today, and what it starts under. None: the
    reason is open all year and no exception is used. Raises WindowClosed (422)."""
    reason = assessment.assessment_reason
    if not reason:
        return None
    # Availability is live: a draft on an older version follows today's rules too.
    cfg = _live_cfg() or cfg
    today = today or local_today()
    app_id = _application_id(assessment)
    exception = active_exception(reason, app_id, assessment.application_code, today)
    if not windowed(cfg, reason):
        # A System change exception only lifts the overdue block (scope.check_pick).
        return Start(exception=exception) if exception is not None else None
    if exception is not None:
        return Start(exception=exception, edit_until=exception.ends_on)
    window = open_window(reason, today)
    if window is None:
        raise WindowClosed({"assessment_reason": closed_message(cfg, reason, today)})
    if _kind(cfg, reason) == "annual" and window.due_by is not None and app_id is not None:
        due = _due_date(app_id)
        if due is None or due > window.due_by:
            raise WindowClosed(
                {
                    "application_id": (
                        f"This window covers applications due by {_day(window.due_by)}; this"
                        f" one is due on {_day(due)}. Ask BCM for an exception to review it now."
                    )
                }
            )
    return Start(window=window.window, edit_until=grace_end(window))


def start_problem(
    cfg,
    reason: str | None,
    application_id: int | None,
    application_code: str | None,
    due_date: date | None,
    today: date | None = None,
    windows=None,
) -> str | None:
    """Why the reason can't be started today for this application (the window or its
    cut-off), or None. The same rules as check_start, without an SCCA (Renewals' Generate)."""
    if not reason or not windowed(cfg, reason):
        return None
    today = today or local_today()
    if active_exception(reason, application_id, application_code, today) is not None:
        return None
    window = open_window(reason, today, windows)
    if window is None:
        return closed_message(cfg, reason, today)
    if _kind(cfg, reason) == "annual" and window.due_by is not None:
        if due_date is None or due_date > window.due_by:
            return f"Not due by {_day(window.due_by)}, the cut-off of the window {window.name}."
    return None


def stamp(assessment: SccaAssessment, start: Start | None) -> None:
    """Record what the SCCA started under (None: an all-year reason, no limit)."""
    assessment.window = start.window if start else None
    assessment.window_exception = start.exception if start else None
    assessment.edit_until = start.edit_until if start else None


# --- editing a draft ----------------------------------------------------------------------------


def _reopen(assessment: SccaAssessment, today: date) -> bool:
    """A draft past its edit-until date opens again when a new window for its reason is open,
    or BCM grants an exception for it: its edit-until date moves on."""
    reason = assessment.assessment_reason
    if not reason:
        return False
    exception = active_exception(
        reason, _application_id(assessment), assessment.application_code, today
    )
    if exception is not None:
        assessment.window_exception = exception
        assessment.edit_until = exception.ends_on
        return True
    run = open_window(reason, today)
    if run is not None:
        assessment.window = run.window
        assessment.edit_until = grace_end(run)
        return True
    return False


def is_closed(assessment: SccaAssessment, today: date | None = None) -> bool:
    """Whether the draft is read-only because its edit-until date has passed (and no new
    window or exception reopens it). Does not change the SCCA."""
    if assessment.status != "draft" or assessment.edit_until is None:
        return False
    today = today or local_today()
    if today <= assessment.edit_until:
        return False
    reason = assessment.assessment_reason
    if not limited(reason):
        return False
    if reason and (
        active_exception(reason, _application_id(assessment), assessment.application_code, today)
        or open_window(reason, today)
    ):
        return False
    return True


def ensure_editable(assessment: SccaAssessment, today: date | None = None) -> None:
    """Before a draft is changed or submitted (409 once its window and grace have passed)."""
    if assessment.status != "draft" or assessment.edit_until is None:
        return
    today = today or local_today()
    if (
        today <= assessment.edit_until
        or not limited(assessment.assessment_reason)
        or _reopen(assessment, today)
    ):
        return
    raise Conflict(
        f"This draft could be changed and submitted until {_day(assessment.edit_until)}, when"
        " its assessment window closed. It is read-only until the next window opens or BCM"
        " Admin grants an exception for this application."
    )


def state(assessment: SccaAssessment, today: date | None = None) -> dict | None:
    """The record's window block: what it started under, its edit-until date and phase
    (open, grace, closed). None for an SCCA with no limit."""
    if (
        assessment.edit_until is None
        and assessment.window_id is None
        and (assessment.exception_id is None)
    ):
        return None
    today = today or local_today()
    window, exception = occurrence_of(assessment), assessment.window_exception
    if (
        assessment.status != "draft"
        or assessment.edit_until is None
        or not limited(assessment.assessment_reason)
    ):
        phase = None
    elif is_closed(assessment, today):
        phase = "closed"
    elif (
        window is not None
        and assessment.edit_until == grace_end(window)
        and (today > window.ends_on)
    ):
        phase = "grace"
    else:
        phase = "open"
    return {
        "edit_until": assessment.edit_until.isoformat() if assessment.edit_until else None,
        "phase": phase,
        "window": window_view(window),
        "exception": exception_view(exception),
    }


# --- what is open today -------------------------------------------------------------------------


def current(cfg, today: date | None = None) -> dict:
    """Per reason of the live version: open all year, or its window today and the next one."""
    today = today or local_today()
    windows = live_windows()
    reasons = []
    for item in cfg.items("assessment_reason"):
        mode = availability(cfg, item.code)
        now = open_window(item.code, today, windows) if mode == WINDOWS else None
        reasons.append(
            {
                "code": item.code,
                "label": item.label,
                "availability": mode,
                "kind": _kind(cfg, item.code),
                "open": mode == ALL_YEAR or now is not None,
                "window": window_view(now),
                "next_window": window_view(next_window(item.code, today, windows))
                if mode == WINDOWS
                else None,
            }
        )
    return {"today": today.isoformat(), "reasons": reasons}


def _same_campaign(window: SccaAssessmentWindow):
    """The ids of this window in every configuration version (same key)."""
    return db.select(SccaAssessmentWindow.id).where(SccaAssessmentWindow.key == window.key)


def drafts_started_in(window) -> list[SccaAssessment]:
    """Open drafts started in the window (in any version); for a run of a yearly window, the
    ones started in that run."""
    run = window if isinstance(window, Occurrence) else None
    row = run.window if run is not None else window
    query = db.select(SccaAssessment).where(
        SccaAssessment.window_id.in_(_same_campaign(row)),
        SccaAssessment.status == "draft",
    )
    if run is not None and row.repeat_yearly:
        query = query.where(SccaAssessment.edit_until == grace_end(run))
    return list(db.session.scalars(query))


def count_started(window: SccaAssessmentWindow) -> int:
    return int(
        db.session.scalar(
            db.select(func.count(SccaAssessment.id)).where(
                SccaAssessment.window_id.in_(_same_campaign(window))
            )
        )
        or 0
    )


# --- rollout ------------------------------------------------------------------------------------


def transition(until: date, actor=None) -> dict:
    """Rollout: drafts of a Windows-only reason (in the active or the draft configuration
    version) that have no edit-until date can be changed and submitted until `until`. Drafts
    that already have one are left alone. Returns the reasons and the number of drafts.

    The date only locks a draft while the active version makes its reason Windows only: set
    from a draft version, it waits for that version to be published (and never locks if it is
    discarded)."""
    from ..admin import audit
    from . import config as scca_config
    from .formula import active_version, draft_version

    reasons: set[str] = set()
    for version in (active_version(), draft_version()):
        if version is None:
            continue
        cfg = scca_config.for_version(version)
        reasons |= {
            item.code for item in cfg.items("assessment_reason") if windowed(cfg, item.code)
        }
    if not reasons:
        return {"reasons": [], "drafts": 0}
    drafts = db.session.scalars(
        db.select(SccaAssessment).where(
            SccaAssessment.status == "draft",
            SccaAssessment.edit_until.is_(None),
            SccaAssessment.assessment_reason.in_(sorted(reasons)),
        )
    ).all()
    for draft in drafts:
        draft.edit_until = until
    audit.record(
        "scca.window_transition",
        actor,
        detail={"until": until.isoformat(), "reasons": sorted(reasons), "drafts": len(drafts)},
    )
    db.session.commit()
    return {"reasons": sorted(reasons), "drafts": len(drafts)}
