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


def mtd_hours(value, cfg=None) -> float | None:
    """'4 hours' -> 4, '2 days' -> 48, '1 week' -> 168; None for NA, SLA or anything else."""
    match = _MTD.match(_clean(value))
    if match is None:
        return None
    hours = (
        HOURS_PER
        if cfg is None
        else {
            "hour": 1,
            "day": cfg.HOURS_PER_DAY,
            "week": cfg.HOURS_PER_DAY * cfg.DAYS_PER_WEEK,
        }
    )
    return _number(match.group(1)) * hours[match.group(2).lower()]


def category_for(expected_mtd, cfg=None) -> str | None:
    """Part 2a, column F: VLOOKUP of the Expected MTD in the BIA Category table."""
    return (cfg or c).BF_CATEGORY_BY_MTD.get(_clean(expected_mtd))


def highest_category(categories: list[str | None], cfg=None) -> str | None:
    """Most critical Business Function Category of a BIA."""
    tiers = c.BF_CATEGORIES
    present = {cat for cat in categories if cat in tiers}
    for tier in tiers:
        if tier in present:
            return tier
    return None


def suggested_for_impact(fn, cfg) -> str | None:
    """Recommend by horizon identity. A display-list reorder never changes the rule."""
    losses = fn.loss or []
    regulatory, customer = fn.regulatory_scores or [], fn.customer_scores or []
    if not any(value is not None for values in (losses, regulatory, customer) for value in values):
        return None
    choices = cfg.SUGGESTED_MTD
    mappings = getattr(cfg, "SUGGESTED_MTD_BY_PERIOD", {})
    for index, period in enumerate(cfg.PERIODS):
        if (
            (index < len(losses) and loss_alert(losses[index], cfg))
            or (index < len(regulatory) and regulatory[index] == cfg.SCORE_ALERT)
            or (index < len(customer) and customer[index] == cfg.SCORE_ALERT)
        ):
            if period in mappings:
                return mappings[period]
            duration = re.sub(r"^(day|week) (\d+)$", r"\2 \1", period.strip(), flags=re.I)
            hours = mtd_hours(duration, cfg)
            return next(
                (
                    choice
                    for choice in choices
                    if hours is not None and mtd_hours(choice, cfg) == hours
                ),
                None,
            )
    return getattr(cfg, "SUGGESTED_MTD_FALLBACK", None) or (
        "4 weeks" if "4 weeks" in choices else None
    )


def shortest_mtd(mtds: list[str | None], cfg=None) -> str | None:
    """Shortest Expected MTD among a BIA's business functions."""
    best: tuple[float, str] | None = None
    for raw in mtds:
        hrs = mtd_hours(raw, cfg)
        if hrs is not None and (best is None or hrs < best[0]):
            best = (hrs, _clean(raw))
    return best[1] if best is not None else None


def mtd_within_suggested(expected_mtd, suggested_mtd, cfg=None) -> bool | None:
    """Part 2a: 'Expected MTD should be equal or shorter than the Suggested MTD'.

    None when either can't be compared (blank or unknown).
    """
    expected, suggested = mtd_hours(expected_mtd, cfg), mtd_hours(suggested_mtd, cfg)
    if expected is None or suggested is None:
        return None
    return expected <= suggested


def suggested_mtd_trigger(
    losses: list[float | None] | None,
    regulatory_scores: list[int | None] | None,
    customer_scores: list[int | None] | None,
    cfg=None,
) -> dict:
    """Part 1 rule: first period exceeding LOSS_ALERT_IDR or reaching SCORE_ALERT.

    Falls back to the last configured Suggested MTD (e.g. '4 weeks') when no period qualifies.
    """
    conf = cfg or c
    periods = list(conf.PERIODS)
    suggested_list = list(conf.SUGGESTED_MTD)
    loss_limit = float(conf.LOSS_ALERT_IDR)
    score_limit = int(conf.SCORE_ALERT)
    losses = losses or []
    regulatory_scores = regulatory_scores or []
    customer_scores = customer_scores or []

    for idx, period in enumerate(periods):
        reasons: list[str] = []
        loss_val = losses[idx] if idx < len(losses) else None
        reg_val = regulatory_scores[idx] if idx < len(regulatory_scores) else None
        cust_val = customer_scores[idx] if idx < len(customer_scores) else None
        if loss_val is not None and float(loss_val) > loss_limit:
            reasons.append("loss")
        if reg_val is not None and int(reg_val) >= score_limit:
            reasons.append("regulatory")
        if cust_val is not None and int(cust_val) >= score_limit:
            reasons.append("customer")
        if reasons:
            return {
                "period_index": idx,
                "period": period,
                "suggested_mtd": suggested_list[idx] if idx < len(suggested_list) else period,
                "triggers": reasons,
            }

    fallback_idx = len(periods) - 1 if periods else None
    fallback_period = periods[-1] if periods else None
    fallback_mtd = suggested_list[-1] if suggested_list else fallback_period
    return {
        "period_index": fallback_idx,
        "period": fallback_period,
        "suggested_mtd": fallback_mtd,
        "triggers": [],
    }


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


def daat(expected_mtd, rto, backlog_hours, cfg=None) -> Daat:
    """DAAT = Expected MTD - system RTO - backlog clearing time, in hours.

    Shown as computed, including a negative result (with a warning). A blank backlog counts
    as 0 hours, like an empty cell in the workbook, and says so.
    """
    warnings: list[str] = []
    mtd = mtd_hours(expected_mtd, cfg)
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


def rto_reaches_mtd(expected_mtd, rto, cfg=None) -> bool | None:
    """Part 2a note *: RTO equal to or longer than the Expected MTD needs a justification."""
    mtd, rto_hours = mtd_hours(expected_mtd, cfg), parse_hours(rto).value
    if mtd is None or rto_hours is None:
        return None
    return rto_hours >= mtd


def workaround_gap_required(expected_mtd, rto, workaround, system_usage, cfg=None) -> bool:
    """Column N/V: 'Workaround Critical Gaps (Mandatory if RTO > MTD, No Workaround, and Full
    System Dependency)'. All three must hold."""
    mtd, rto_hours = mtd_hours(expected_mtd, cfg), parse_hours(rto).value
    if mtd is None or rto_hours is None:
        return False
    return (
        rto_hours > mtd
        and _clean(workaround).lower() == "no"
        and _clean(system_usage) == (cfg or c).FULL_DEPENDENCY
    )


# --- Part 2b: upstream and downstream against the function -------------------------------


def percent(value) -> int | None:
    """'70%' -> 70; None for NA, SLA or blank."""
    text = _clean(value)
    return int(text[:-1]) if re.fullmatch(r"\d{1,3}%", text) else None


def dependency_needs_justification(
    function_capacity, function_mtd, other_capacity, other_mtd, cfg=None
) -> list[str]:
    """Part 2b note *: why an upstream/downstream row needs a justification at the bottom.

    Its planned capacity is less than the function's, or its MTD is longer than the function's.
    """
    reasons: list[str] = []
    mine, theirs = percent(function_capacity), percent(other_capacity)
    if mine is not None and theirs is not None and theirs < mine:
        reasons.append("Planned capacity is less than the business function's.")
    mine_mtd, their_mtd = mtd_hours(function_mtd, cfg), mtd_hours(other_mtd, cfg)
    if mine_mtd is not None and their_mtd is not None and their_mtd > mine_mtd:
        reasons.append("MTD is longer than the business function's.")
    return reasons


# --- Totals -------------------------------------------------------------------------------


def total_staff(counts: dict[str, int | None]) -> int:
    """RA Questionnaire E16 = SUM(E10:E12, E14:E15): the five grades added."""
    return sum(int(value or 0) for value in counts.values())


def loss_totals(functions: list[list[float | None]], cfg=None) -> list[float]:
    """Part 1 row 70: the cumulative loss column totals, one per period."""
    return [
        sum(row[i] or 0 for row in functions if len(row) > i)
        for i in range(len((cfg or c).PERIODS))
    ]


def loss_alert(value, cfg=None) -> bool:
    """The cell turns red above IDR 4,000,000,000 (conditional format on D10:K69)."""
    return value is not None and float(value) > (cfg or c).LOSS_ALERT_IDR
