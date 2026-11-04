"""SCCA scoring, replicating the Computation and Formula sheets of SCCA Tools V4.2.

Weight scopes per dimension:
- "<D>:TYPE0" is the default set; "<D>:<code>=5" replaces it when that question is rated 5.
  When several trigger questions are rated 5, the first in question order wins.
- A dimension with a single set uses the scope "<D>".
- "CIA" holds the C/I/A weights that combine into the CIA score.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

DIMENSIONS = ("C", "I", "A", "P")
CIA_DIMENSIONS = ("C", "I", "A")
SCORE_PLACES = Decimal("0.0001")


@dataclass(frozen=True)
class FormulaConfig:
    questions: dict[str, list[str]]
    allowed_ratings: dict[str, frozenset[int]]
    weights: dict[str, dict[str, Decimal]]
    thresholds: dict[str, list[tuple[Decimal, int]]]
    matrix: dict[tuple[int, int], str]
    max_rating: int = 5

    @property
    def codes(self) -> list[str]:
        return [code for dim in DIMENSIONS for code in self.questions[dim]]


@dataclass(frozen=True)
class Result:
    confidentiality_score: Decimal
    confidentiality_weight_set: str
    integrity_score: Decimal
    availability_score: Decimal
    cia_score: Decimal
    cia_level: int
    poloss_score: Decimal
    poloss_weight_set: str
    poloss_level: int
    category: str


def validate_ratings(config: FormulaConfig, ratings: Mapping[str, int]) -> dict[str, str]:
    errors = {}
    for code, rating in ratings.items():
        if code not in config.allowed_ratings:
            errors[code] = "Unknown question code."
        elif rating not in config.allowed_ratings[code]:
            allowed = ", ".join(str(r) for r in sorted(config.allowed_ratings[code]))
            errors[code] = f"Rating {rating} is not allowed; choose one of {allowed}."
    return errors


def missing_codes(config: FormulaConfig, ratings: Mapping[str, int]) -> list[str]:
    return [code for code in config.codes if code not in ratings]


def calculate(config: FormulaConfig, ratings: Mapping[str, int]) -> Result | None:
    """Return the result, or None until every question has a rating."""
    if missing_codes(config, ratings):
        return None

    scores, sets = {}, {}
    for dim in DIMENSIONS:
        sets[dim] = _weight_set(config, dim, ratings)
        weights = config.weights[sets[dim]]
        scores[dim] = sum(
            Decimal(ratings[code]) / config.max_rating * weights[code]
            for code in config.questions[dim]
        )

    cia = sum(scores[dim] * config.weights["CIA"][dim] for dim in CIA_DIMENSIONS)
    cia_level = _level(config, "CIA", cia.quantize(Decimal("0.01"), ROUND_HALF_UP))
    poloss_level = _level(config, "POLOSS", scores["P"])

    return Result(
        confidentiality_score=_round(scores["C"]),
        confidentiality_weight_set=sets["C"],
        integrity_score=_round(scores["I"]),
        availability_score=_round(scores["A"]),
        cia_score=_round(cia),
        cia_level=cia_level,
        poloss_score=_round(scores["P"]),
        poloss_weight_set=sets["P"],
        poloss_level=poloss_level,
        category=config.matrix[(cia_level, poloss_level)],
    )


def _weight_set(config: FormulaConfig, dim: str, ratings: Mapping[str, int]) -> str:
    if dim in config.weights:
        return dim
    for code in config.questions[dim]:
        scope = f"{dim}:{code}={config.max_rating}"
        if scope in config.weights and ratings[code] == config.max_rating:
            return scope
    return f"{dim}:TYPE0"


def _level(config: FormulaConfig, kind: str, score: Decimal) -> int:
    for min_score, level in config.thresholds[kind]:
        if score >= min_score:
            return level
    return config.thresholds[kind][-1][1]


def _round(value: Decimal) -> Decimal:
    return value.quantize(SCORE_PLACES, ROUND_HALF_UP)
