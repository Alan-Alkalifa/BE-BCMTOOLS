"""Allowed recovery values and gap checks, matching the frontend recovery tab."""

import re

from ...errors import ValidationFailed
from ...models.scca import (
    PROCESSING_MODES,
    RECOVERY_DR_CAPACITY,
    RECOVERY_DR_TYPES,
    RECOVERY_HA,
    RECOVERY_HOURS,
    RECOVERY_INSTANCE,
    RECOVERY_KIND_FIELDS,
    RECOVERY_KIND_LABELS,
    RECOVERY_RPO,
    RECOVERY_VALUE_FIELDS,
)
from ...schemas.scca import InterdependencyIn, RecoveryValueIn

RPO_RANK = {"LST": 1, "LDB": 2}
HOURS_MESSAGE = "Must be NA, 1 to 24, 36, 48 or 72 hours."
PERCENT_DR_CAPACITY_KINDS = {"current_it", "business", "cimbn_standard"}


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


def recovery_gap_messages(it: dict, business: dict, regulatory: dict) -> list[str]:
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
    if _rpo_is_worse(it.get("rpo"), business.get("rpo")):
        gaps.append("IT committed RPO is weaker than the business RPO.")
    if _rpo_is_worse(it.get("rpo"), regulatory.get("rpo")):
        gaps.append("IT committed RPO is weaker than the regulatory RPO.")
    return gaps


def validate_recovery_values(items: list[RecoveryValueIn]) -> None:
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
            error = _field_error(item.kind, field, value)
            if error:
                details[f"{prefix}.{field}"] = error
    if details:
        raise ValidationFailed(details)


def validate_interdependencies(items: list[InterdependencyIn]) -> None:
    details: dict[str, str] = {}
    for index, item in enumerate(items):
        prefix = f"interdependencies.{index}"
        if item.rto and item.rto not in RECOVERY_HOURS:
            details[f"{prefix}.rto"] = HOURS_MESSAGE
        if item.rpo and item.rpo not in RECOVERY_RPO:
            details[f"{prefix}.rpo"] = f"Must be one of: {', '.join(RECOVERY_RPO)}."
        if item.dr_capacity:
            error = _percent_error(item.dr_capacity)
            if error:
                details[f"{prefix}.dr_capacity"] = error
        if item.processing_mode and item.processing_mode not in PROCESSING_MODES:
            details[f"{prefix}.processing_mode"] = "Must be Online or Batch."
    if details:
        raise ValidationFailed(details)


def interdependency_gaps(row: dict, committed_rto: str | None) -> str:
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
    if row.get("dependency") == "Partial" and not (row.get("workaround") or "").strip():
        gaps.append("Partial dependency needs a workaround.")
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
    if not category or category == "Other" or not standard:
        return []
    gaps: list[str] = []
    if _hour_exceeds(it.get("rto"), standard.get("rto")):
        gaps.append(
            "IT committed RTO is outside the CIMBN standard for "
            f"{category} ({standard.get('rto')})."
        )
    if _hour_exceeds(business.get("mtd"), standard.get("mtd")):
        gaps.append(
            f"Business MTD is outside the CIMBN standard for {category} ({standard.get('mtd')})."
        )
    floor = standard_uptime_floor(standard.get("uptime") or "")
    actual = first_number(it.get("availability_sla") or "")
    if floor is not None and actual is not None and actual < floor:
        gaps.append(
            f"IT committed availability is below the CIMBN standard of {standard.get('uptime')}."
        )
    return gaps


def _hour_exceeds(value: str | None, spec: str | None) -> bool:
    if not spec:
        return False
    hours = first_number(value)
    parsed = parse_hour_range(spec)
    return hours is not None and parsed is not None and hours > parsed[1]


def _hours_are_worse(committed: str | None, required: str | None, higher_is_better: bool) -> bool:
    left = first_number(committed)
    right = first_number(required)
    if left is None or right is None:
        return False
    return left < right if higher_is_better else left > right


def _rpo_is_worse(committed: str | None, required: str | None) -> bool:
    required_rank = RPO_RANK.get(required or "")
    if required_rank is None:
        return False
    committed_rank = RPO_RANK.get(committed or "")
    if committed_rank is None:
        return True
    return committed_rank > required_rank


def _choice_error(value: str, choices: tuple[str, ...]) -> str | None:
    if value in choices:
        return None
    return f"Must be one of: {', '.join(choices)}."


def _field_error(kind: str, field: str, value: str) -> str | None:
    if field in {"rto", "mtd"}:
        return None if value in RECOVERY_HOURS else HOURS_MESSAGE
    if field == "rpo":
        return _choice_error(value, RECOVERY_RPO)
    if field == "ha":
        return _choice_error(value, RECOVERY_HA)
    if field == "instance_type":
        return _choice_error(value, RECOVERY_INSTANCE)
    if field == "dr_type":
        return _choice_error(value, RECOVERY_DR_TYPES)
    if field == "availability_sla":
        return _percent_error(value)
    if field == "dr_capacity":
        if kind == "final":
            return _choice_error(value, RECOVERY_DR_CAPACITY)
        if kind in PERCENT_DR_CAPACITY_KINDS:
            return _percent_error(value)
    return None


def _percent_error(value: str) -> str | None:
    number = parse_percent(value)
    if number is None or number < 0 or number > 100:
        return "Must be a number from 0 to 100."
    return None
