"""Helpers shared by the assessment modules (RA now; SCCA can move to these later)."""

import calendar
from collections import Counter
from datetime import date

from ..errors import ValidationFailed
from ..extensions import db


def reject_duplicates(field: str, keys: list[str]) -> None:
    duplicates = sorted(str(key) for key, count in Counter(keys).items() if count > 1)
    if duplicates:
        raise ValidationFailed({field: f"Duplicate entries: {', '.join(duplicates)}."})


def add_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:  # 29 February
        return value.replace(year=value.year + years, day=28)


def add_months(value: date, months: int) -> date:
    month = value.month - 1 + months
    year, month = value.year + month // 12, month % 12 + 1
    return value.replace(
        year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1])
    )


def next_ref_no(column, prefix: str) -> str:
    """The next `<prefix>NNNN` reference, e.g. RA-2026-0001, for a unique string column."""
    latest = db.session.scalar(
        db.select(column).where(column.like(f"{prefix}%")).order_by(column.desc()).limit(1)
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


def blank(text: str | None) -> bool:
    return text is None or not text.strip()
