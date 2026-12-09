"""The gaps to explain on an SCCA (they never block Submit), as the Manage gap summary shows them
(frontend `utils/scca-checks.ts` > `sccaGaps`): rating-note warnings, interdependency gaps and
recovery gaps against the business, regulatory and CIMBN standard values. The Excel and PDF
reports print the same list.
"""

from __future__ import annotations

from ...models import SccaAssessment
from . import config as scca_config
from . import dr
from .recovery import interdependency_gaps, recovery_gap_messages, standard_gap_messages

TABS = ("rating", "interdependencies", "recovery")
TAB_LABELS = {"rating": "Rating", "interdependencies": "Interdependencies", "recovery": "Recovery"}
RATING_WORDS = {5: "Critical", 4: "High", 3: "Medium", 2: "Low", 1: "Insignificant"}
CATEGORY_RATING = {"Critical": 5, "Very Important": 4, "Important": 3, "Necessary": 2, "Other": 1}
DEFAULT_NOTES = [
    {"kind": "follows", "params": {"question": "C1", "rating": 5, "then": ["C5", "P4"]}},
    {"kind": "a3", "params": {"question": "A3"}},
    {"kind": "i4", "params": {"question": "I4", "from": [10, 20, 30, 40]}},
]


def interface_rating(count: int, starts=(10, 20, 30, 40)) -> int:
    rating = 1
    for index, start in enumerate(starts):
        if count >= start:
            rating = index + 2
    return rating


def a3_rating(rows: list, cfg) -> int:
    counts = cfg.codes_with("dependency", "counts_for_a3") or {"Full"}
    ratings = []
    for row in rows:
        if row.dependency in counts and row.criticality_category:
            configured = cfg.attr("category", row.criticality_category, "a3_rating")
            ratings.append(
                int(configured)
                if configured is not None
                else CATEGORY_RATING.get(row.criticality_category, 1)
            )
    return max(ratings) if ratings else 1


def rating_warnings(assessment: SccaAssessment, cfg) -> list[str]:
    ratings = {row.question.code: row.rating for row in assessment.answers}
    rows = [row for row in assessment.interdependencies if (row.system_name or "").strip()]
    counted_codes = sorted(cfg.codes_with("dependency", "counts_for_a3"))
    counted = " or ".join(cfg.label("dependency", code) for code in counted_codes) or "Full"
    messages = []
    for note in cfg.notes or DEFAULT_NOTES:
        params = note["params"]
        question = params.get("question")
        if note["kind"] == "follows":
            if ratings.get(question) != params.get("rating"):
                continue
            word = RATING_WORDS.get(params["rating"], str(params["rating"]))
            for code in params.get("then", []):
                if ratings.get(code) is not None and ratings[code] != params["rating"]:
                    messages.append(f"{question} is {word}, so {code} should be {word} too.")
        elif note["kind"] == "a3" and rows:
            suggested = a3_rating(rows, cfg)
            if ratings.get(question) is not None and ratings[question] != suggested:
                messages.append(
                    f"The A3 tab suggests {suggested}: the highest category among applications"
                    f" with a {counted} dependency."
                )
        elif note["kind"] == "i4" and rows:
            suggested = interface_rating(len(rows), params.get("from") or (10, 20, 30, 40))
            if ratings.get(question) is not None and ratings[question] != suggested:
                plural = "" if len(rows) == 1 else "s"
                messages.append(
                    f"The A3 tab lists {len(rows)} interface{plural}, which suggests {suggested}."
                )
    return messages


def _slice(row) -> dict:
    if row is None:
        return {}
    return {
        field: getattr(row, field) or ""
        for field in ("availability_sla", "mtd", "rto", "rpo", "dr_capacity")
    }


def _standard(assessment: SccaAssessment, category: str | None) -> dict | None:
    row = next(
        (s for s in assessment.formula_version.recovery_standards if s.category == category), None
    )
    if row is None:
        return None
    return {
        "mtd": row.mtd,
        "rto": row.rto,
        "uptime": row.uptime,
        "rto_to_h": row.rto_to_h,
        "mtd_to_h": row.mtd_to_h,
        "uptime_min_pct": row.uptime_min_pct,
    }


def gap_list(assessment: SccaAssessment) -> dict[str, list[str]]:
    """{tab: [message, ...]} for the Rating, Interdependencies and Recovery tabs."""
    cfg = scca_config.for_assessment(assessment)
    gaps: dict[str, list[str]] = {tab: [] for tab in TABS}
    gaps["rating"] = rating_warnings(assessment, cfg)

    by_kind = {row.kind: row for row in assessment.recovery_values}
    committed = (by_kind.get("current_it").rto if by_kind.get("current_it") else None) or ""
    for row in sorted(assessment.interdependencies, key=lambda r: (r.direction, r.seq)):
        where = f"{row.system_name or 'An application'} ({row.direction})"
        values = {
            "system_name": row.system_name or "",
            "criticality_category": row.criticality_category,
            "rto": row.rto,
            "rpo": row.rpo,
            "dr_capacity": row.dr_capacity,
            "dependency": row.dependency,
            "workaround": row.workaround,
        }
        auto = interdependency_gaps(values, committed, cfg)
        if auto:
            gaps["interdependencies"].append(f"{where}: {auto}")
        if (row.gaps_note or "").strip():
            gaps["interdependencies"].append(f"{where}, noted: {row.gaps_note.strip()}")

    category = assessment.final_category or assessment.computed_category
    it, business = _slice(by_kind.get("current_it")), _slice(by_kind.get("business"))
    gaps["recovery"] = recovery_gap_messages(
        it, business, _slice(by_kind.get("regulatory")), cfg
    ) + standard_gap_messages(category, it, business, _standard(assessment, category))
    final = by_kind.get("final")
    gaps["recovery"] += dr.gap_messages(
        assessment, final.rto if final else None, final.dr_capacity if final else None
    )
    return gaps


def gap_lines(assessment: SccaAssessment) -> list[str]:
    """The gaps as one list, each line prefixed with its tab."""
    return [
        f"{TAB_LABELS[tab]}: {message}"
        for tab, messages in gap_list(assessment).items()
        for message in messages
    ]
