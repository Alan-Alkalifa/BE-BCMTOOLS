"""RA scoring, replicating LRP(rating), Formula and RA Summary of the HO Risk Assessment workbook.

Ratings use the stored form: 1-5, 0 for "N/A" and None when not filled in yet.

- Gross probability = MAX(historical, probability); gross impact = MAX of the four impacts.
- Residual probability is the after-mitigation probability; residual impact = MAX of the four
  after-mitigation impacts.
- Like Excel's MAX, "N/A" is ignored, so a group that is all "N/A" rates 0 (not applicable).
  Any blank leaves the rating None (the workbook shows "Isikan Kolom Kosong disebelah Kiri").
- The level comes from the risk matrix (probability, impact) -> Low / Medium / High, and only
  exists when both ratings are 1 or more. Not-applicable hazards are left off the heat map.

Branch workbooks (RA Branch, LRP(rating) of the Cabang workbook) rate one risk per hazard:
probability = MAX(historical, probability) (column J), impact = MAX of the four impacts after
mitigation (column O), and the level from the branch matrix (Rating Code). There is no gross risk.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ...models.ra import IMPACTS, KIND_INPUTS, LEVELS, NOT_APPLICABLE, RESIDUAL_IMPACTS

LEVEL_RANK = {level: rank for rank, level in enumerate(LEVELS)}


@dataclass(frozen=True)
class RiskConfig:
    hazards: tuple[str, ...]
    matrix: Mapping[tuple[int, int], str]
    kind: str = "head_office"

    @property
    def single_risk(self) -> bool:
        return self.kind == "branch"


@dataclass(frozen=True)
class HazardResult:
    gross_probability: int | None
    gross_impact: int | None
    gross_level: str | None
    residual_probability: int | None
    residual_impact: int | None
    residual_level: str | None
    single_risk: bool = False

    @property
    def is_rated(self) -> bool:
        ratings = [self.residual_probability, self.residual_impact]
        if not self.single_risk:
            ratings += [self.gross_probability, self.gross_impact]
        return None not in ratings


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


def rate_hazard(
    inputs: Mapping[str, int | None], matrix, kind: str = "head_office"
) -> HazardResult:
    if kind == "branch":
        probability = combine(inputs.get(name) for name in ("historical", "probability"))
        impact = combine(inputs.get(name) for name in RESIDUAL_IMPACTS)
        return HazardResult(
            gross_probability=None,
            gross_impact=None,
            gross_level=None,
            residual_probability=probability,
            residual_impact=impact,
            residual_level=risk_level(matrix, probability, impact),
            single_risk=True,
        )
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
    inputs: Mapping[str, int | None],
    texts: Mapping[str, str | None],
    result: HazardResult,
    kind: str = "head_office",
) -> list[Issue]:
    """What still stops this hazard from counting as complete (it can be saved anyway)."""
    issues = [
        Issue(name, "Choose a rating, or N/A.")
        for name in KIND_INPUTS[kind]
        if inputs.get(name) is None
    ]
    if result.single_risk:
        pairs = (("probability", result.residual_probability, result.residual_impact),)
    else:
        pairs = (
            ("probability", result.gross_probability, result.gross_impact),
            ("residual_probability", result.residual_probability, result.residual_impact),
        )
    for name, probability, impact in pairs:
        if None not in (probability, impact) and (probability == 0) != (impact == 0):
            issues.append(
                Issue(name, "Rate both probability and impact, or set every rating to N/A.")
            )

    # BCM's rule (Dec 2026), for RA and RA Branch: a risk with a probability or an impact of 1
    # needs no existing mitigation measures, so they are required only when both are 2 or more.
    # The risk is the gross one; a branch has only one (its residual). Not applicable: none.
    if result.single_risk:
        level, probability, impact = (
            result.residual_level,
            result.residual_probability,
            result.residual_impact,
        )
    else:
        level, probability, impact = (
            result.gross_level,
            result.gross_probability,
            result.gross_impact,
        )
    needs_mitigation = level is not None and (probability or 0) >= 2 and (impact or 0) >= 2
    if needs_mitigation and _blank(texts.get("mitigation")):
        issues.append(Issue("mitigation", "Describe the existing mitigation measures."))
    # The action plan is optional. A High residual risk is still followed up through CIM (the
    # workbook's Risk Summary note), which the summary points out.
    return issues


def hazard_warnings(result: HazardResult) -> list[Issue]:
    warnings = []
    if result.single_risk:
        return warnings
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
    """Counts, highest levels and the heat maps (gross and residual, or only residual for
    branches). Hazards without a result count as unrated, and so does a hazard with an open
    issue (e.g. no existing mitigation): it is rated once it could be submitted."""
    filled = {code: results[code] for code in config.hazards if code in results}
    blank = rate_hazard({}, config.matrix, config.kind)
    all_results = [filled.get(code) or blank for code in config.hazards]
    rated = sum(
        result.is_rated and not issues.get(code)
        for code, result in zip(config.hazards, all_results, strict=True)
    )
    complete = rated == len(config.hazards)
    prefixes = ("residual",) if config.single_risk else ("gross", "residual")
    return Summary(
        total=len(config.hazards),
        rated=rated,
        complete=complete,
        counts={prefix: _count(all_results, f"{prefix}_level") for prefix in prefixes},
        highest_gross_level=_highest(r.gross_level for r in all_results),
        highest_residual_level=_highest(r.residual_level for r in all_results),
        heat_maps={prefix: _heat_map(config, filled, prefix) for prefix in prefixes},
    )
