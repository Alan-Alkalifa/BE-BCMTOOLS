"""One BIA a Group a period (MoM 8 Dec).

A Group (its Directorate, Sub Directorate and Group) has at most one BIA a period, whatever its
status: a draft, one in approval or a final one. Another is refused where a BIA is made (the
web, Upload Excel, a renewal), where a draft moves to another Group, and on Submit.

The period is the calendar year the BIA was made in, until the BIA assessment windows set it:
`period_of` is the one place to change then.
"""

from __future__ import annotations

from datetime import date, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment
from ..scca.workdays import local_today

STATUS_WORDS = {"draft": "a draft", "in_approval": "in approval", "final": "final"}


def period_of(day: date) -> tuple[date, date]:
    """The period `day` is in: its first day and the first day after it."""
    return date(day.year, 1, 1), date(day.year + 1, 1, 1)


def today() -> date:
    return local_today()


def label(day: date) -> str:
    return str(period_of(day)[0].year)


def day_of(bia: BiancaAssessment) -> date:
    """The day that puts `bia` in its period: the day it was made (today for a new one)."""
    made = bia.created_at
    return made.date() if isinstance(made, datetime) else local_today()


def other_bia(
    org: tuple[str | None, str | None, str | None], day: date, exclude_id: int | None = None
) -> BiancaAssessment | None:
    """Another BIA of the Group `org` (directorate, sub directorate, group) in `day`'s period."""
    start, end = period_of(day)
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
        BiancaAssessment.created_at >= datetime.combine(start, datetime.min.time()),
        BiancaAssessment.created_at < datetime.combine(end, datetime.min.time()),
    )
    if exclude_id is not None:
        query = query.where(BiancaAssessment.id != exclude_id)
    with db.session.no_autoflush:
        return db.session.scalar(query.order_by(BiancaAssessment.id).limit(1))


def problem(
    org: tuple[str | None, str | None, str | None], day: date, exclude_id: int | None = None
) -> str | None:
    """Why the Group can't have this BIA (it has another this period), None when it can."""
    other = other_bia(org, day, exclude_id)
    if other is None:
        return None
    group = org[2] or "This Group"
    ref = other.ref_no or f"BIA #{other.id}"
    status = STATUS_WORDS.get(other.status, other.status)
    advice = (
        "Continue that draft, or delete it to start a new one."
        if other.status == "draft"
        else f"The next one can be made from {int(label(day)) + 1}."
    )
    return f"{group} already has a BIA for {label(day)}: {ref} ({status}). {advice}"


def check(bia: BiancaAssessment) -> None:
    """Refuse `bia` when its Group has another BIA in its period."""
    org = (bia.directorate, bia.sub_directorate, bia.org_group)
    if message := problem(org, day_of(bia), bia.id):
        raise ValidationFailed({"org_group": message})
