"""What a BCP still misses before it can be submitted, per tab: the Summary BIA (the BCP name and
the signers) and each active workaround condition of its configuration version (at least one
procedure; for a condition with extra fields, every active field of every business critical
function, as the production BCP marks them mandatory)."""

from __future__ import annotations

from ...models import BcpPlan
from . import copy, signers


def missing(plan: BcpPlan, payload: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"summary": []}
    if not (plan.name or "").strip():
        result["summary"].append("Enter the BCP name.")
    result["summary"] += signers.problems(plan, payload)
    critical = [
        fn
        for fn in plan.functions
        if fn.in_bia and fn.category in payload["scope"]["workaround_categories"]
    ]
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"]:
            continue
        code = condition["code"]
        items = []
        if not any(row.condition_code == code for row in plan.workarounds):
            items.append("Add at least one procedure.")
        for fn in critical:
            values = (fn.fields or {}).get(code, {})
            for column in condition["columns"]:
                if not column["active"] or not required_of(column, fn):
                    continue
                if not (values.get(column["code"]) or "").strip():
                    items.append(f"{column['label']} of {fn.name} is required.")
        result[code] = items
    return result


def required_of(column: dict, function) -> bool:
    """Must this business critical function fill in the column (D69)?"""
    rule = column.get("required_for", "critical")
    if rule == "none":
        return False
    if rule == "rto_over_mtd":
        return copy.rto_over_mtd(function) is True
    return True
