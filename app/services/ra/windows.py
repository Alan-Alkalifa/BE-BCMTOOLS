"""RA and RA Branch assessment windows, as SCCA's (services/scca/windows.py). The date rules are
shared (services/assessment_windows.py).

- **Availability**: each reason for assessment of a module is open all year (the default) or only
  in windows (RaFormulaVersion.availability).
- **Windows** belong to the module's published configuration version. A "Windows only" reason
  can be started from a window's start date to its end date. An Annual review also needs the
  building or branch due by the window's cut-off (`due_by`; overdue counts).
- **Exceptions** (BCM Admin, `ra.window.exception` / `ra_branch.window.exception`) open one
  building or branch for one reason until a date: outside the windows, without the cut-off, or
  (Structural change) despite an overdue renewal.
- **Editing**: an RA started in a window can be changed and submitted until the window's end
  plus its grace days (`edit_until`), or under an exception until the exception's end. After
  that it is read-only, until a new window for its reason opens or BCM grants an exception.
- Sign-off (approve, return, on behalf) is never limited, and BCM roles get no bypass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func
from werkzeug.exceptions import Conflict

from ...extensions import db
from ...models import RaAssessment, RaAssessmentWindow, RaLocation, RaWindowException
from ...models.ra import KINDS, REASONS, RENEWAL_REASON
from .. import assessment_windows as rules
from ..assessment_windows import (
    ALL_YEAR,
    WINDOWS,
    Occurrence,
    WindowClosed,
    grace_end,
    window_view,
)
from ..scca.workdays import local_today
from .formula import active_version

__all__ = ["ALL_YEAR", "WINDOWS", "Occurrence", "WindowClosed", "grace_end", "window_view"]


@dataclass(frozen=True)
class Start:
    """What an RA starts under: a window or an exception, and its last day to change."""

    window: RaAssessmentWindow | None = None
    exception: RaWindowException | None = None
    edit_until: date | None = None


def noun(kind: str) -> str:
    return "branch" if kind == "branch" else "building"


# --- reasons and windows --------------------------------------------------------------------


def availability(version, reason: str | None) -> str:
    rule = (version.availability or {}) if version is not None else {}
    return WINDOWS if reason and rule.get(reason) == WINDOWS else ALL_YEAR


def windowed(version, reason: str | None) -> bool:
    return availability(version, reason) == WINDOWS


def limited(kind: str, reason: str | None) -> bool:
    """Whether the module's active version makes the reason Windows only. It decides, not the
    RA's own version nor an unpublished draft."""
    return windowed(active_version(kind), reason)


def live_windows(kind: str) -> list[RaAssessmentWindow]:
    version = active_version(kind)
    return list(version.windows) if version is not None else []


def open_window(kind: str, reason: str, today: date | None = None, windows=None):
    today = today or local_today()
    return rules.open_run(reason, today, windows if windows is not None else live_windows(kind))


def next_window(kind: str, reason: str, today: date | None = None, windows=None):
    today = today or local_today()
    return rules.next_run(reason, today, windows if windows is not None else live_windows(kind))


def occurrence_of(assessment: RaAssessment) -> Occurrence | None:
    """The run of its window the RA was started in (from its edit-until date)."""
    window = assessment.window
    return None if window is None else rules.run_of(window, assessment.edit_until)


# --- exceptions -----------------------------------------------------------------------------


def _same_name(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def active_exception(
    kind: str,
    reason: str | None,
    location_id: int | None,
    location_name: str | None = None,
    today: date | None = None,
) -> RaWindowException | None:
    """The exception that opens this building or branch for this reason today: matched by the
    building, or for a new building named in the exception, by its name."""
    if not reason:
        return None
    today = today or local_today()
    rows = db.session.scalars(
        db.select(RaWindowException)
        .where(
            RaWindowException.kind == kind,
            RaWindowException.reason == reason,
            RaWindowException.revoked_at.is_(None),
            RaWindowException.ends_on >= today,
        )
        .order_by(RaWindowException.ends_on.desc())
    ).all()
    for row in rows:
        if row.location_id is not None:
            if row.location_id == location_id:
                return row
        elif _same_name(row.location_name, location_name):
            return row
    return None


def exception_view(row: RaWindowException | None) -> dict | None:
    if row is None:
        return None

    def iso(value):
        return value.isoformat() + "Z" if value else None

    def name(user):
        return (user.display_name or user.email) if user else None

    location = row.location
    return {
        "id": row.id,
        "kind": row.kind,
        "reason": row.reason,
        "reason_label": REASONS.get(row.reason, row.reason),
        "location_id": row.location_id,
        "location_code": location.code if location else None,
        "location_name": location.name if location else row.location_name,
        "ends_on": row.ends_on.isoformat(),
        "note": row.note,
        "granted_by": name(row.granted_by),
        "granted_at": iso(row.granted_at),
        "updated_by": name(row.updated_by),
        "updated_at": iso(row.updated_at),
        "revoked_by": name(row.revoked_by),
        "revoked_at": iso(row.revoked_at),
        "active": row.revoked_at is None and row.ends_on >= local_today(),
    }


def exception_location_ids(kind: str, reason: str, today: date | None = None) -> set[int]:
    """The buildings with an active exception for the reason."""
    today = today or local_today()
    return set(
        db.session.scalars(
            db.select(RaWindowException.location_id).where(
                RaWindowException.kind == kind,
                RaWindowException.reason == reason,
                RaWindowException.location_id.is_not(None),
                RaWindowException.revoked_at.is_(None),
                RaWindowException.ends_on >= today,
            )
        )
    )


# --- starting an RA -------------------------------------------------------------------------


def _due_date(location_id: int | None) -> date | None:
    """The renewal due date of the building's latest final RA."""
    if location_id is None:
        return None
    from .scope import location_states

    state = location_states([location_id]).get(location_id)
    return state.due_date if state else None


def closed_message(kind: str, reason: str, today: date | None = None) -> str:
    return rules.closed_message(
        REASONS.get(reason, reason), next_window(kind, reason, today), noun(kind)
    )


def _beyond(window, due: date | None) -> str:
    return (
        f"This window covers renewals due by {rules.fmt(window.due_by)}; this one is due on"
        f" {rules.fmt(due)}. Ask BCM for an exception to review it now."
    )


def check_start(
    kind: str,
    reason: str | None,
    location: RaLocation | None = None,
    name: str | None = None,
    today: date | None = None,
) -> Start | None:
    """Whether an RA with this reason may be started today for this building or branch, and
    what it starts under. `name`: of a building not registered yet (an exception can name it).
    None: the reason is open all year and no exception is used. Raises WindowClosed (422)."""
    if not reason:
        return None
    today = today or local_today()
    location_id = location.id if location is not None else None
    name = location.name if location is not None else name
    exception = active_exception(kind, reason, location_id, name, today)
    if not limited(kind, reason):
        # A Structural change exception only lifts the overdue block (scope.reason_problem).
        return Start(exception=exception) if exception is not None else None
    if exception is not None:
        return Start(exception=exception, edit_until=exception.ends_on)
    window = open_window(kind, reason, today)
    if window is None:
        raise WindowClosed({"reason": closed_message(kind, reason, today)})
    if reason == RENEWAL_REASON and window.due_by is not None and location_id is not None:
        due = _due_date(location_id)
        if due is None or due > window.due_by:
            raise WindowClosed({"location_id": _beyond(window, due)})
    return Start(window=window.window, edit_until=grace_end(window))


def start_problem(
    kind: str,
    reason: str | None,
    location_id: int | None,
    location_name: str | None,
    due_date: date | None,
    today: date | None = None,
    windows=None,
) -> str | None:
    """Why the reason can't be started today for this building or branch (the window or its
    cut-off), or None. The same rules as check_start, for lists (Renewals' Generate)."""
    if not reason or not limited(kind, reason):
        return None
    today = today or local_today()
    if active_exception(kind, reason, location_id, location_name, today) is not None:
        return None
    window = open_window(kind, reason, today, windows)
    if window is None:
        return closed_message(kind, reason, today)
    if reason == RENEWAL_REASON and window.due_by is not None:
        if due_date is None or due_date > window.due_by:
            cut_off = rules.fmt(window.due_by)
            return f"Not due by {cut_off}, the cut-off of the window {window.name}."
    return None


def stamp(assessment: RaAssessment, start: Start | None) -> None:
    """Record what the RA started under (None: an all-year reason, no limit)."""
    assessment.window = start.window if start else None
    assessment.window_exception = start.exception if start else None
    assessment.edit_until = start.edit_until if start else None


# --- editing a draft ------------------------------------------------------------------------


def _exception_for(assessment: RaAssessment, kind: str, today: date):
    location = assessment.location
    return active_exception(
        kind,
        assessment.reason,
        assessment.location_id,
        location.name if location else None,
        today,
    )


def _reopen(assessment: RaAssessment, kind: str, today: date) -> bool:
    """A draft past its edit-until date opens again when a new window for its reason is open,
    or BCM grants an exception for it: its edit-until date moves on."""
    if not assessment.reason:
        return False
    exception = _exception_for(assessment, kind, today)
    if exception is not None:
        assessment.window_exception = exception
        assessment.edit_until = exception.ends_on
        return True
    run = open_window(kind, assessment.reason, today)
    if run is not None:
        assessment.window = run.window
        assessment.edit_until = grace_end(run)
        return True
    return False


def is_closed(assessment: RaAssessment, today: date | None = None) -> bool:
    """Whether the draft is read-only because its edit-until date has passed (and no new
    window or exception reopens it). Does not change the RA."""
    if assessment.status != "draft" or assessment.edit_until is None:
        return False
    today = today or local_today()
    if today <= assessment.edit_until:
        return False
    kind = assessment.formula_version.kind
    reason = assessment.reason
    if not limited(kind, reason):
        return False
    if reason and (
        _exception_for(assessment, kind, today) or open_window(kind, reason, today) is not None
    ):
        return False
    return True


def read_only_message(assessment: RaAssessment) -> str:
    kind = assessment.formula_version.kind
    return (
        f"This draft could be changed and submitted until {rules.fmt(assessment.edit_until)},"
        " when its assessment window closed. It is read-only until the next window opens or BCM"
        f" Admin grants an exception for this {noun(kind)}."
    )


def ensure_editable(assessment: RaAssessment, today: date | None = None) -> None:
    """Before a draft is changed or submitted (409 once its window and grace have passed)."""
    if assessment.status != "draft" or assessment.edit_until is None:
        return
    today = today or local_today()
    kind = assessment.formula_version.kind
    if (
        today <= assessment.edit_until
        or not limited(kind, assessment.reason)
        or _reopen(assessment, kind, today)
    ):
        return
    raise Conflict(read_only_message(assessment))


def state(assessment: RaAssessment, today: date | None = None) -> dict | None:
    """The record's window block: what it started under, its edit-until date and phase (open,
    grace, closed), and why it is read-only when closed. None for an RA with no limit."""
    if (
        assessment.edit_until is None
        and assessment.window_id is None
        and assessment.window_exception_id is None
    ):
        return None
    today = today or local_today()
    window, exception = occurrence_of(assessment), assessment.window_exception
    if (
        assessment.status != "draft"
        or assessment.edit_until is None
        or not limited(assessment.formula_version.kind, assessment.reason)
    ):
        phase = None
    elif is_closed(assessment, today):
        phase = "closed"
    elif (
        window is not None and assessment.edit_until == grace_end(window) and today > window.ends_on
    ):
        phase = "grace"
    else:
        phase = "open"
    return {
        "edit_until": assessment.edit_until.isoformat() if assessment.edit_until else None,
        "phase": phase,
        "message": read_only_message(assessment) if phase == "closed" else None,
        "window": window_view(window),
        "exception": exception_view(exception),
    }


# --- what is open today ---------------------------------------------------------------------


def reason_state(kind: str, reason: str, today: date | None = None, windows=None) -> dict:
    today = today or local_today()
    windows = windows if windows is not None else live_windows(kind)
    mode = availability(active_version(kind), reason)
    now = open_window(kind, reason, today, windows) if mode == WINDOWS else None
    return {
        "code": reason,
        "label": REASONS[reason],
        "availability": mode,
        "open": mode == ALL_YEAR or now is not None,
        "window": window_view(now),
        "next_window": window_view(next_window(kind, reason, today, windows))
        if mode == WINDOWS
        else None,
    }


def current(kind: str, today: date | None = None) -> dict:
    """Per reason of the module: open all year, or its window today and the next one."""
    today = today or local_today()
    windows = live_windows(kind)
    return {
        "today": today.isoformat(),
        "kind": kind,
        "reasons": [reason_state(kind, reason, today, windows) for reason in REASONS],
    }


def period_view(kind: str, today: date | None = None) -> dict:
    """Deprecated GET /api/ra/assessment-period, for a frontend from before the windows: it
    disables the `limited_reasons` while `open` is False, so those are the Windows-only
    reasons that have no open window today."""
    today = today or local_today()
    states = [reason_state(kind, reason, today) for reason in REASONS]
    windowed_states = [row for row in states if row["availability"] == WINDOWS]
    closed = [row for row in windowed_states if not row["open"]]
    open_ends = [row["window"]["ends_on"] for row in windowed_states if row["window"]]
    upcoming = sorted(
        (row["next_window"] for row in windowed_states if row["next_window"]),
        key=lambda window: window["starts_on"],
    )
    ahead = next((row["next_window"] for row in closed if row["next_window"]), None)
    spans = {
        (window["starts_on"], window["ends_on"])
        for row in windowed_states
        for window in (row["window"], row["next_window"])
        if window
    }
    until = min(open_ends) if open_ends and not closed else None
    opens = ahead["starts_on"] if ahead else None
    words = " and ".join(row["label"] for row in (closed or windowed_states))
    line = message = note = None
    if closed:
        when = f"It opens on {rules.fmt(date.fromisoformat(opens))}." if opens else None
        message = f"{words} can't be started now. {when or 'No next window is planned yet.'}"
        line = message
        note = f"Opens on {rules.fmt(date.fromisoformat(opens))}" if opens else "Not open yet"
    elif until:
        line = f"{words}: the window is open until {rules.fmt(date.fromisoformat(until))}."
    return {
        "kind": kind,
        "limited": bool(windowed_states),
        "open": not closed,
        "until": until,
        "next_opens": opens or (upcoming[0]["starts_on"] if upcoming else None),
        "next_until": (ahead or (upcoming[0] if upcoming else {})).get("ends_on"),
        "upcoming": [{"start": start, "end": end} for start, end in sorted(spans)[:3]],
        "line": line,
        "message": message,
        "reason_note": note,
        "limited_reasons": [row["code"] for row in (closed or windowed_states)],
    }


# --- campaigns ------------------------------------------------------------------------------


def _same_campaign(window):
    """The ids of this window in every configuration version (same key)."""
    return db.select(RaAssessmentWindow.id).where(RaAssessmentWindow.key == window.key)


def drafts_started_in(kind: str, window) -> list[RaAssessment]:
    """Open drafts of the module started in the window (in any version); for a run of a yearly
    window, the ones started in that run."""
    run = window if isinstance(window, Occurrence) else None
    row = run.window if run is not None else window
    query = (
        db.select(RaAssessment)
        .join(RaLocation, RaAssessment.location_id == RaLocation.id)
        .where(
            RaLocation.kind == kind,
            RaAssessment.window_id.in_(_same_campaign(row)),
            RaAssessment.status == "draft",
        )
    )
    if run is not None and row.repeat_yearly:
        query = query.where(RaAssessment.edit_until == grace_end(run))
    return list(db.session.scalars(query))


def count_started(window) -> int:
    return int(
        db.session.scalar(
            db.select(func.count(RaAssessment.id)).where(
                RaAssessment.window_id.in_(_same_campaign(window))
            )
        )
        or 0
    )


# --- rollout --------------------------------------------------------------------------------


def transition(until: date, actor=None) -> dict:
    """Rollout: drafts of a Windows-only reason (in a module's active or draft version) that
    have no edit-until date can be changed and submitted until `until`. Drafts that already
    have one are left alone. Returns the reasons per module and the number of drafts.

    The date only locks a draft while the active version makes its reason Windows only: set
    from a draft version, it waits for that version to be published (and never locks if it is
    discarded)."""
    from ..admin import audit
    from .admin_config import draft_version

    found: dict[str, list[str]] = {}
    total = 0
    for kind in KINDS:
        reasons = sorted(
            {
                reason
                for version in (active_version(kind), draft_version(kind))
                for reason in REASONS
                if windowed(version, reason)
            }
        )
        if not reasons:
            continue
        found[kind] = reasons
        drafts = db.session.scalars(
            db.select(RaAssessment)
            .join(RaLocation, RaAssessment.location_id == RaLocation.id)
            .where(
                RaLocation.kind == kind,
                RaAssessment.status == "draft",
                RaAssessment.edit_until.is_(None),
                RaAssessment.reason.in_(reasons),
            )
        ).all()
        for draft in drafts:
            draft.edit_until = until
        total += len(drafts)
    if found:
        audit.record(
            "ra.window_transition",
            actor,
            detail={"until": until.isoformat(), "reasons": found, "drafts": total},
        )
        db.session.commit()
    return {"reasons": found, "drafts": total}
