"""One BIA a Group a period (MoM 8 Dec), the period set by the BIA assessment windows (MoM 14
Dec, windows.py).

A Group (its Directorate, Sub Directorate and Group) has at most one BIA a period, whatever its
status: a draft, one in approval or a final one. Another is refused where a BIA is made (the
web, Upload Excel, a renewal), where a draft moves to another Group, and on Submit.

A BIA's period:
- started in an assessment window (its reason is "Windows only" in BIA configuration): that run
  of the window, e.g. "Annual review 2026" (a yearly window has a run each year);
- started under a window exception: the latest run of a window for its reason that had started
  by then (the exception lets the Group catch up with it); the calendar year when there is none;
- otherwise (a reason open all year, or a BIA from before the windows): the calendar year it was
  made in.

Two BIAs of a Group clash when their periods share a day, so a BIA from before the windows (its
calendar year) still counts against a window run of the same year.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment
from ..assessment_windows import Occurrence, fmt, occurrences, run_of
from ..scca.workdays import local_today

STATUS_WORDS = {"draft": "a draft", "in_approval": "in approval", "final": "final"}


@dataclass(frozen=True)
class Period:
    """`key`: the same for the BIAs of one period; `starts_on` to `ends_on`, both inclusive."""

    key: str
    label: str
    starts_on: date
    ends_on: date
    window: str | None = None  # the window run's name, None for a calendar year

    def overlaps(self, other: Period) -> bool:
        return self.starts_on <= other.ends_on and other.starts_on <= self.ends_on

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "starts_on": self.starts_on.isoformat(),
            "ends_on": self.ends_on.isoformat(),
            "window": self.window,
        }


def year(day: date) -> Period:
    """The calendar year of `day`."""
    return Period(f"year:{day.year}", str(day.year), date(day.year, 1, 1), date(day.year, 12, 31))


def of_run(run: Occurrence) -> Period:
    return Period(
        f"window:{run.key}:{run.starts_on.isoformat()}",
        f"{run.name} ({fmt(run.starts_on)} - {fmt(run.ends_on)})",
        run.starts_on,
        run.ends_on,
        run.name,
    )


def today() -> date:
    """Today, on the windows' clock (windows.py)."""
    from . import windows

    return windows.local_today()


def day_of(bia: BiancaAssessment) -> date:
    """The day the BIA was made (today for a new one)."""
    made = bia.created_at
    return made.date() if isinstance(made, datetime) else local_today()


def latest_run(reason: str | None, day: date) -> Occurrence | None:
    """The latest run of a window for `reason` that had started by `day`."""
    from .windows import live_windows

    if not reason:
        return None
    started = [
        run
        for window in live_windows()
        if reason in (window.reasons or [])
        for run in occurrences(window, day)
        if run.starts_on <= day
    ]
    return max(started, key=lambda run: run.starts_on) if started else None


def of(bia: BiancaAssessment) -> Period:
    """The BIA's period (see the module)."""
    if bia.window is not None:
        return of_run(run_of(bia.window, bia.edit_until))
    if bia.exception_id is not None or bia.window_exception is not None:
        from .windows import _reason_of

        run = latest_run(_reason_of(bia), day_of(bia))
        if run is not None:
            return of_run(run)
    return year(day_of(bia))


def label(bia: BiancaAssessment) -> str:
    return of(bia).label


def upcoming(
    org: tuple[str | None, str | None, str | None], day: date, *, is_renewal: bool = False
) -> Period | None:
    """The period a BIA the Group starts on `day` would have; None when its window is closed
    (starting is refused then, windows.check_start)."""
    from . import windows

    reason = windows.infer_reason(*org, is_renewal=is_renewal)
    cfg = windows._live_cfg()
    if cfg is None or not windows.windowed(cfg, reason):
        return year(day)
    if windows.active_exception(reason, *org, day) is not None:
        run = latest_run(reason, day)
        return of_run(run) if run is not None else year(day)
    run = windows.open_window(reason, day)
    return of_run(run) if run is not None else None


def other_bia(
    org: tuple[str | None, str | None, str | None], period: Period, exclude_id: int | None = None
) -> BiancaAssessment | None:
    """Another BIA of the Group `org` (directorate, sub directorate, group) in `period`."""
    query = db.select(BiancaAssessment).where(
        *(
            column.is_(None) if value is None else column == value
            for column, value in zip(
                (
                    BiancaAssessment.directorate,
                    BiancaAssessment.sub_directorate,
                    BiancaAssessment.org_group,
                ),
                org,
                strict=True,
            )
        ),
        BiancaAssessment.status != "cancelled",
    )
    if exclude_id is not None:
        query = query.where(BiancaAssessment.id != exclude_id)
    with db.session.no_autoflush:
        for row in db.session.scalars(query.order_by(BiancaAssessment.id)):
            if of(row).overlaps(period):
                return row
    return None


def problem(
    org: tuple[str | None, str | None, str | None],
    period: Period | None,
    exclude_id: int | None = None,
) -> str | None:
    """Why the Group can't have a BIA in `period` (it has another), None when it can."""
    if period is None:
        return None
    other = other_bia(org, period, exclude_id)
    if other is None:
        return None
    group = org[2] or "This Group"
    ref = other.ref_no or f"BIA #{other.id}"
    status = STATUS_WORDS.get(other.status, other.status)
    if other.status == "draft":
        advice = "Continue that draft, or delete it to start a new one."
    elif period.window is None:
        advice = f"The next one can be made from {period.starts_on.year + 1}."
    else:
        advice = "The next one can be made in the next assessment window."
    return f"{group} already has a BIA for {period.label}: {ref} ({status}). {advice}"


def check(bia: BiancaAssessment) -> None:
    """Refuse `bia` when its Group has another BIA in its period."""
    if bia.renewal_of_id is not None and bia.assessment_reason == "org_change":
        return
    org = (bia.directorate, bia.sub_directorate, bia.org_group)
    if message := problem(org, of(bia), bia.id):
        raise ValidationFailed({"org_group": message})
