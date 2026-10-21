"""Allowed recovery values and gap checks, matching the frontend recovery tab.

The choices (hours, RPO, HA, instance, DR type and capacity, processing mode, dependency) come
from the SCCA's configuration version (config.py). A value picked before an item was retired
stays valid on the SCCA that already stores it.
"""

from __future__ import annotations

import re

from ...errors import ValidationFailed
from ...models.scca import RECOVERY_KIND_FIELDS, RECOVERY_KIND_LABELS, RECOVERY_VALUE_FIELDS
from ...schemas.scca.assessment import InterdependencyIn, RecoveryValueIn

# V4.2 rules, used when a check runs without a configuration (unit tests of the messages).
RPO_RANK = {"LST": 1, "LDB": 2}
NEEDS_WORKAROUND = {"Partial"}
PERCENT_DR_CAPACITY_KINDS = {"current_it", "business", "cimbn_standard"}
# Recovery fields and the configuration list their choices come from.
FIELD_LISTS = {
    "rto": "hours",
    "mtd": "hours",
    "rpo": "rpo",
    "ha": "ha",
    "instance_type": "instance_type",
    "dr_type": "dr_type",
}


def _rpo_rank(cfg) -> dict[str, int]:
    if cfg is None:
        return RPO_RANK
    return {
        item.code: int(item.attrs["rank"])
        for item in cfg.items("rpo", active_only=False)
        if item.attrs.get("rank") is not None
    }


def _hours_message(cfg) -> str:
    """e.g. "Must be NA, 1 to 24, 36, 48 or 72 hours." (runs of hours shortened)."""
    words, numbers = [], []
    for code in cfg.codes("hours"):
        try:
            numbers.append(float(code))
        except ValueError:
            words.append(code)
    numbers.sort()
    runs: list[list[float]] = []
    for number in numbers:
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])

    def fmt(value: float) -> str:
        return str(int(value)) if value == int(value) else str(value)

    parts = words + [
        f"{fmt(run[0])} to {fmt(run[-1])}" if len(run) > 2 else ", ".join(map(fmt, run))
        for run in runs
    ]
    parts = ", ".join(parts).split(", ")
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]
    return f"Must be {text} hours."


def _choice(cfg, name: str, value: str, current: set) -> str | None:
    if value in current:
        return None
    if name == "hours":
        return None if value in cfg.codes(name) else _hours_message(cfg)
    return cfg.check(name, value)


def first_number(value: str | None) -> float | None:
    if not value:
        return None
    match = re.search(r"\d+(?:\.\d+)?", value)
    if not match:
        return None
    return float(match.group(0))


def parse_percent(value: str) -> float | None:
    text = value.replace("%", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_hour_range(spec: str) -> tuple[float, float] | None:
    greater = re.search(r">\s*(\d+(?:\.\d+)?)", spec)
    if greater:
        return float(greater.group(1)), float("inf")
    span = re.search(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)", spec)
    if not span:
        return None
    return float(span.group(1)), float(span.group(2))


def standard_uptime_floor(spec: str) -> float | None:
    if re_na(spec):
        return None
    return first_number(spec)


def re_na(spec: str) -> bool:
    return bool(re.search(r"not applicable|atau kurang", spec, re.I))


def recovery_gap_messages(it: dict, business: dict, regulatory: dict, cfg=None) -> list[str]:
    gaps: list[str] = []
    if _hours_are_worse(it.get("rto"), business.get("rto"), False):
        gaps.append("IT committed RTO is longer than the business RTO.")
    if _hours_are_worse(it.get("rto"), regulatory.get("rto"), False):
        gaps.append("IT committed RTO is longer than the regulatory RTO.")
    if _hours_are_worse(business.get("rto"), regulatory.get("rto"), False):
        gaps.append("Business RTO is longer than the regulatory RTO.")
    if _hours_are_worse(business.get("mtd"), regulatory.get("mtd"), False):
        gaps.append("Business MTD is longer than the regulatory MTD.")
    if _hours_are_worse(it.get("availability_sla"), business.get("availability_sla"), True):
        gaps.append("IT committed availability is below the business SLA.")
    if _hours_are_worse(it.get("dr_capacity"), business.get("dr_capacity"), True):
        gaps.append("IT committed DR capacity is below the business requirement.")
    if _rpo_is_worse(it.get("rpo"), business.get("rpo"), cfg):
        gaps.append("IT committed RPO is weaker than the business RPO.")
    if _rpo_is_worse(it.get("rpo"), regulatory.get("rpo"), cfg):
        gaps.append("IT committed RPO is weaker than the regulatory RPO.")
    return gaps


def validate_recovery_values(items: list[RecoveryValueIn], cfg, existing=()) -> None:
    """`existing` is the SCCA's stored recovery rows: their values stay valid."""
    current = {
        (row.kind, field): getattr(row, field)
        for row in existing
        for field in RECOVERY_VALUE_FIELDS
    }
    details: dict[str, str] = {}
    for index, item in enumerate(items):
        prefix = f"recovery_values.{index}"
        allowed = RECOVERY_KIND_FIELDS[item.kind]
        label = RECOVERY_KIND_LABELS[item.kind]
        for field in RECOVERY_VALUE_FIELDS:
            value = getattr(item, field)
            if value is None:
                continue
            if field not in allowed:
                details[f"{prefix}.{field}"] = f"Not used for {label}."
                continue
            stored = current.get((item.kind, field))
            error = _field_error(cfg, item.kind, field, value, {stored} if stored else set())
            if error:
                details[f"{prefix}.{field}"] = error
    if details:
        raise ValidationFailed(details)


def validate_interdependencies(items: list[InterdependencyIn], cfg, existing=()) -> None:
    """`existing` is the SCCA's stored interdependencies: their values stay valid."""
    stored = {
        field: {getattr(row, field) for row in existing if getattr(row, field)}
        for field in ("rto", "rpo", "processing_mode", "dependency")
    }
    details: dict[str, str] = {}
    for index, item in enumerate(items):
        prefix = f"interdependencies.{index}"
        for field, name in (
            ("rto", "hours"),
            ("rpo", "rpo"),
            ("processing_mode", "processing_mode"),
            ("dependency", "dependency"),
        ):
            value = getattr(item, field)
            if value:
                error = _choice(cfg, name, value, stored[field])
                if error:
                    details[f"{prefix}.{field}"] = error
        if item.dr_capacity:
            error = _percent_error(item.dr_capacity)
            if error:
                details[f"{prefix}.dr_capacity"] = error
    if details:
        raise ValidationFailed(details)


def interdependency_gaps(row: dict, committed_rto: str | None, cfg=None) -> str:
    if not (row.get("system_name") or "").strip():
        return ""
    gaps: list[str] = []
    if (
        not row.get("criticality_category")
        or not row.get("rto")
        or not row.get("rpo")
        or not (row.get("dr_capacity") or "").strip()
    ):
        gaps.append("Category, RTO, RPO or DR capacity is missing.")
    workaround = (
        NEEDS_WORKAROUND if cfg is None else cfg.codes_with("dependency", "needs_workaround")
    )
    dependency = row.get("dependency")
    if dependency in workaround and not (row.get("workaround") or "").strip():
        label = dependency if cfg is None else cfg.label("dependency", dependency)
        gaps.append(f"{label} dependency needs a workaround.")
    row_rto = first_number(row.get("rto"))
    committed = first_number(committed_rto)
    if row_rto is not None and committed is not None and row_rto > committed:
        hours = int(row_rto) if row_rto == int(row_rto) else row_rto
        committed_hours = int(committed) if committed == int(committed) else committed
        gaps.append(f"RTO {hours} h is longer than the committed RTO of {committed_hours} h.")
    return " ".join(gaps)


def standard_gap_messages(
    category: str | None,
    it: dict,
    business: dict,
    standard: dict | None,
) -> list[str]:
    """`standard` holds the category's text bands (mtd, rto, uptime) and, when the
    configuration has them, the numbers (rto_to_h, mtd_to_h, uptime_min_pct) that win."""
    if not category or category == "Other" or not standard:
        return []
    gaps: list[str] = []
    if _hour_exceeds(it.get("rto"), standard.get("rto"), standard.get("rto_to_h")):
        gaps.append(
            "IT committed RTO is outside the CIMBN standard for "
            f"{category} ({standard.get('rto')})."
        )
    if _hour_exceeds(business.get("mtd"), standard.get("mtd"), standard.get("mtd_to_h")):
        gaps.append(
            f"Business MTD is outside the CIMBN standard for {category} ({standard.get('mtd')})."
        )
    floor = (
        float(standard["uptime_min_pct"])
        if standard.get("uptime_min_pct") is not None
        else standard_uptime_floor(standard.get("uptime") or "")
    )
    actual = first_number(it.get("availability_sla") or "")
    if floor is not None and actual is not None and actual < floor:
        gaps.append(
            f"IT committed availability is below the CIMBN standard of {standard.get('uptime')}."
        )
    return gaps


def _hour_exceeds(value: str | None, spec: str | None, upper=None) -> bool:
    hours = first_number(value)
    if upper is not None:
        return hours is not None and hours > float(upper)
    if not spec:
        return False
    parsed = parse_hour_range(spec)
    return hours is not None and parsed is not None and hours > parsed[1]


def _hours_are_worse(committed: str | None, required: str | None, higher_is_better: bool) -> bool:
    left = first_number(committed)
    right = first_number(required)
    if left is None or right is None:
        return False
    return left < right if higher_is_better else left > right


def _rpo_is_worse(committed: str | None, required: str | None, cfg=None) -> bool:
    ranks = _rpo_rank(cfg)
    required_rank = ranks.get(required or "")
    if required_rank is None:
        return False
    committed_rank = ranks.get(committed or "")
    if committed_rank is None:
        return True
    return committed_rank > required_rank


def _field_error(cfg, kind: str, field: str, value: str, current: set) -> str | None:
    if field in FIELD_LISTS:
        return _choice(cfg, FIELD_LISTS[field], value, current)
    if field == "availability_sla":
        return _percent_error(value)
    if field == "dr_capacity":
        if kind == "final":
            return _choice(cfg, "dr_capacity", value, current)
        if kind in PERCENT_DR_CAPACITY_KINDS:
            return _percent_error(value)
    return None


def _percent_error(value: str) -> str | None:
    number = parse_percent(value)
    if number is None or number < 0 or number > 100:
        return "Must be a number from 0 to 100."
    return None
