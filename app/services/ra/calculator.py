"""RA scoring, replicating LRP(rating), Formula and RA Summary of the HO Risk Assessment workbook.

Ratings use the stored form: 1-5, 0 for "N/A" and None when not filled in yet.

- Gross probability = MAX(historical, probability); gross impact = MAX of the four impacts.
- Residual probability is the after-mitigation probability; residual impact = MAX of the four
  after-mitigation impacts.
- Like Excel's MAX, "N/A" is ignored, so a group that is all "N/A" rates 0 (not applicable).
  Any blank leaves the rating None (the workbook shows "Isikan Kolom Kosong disebelah Kiri").
- The level comes from the risk matrix (probability, impact) -> Low / Medium / High, and only
  exists when both ratings are 1 or more. Not-applicable hazards are left off the heat map.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ...models.ra import GROSS_INPUTS, IMPACTS, LEVELS, NOT_APPLICABLE, RESIDUAL_INPUTS

LEVEL_RANK = {level: rank for rank, level in enumerate(LEVELS)}
RESIDUAL_IMPACTS = tuple(f"residual_{impact}" for impact in IMPACTS)


@dataclass(frozen=True)
class RiskConfig:
    hazards: tuple[str, ...]
    matrix: Mapping[tuple[int, int], str]


@dataclass(frozen=True)
class HazardResult:
    gross_probability: int | None
    gross_impact: int | None
    gross_level: str | None
    residual_probability: int | None
    residual_impact: int | None
    residual_level: str | None

    @property
    def is_rated(self) -> bool:
        return None not in (
            self.gross_probability,
            self.gross_impact,
            self.residual_probability,
            self.residual_impact,
        )


@dataclass(frozen=True)
class Issue:
    field: str
    message: str


@dataclass(frozen=True)
class Summary:
    total: int
    rated: int
    complete: bool
    counts: dict[str, dict[str, int]]
    highest_gross_level: str | None
    highest_residual_level: str | None
    heat_maps: dict[str, dict[tuple[int, int], list[str]]] = field(default_factory=dict)


def combine(values: Iterable[int | None]) -> int | None:
    values = list(values)
    if any(value is None for value in values):
        return None
    numbers = [value for value in values if value != NOT_APPLICABLE]
    return max(numbers) if numbers else NOT_APPLICABLE


def risk_level(matrix: Mapping[tuple[int, int], str], probability, impact) -> str | None:
    if not probability or not impact:
        return None
    return matrix[(probability, impact)]


def rate_hazard(inputs: Mapping[str, int | None], matrix) -> HazardResult:
    gross_probability = combine(inputs.get(name) for name in ("historical", "probability"))
    gross_impact = combine(inputs.get(name) for name in IMPACTS)
    residual_probability = combine([inputs.get("residual_probability")])
    residual_impact = combine(inputs.get(name) for name in RESIDUAL_IMPACTS)
    return HazardResult(
        gross_probability=gross_probability,
        gross_impact=gross_impact,
        gross_level=risk_level(matrix, gross_probability, gross_impact),
        residual_probability=residual_probability,
        residual_impact=residual_impact,
        residual_level=risk_level(matrix, residual_probability, residual_impact),
    )


def _blank(text: str | None) -> bool:
    return text is None or not text.strip()


def hazard_issues(
    inputs: Mapping[str, int | None], texts: Mapping[str, str | None], result: HazardResult
) -> list[Issue]:
    """What still stops this hazard from counting as complete (it can be saved anyway)."""
    issues = [
        Issue(name, "Choose a rating, or N/A.")
        for name in (*GROSS_INPUTS, *RESIDUAL_INPUTS)
        if inputs.get(name) is None
    ]
    pairs = (
        ("probability", result.gross_probability, result.gross_impact),
        ("residual_probability", result.residual_probability, result.residual_impact),
    )
    for name, probability, impact in pairs:
        if None not in (probability, impact) and (probability == 0) != (impact == 0):
            issues.append(
                Issue(name, "Rate both probability and impact, or set every rating to N/A.")
            )

    # Workbook note: a gross risk of 1 for both probability and impact needs no mitigation.
    needs_mitigation = result.gross_level is not None and (
        result.gross_probability,
        result.gross_impact,
    ) != (1, 1)
    if needs_mitigation and _blank(texts.get("mitigation")):
        issues.append(Issue("mitigation", "Describe the existing mitigation measures."))

    # Risk Summary: a residual risk above Medium is followed up through CIM with an action plan.
    if result.residual_level == "High" and _blank(texts.get("action_plan")):
        issues.append(Issue("action_plan", "A high residual risk needs an action plan."))
    return issues


def hazard_warnings(result: HazardResult) -> list[Issue]:
    warnings = []
    if (result.residual_probability or 0) > (result.gross_probability or 0):
        warnings.append(
            Issue("residual_probability", "Higher after mitigation than the gross probability.")
        )
    if (result.residual_impact or 0) > (result.gross_impact or 0):
        warnings.append(Issue("residual_impact", "Higher after mitigation than the gross impact."))
    return warnings


def _highest(levels: Iterable[str | None]) -> str | None:
    ranked = [level for level in levels if level is not None]
    return max(ranked, key=LEVEL_RANK.__getitem__) if ranked else None


def _count(results: Iterable[HazardResult], attribute: str) -> dict[str, int]:
    counts = {level: 0 for level in LEVELS} | {"not_applicable": 0, "unrated": 0}
    for result in results:
        level = getattr(result, attribute)
        if level is not None:
            counts[level] += 1
        elif result.is_rated:
            counts["not_applicable"] += 1
        else:
            counts["unrated"] += 1
    return counts


def _heat_map(config: RiskConfig, results, prefix: str) -> dict[tuple[int, int], list[str]]:
    cells: dict[tuple[int, int], list[str]] = {}
    for code in config.hazards:
        result = results.get(code)
        if result is None or getattr(result, f"{prefix}_level") is None:
            continue
        key = (getattr(result, f"{prefix}_probability"), getattr(result, f"{prefix}_impact"))
        cells.setdefault(key, []).append(code)
    return cells


def summarise(
    config: RiskConfig,
    results: Mapping[str, HazardResult],
    issues: Mapping[str, list[Issue]],
) -> Summary:
    """Counts, highest levels and both heat maps. Hazards without a result count as unrated."""
    filled = {code: results[code] for code in config.hazards if code in results}
    all_results = [filled.get(code) or rate_hazard({}, config.matrix) for code in config.hazards]
    rated = sum(result.is_rated for result in all_results)
    complete = rated == len(config.hazards) and not any(issues.get(c) for c in config.hazards)
    return Summary(
        total=len(config.hazards),
        rated=rated,
        complete=complete,
        counts={
            "gross": _count(all_results, "gross_level"),
            "residual": _count(all_results, "residual_level"),
        },
        highest_gross_level=_highest(r.gross_level for r in all_results),
        highest_residual_level=_highest(r.residual_level for r in all_results),
        heat_maps={
            "gross": _heat_map(config, filled, "gross"),
            "residual": _heat_map(config, filled, "residual"),
        },
    )
