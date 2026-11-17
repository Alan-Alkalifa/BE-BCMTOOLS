"""BIANCA calculations: the BIA workbook's formulas, and the rules its notes state.

Pure functions (no database), so the web forms, the Excel upload and the tests all use the
same arithmetic. What the workbook computes:

- Business Function Category = lookup of the Expected MTD in the BIA Category table (Part 2a, F).
- Total staff = the five grade counts added (RA Questionnaire, E16).
- Cumulative financial loss per period = the column totals of Part 1 (row 70).
- DAAT = Expected MTD - system RTO - backlog clearing time (Part 2a, header of column L/T).
  The workbook leaves that column empty; here it is worked out and shown as it comes, with a
  warning when it can't be trusted (a negative result, an RTO that is a range, an unreadable
  RTO). Never silently corrected.

Assumptions the workbook doesn't state (confirm with BCM): a day is 24 hours, a week 168; the
backlog clearing time is in hours; an RTO given as a range uses its upper bound (the worst
case).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ...models.bianca import constants as c

HOURS_PER = {"hour": 1, "day": 24, "week": 168}
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(?:hrs?|hours?|jam|h)?"
_RANGE = re.compile(rf"^\(?\s*{_NUMBER}\s*[-–]\s*{_NUMBER}\s*{_UNIT}\s*\)?$", re.IGNORECASE)
_MORE_THAN = re.compile(rf"^\(?\s*>\s*{_NUMBER}\s*{_UNIT}\s*\)?$", re.IGNORECASE)
_SINGLE = re.compile(rf"^\(?\s*{_NUMBER}\s*{_UNIT}\s*\)?$", re.IGNORECASE)
_MTD = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(hour|day|week)s?\s*$", re.IGNORECASE)
RPO_CODES = ("LDB", "LST", "LSB", "NA")
_RPO_WORDS = {
    "last day backup": "LDB",
    "last successful transaction": "LST",
    "last successful backup": "LSB",
}


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def _clean(value) -> str:
    return str(value).strip() if value is not None else ""


# --- MTD and category ---------------------------------------------------------------------


# The MTD master (services/bianca/mtd.py) registers itself here: name -> (hours, category), or
# None for a name it doesn't have. Without it (no database, as in the unit tests) the
# workbook's own table is used.
_mtd_source: Callable[[str], tuple[float | None, str | None] | None] | None = None


def set_mtd_source(source: Callable[[str], tuple[float | None, str | None] | None]) -> None:
    global _mtd_source  # noqa: PLW0603 - set once, when the master module loads
    _mtd_source = source


def _from_master(value) -> tuple[float | None, str | None] | None:
    return _mtd_source(_clean(value)) if _mtd_source is not None else None


def parse_mtd(value) -> float | None:
    """'4 hours' -> 4, '2 days' -> 48, '1 week' -> 168; None for NA, SLA or anything else."""
    match = _MTD.match(_clean(value))
    if match is None:
        return None
    return _number(match.group(1)) * HOURS_PER[match.group(2).lower()]


def mtd_hours(value) -> float | None:
    """The length of an MTD in hours: the master's, else read from its words ('2 days' -> 48)."""
    found = _from_master(value)
    if found is not None:
        return found[0]
    return parse_mtd(value)


def category_for(expected_mtd) -> str | None:
    """Part 2a, column F: VLOOKUP of the Expected MTD in the BIA Category table (the master)."""
    found = _from_master(expected_mtd)
    if found is not None:
        return found[1]
    return c.BF_CATEGORY_BY_MTD.get(_clean(expected_mtd))


def mtd_within_suggested(expected_mtd, suggested_mtd) -> bool | None:
    """Part 2a: 'Expected MTD should be equal or shorter than the Suggested MTD'.

    None when either can't be compared (blank or unknown).
    """
    expected, suggested = mtd_hours(expected_mtd), mtd_hours(suggested_mtd)
    if expected is None or suggested is None:
        return None
    return expected <= suggested


# --- RTO and RPO as the application master holds them -------------------------------------


@dataclass(frozen=True)
class Hours:
    """A duration read from free text, and what to tell the user about how it was read."""

    value: float | None
    warning: str | None = None


def parse_hours(raw) -> Hours:
    """Read an RTO such as '9 hrs', '6-12 hrs', '( 2 - 6 jam)' or '> 24 hrs' as hours.

    A range gives its upper bound (the worst case), 'more than N' gives N; both with a
    warning. A blank, 'NA', 0 or free text has no value, with a warning.
    """
    text = _clean(raw)
    if not text or text.lower() in {"na", "n/a", "none", "-"}:
        return Hours(None, "RTO is empty or NA; DAAT can't be worked out.")
    if (match := _RANGE.match(text)) is not None:
        high = _number(match.group(2))
        return Hours(
            high, f"RTO '{text}' is a range; its upper bound ({_fmt(high)} hours) is used."
        )
    if (match := _MORE_THAN.match(text)) is not None:
        low = _number(match.group(1))
        return Hours(low, f"RTO '{text}' is open-ended; {_fmt(low)} hours is used.")
    if (match := _SINGLE.match(text)) is not None:
        value = _number(match.group(1))
        if value == 0:
            return Hours(None, f"RTO '{text}' is not a usable value; DAAT can't be worked out.")
        return Hours(value)
    return Hours(None, f"RTO '{text}' can't be read as hours; DAAT can't be worked out.")


def normalize_rpo(raw) -> str | None:
    """'LDB (Last Day Backup)', 'Last Day Backup (LDB)' and 'LDB' are all 'LDB'."""
    text = _clean(raw)
    upper = text.upper()
    for code in RPO_CODES:
        if re.search(rf"\b{code}\b", upper):
            return code
    lower = text.lower()
    for words, code in _RPO_WORDS.items():
        if words in lower:
            return code
    return None


def _fmt(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else f"{number:g}"


# --- DAAT ---------------------------------------------------------------------------------


@dataclass
class Daat:
    hours: float | None
    warnings: list[str] = field(default_factory=list)


def daat(expected_mtd, rto, backlog_hours) -> Daat:
    """DAAT = Expected MTD - system RTO - backlog clearing time, in hours.

    Shown as computed, including a negative result (with a warning). A blank backlog counts
    as 0 hours, like an empty cell in the workbook, and says so.
    """
    warnings: list[str] = []
    mtd = mtd_hours(expected_mtd)
    if mtd is None:
        return Daat(None, ["Expected MTD isn't set; DAAT can't be worked out."])
    rto_hours = parse_hours(rto)
    if rto_hours.warning:
        warnings.append(rto_hours.warning)
    if rto_hours.value is None:
        return Daat(None, warnings)
    if backlog_hours in (None, ""):
        backlog = 0.0
        warnings.append("Time to clear backlog is empty; 0 hours is used.")
    else:
        backlog = float(backlog_hours)
    result = mtd - rto_hours.value - backlog
    if result < 0:
        warnings.append(
            f"DAAT is negative ({_fmt(result)} hours): the RTO and the backlog clearing time "
            "are longer than the Expected MTD."
        )
    return Daat(result, warnings)


def rto_reaches_mtd(expected_mtd, rto) -> bool | None:
    """Part 2a note *: RTO equal to or longer than the Expected MTD needs a justification."""
    mtd, rto_hours = mtd_hours(expected_mtd), parse_hours(rto).value
    if mtd is None or rto_hours is None:
        return None
    return rto_hours >= mtd


def workaround_gap_required(expected_mtd, rto, workaround, system_usage) -> bool:
    """Column N/V: 'Workaround Critical Gaps (Mandatory if RTO > MTD, No Workaround, and Full
    System Dependency)'. All three must hold."""
    mtd, rto_hours = mtd_hours(expected_mtd), parse_hours(rto).value
    if mtd is None or rto_hours is None:
        return False
    return (
        rto_hours > mtd
        and _clean(workaround).lower() == "no"
        and _clean(system_usage) == c.FULL_DEPENDENCY
    )


# --- Part 2b: upstream and downstream against the function -------------------------------


def percent(value) -> int | None:
    """'70%' -> 70; None for NA, SLA or blank."""
    text = _clean(value)
    return int(text[:-1]) if re.fullmatch(r"\d{1,3}%", text) else None


def dependency_needs_justification(
    function_capacity, function_mtd, other_capacity, other_mtd
) -> list[str]:
    """Part 2b note *: why an upstream/downstream row needs a justification at the bottom.

    Its planned capacity is less than the function's, or its MTD is longer than the function's.
    """
    reasons: list[str] = []
    mine, theirs = percent(function_capacity), percent(other_capacity)
    if mine is not None and theirs is not None and theirs < mine:
        reasons.append("Planned capacity is less than the business function's.")
    mine_mtd, their_mtd = mtd_hours(function_mtd), mtd_hours(other_mtd)
    if mine_mtd is not None and their_mtd is not None and their_mtd > mine_mtd:
        reasons.append("MTD is longer than the business function's.")
    return reasons


# --- Totals -------------------------------------------------------------------------------


def total_staff(counts: dict[str, int | None]) -> int:
    """RA Questionnaire E16 = SUM(E10:E12, E14:E15): the five grades added."""
    return sum(int(counts.get(name) or 0) for name in c.STAFF_GRADES)


def loss_totals(functions: list[list[float | None]]) -> list[float]:
    """Part 1 row 70: the cumulative loss column totals, one per period."""
    return [sum(row[i] or 0 for row in functions if len(row) > i) for i in range(len(c.PERIODS))]


def loss_alert(value) -> bool:
    """The cell turns red above IDR 4,000,000,000 (conditional format on D10:K69)."""
    return value is not None and float(value) > c.LOSS_ALERT_IDR
