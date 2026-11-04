from collections import defaultdict

from ...extensions import db
from ...models import SccaFormulaVersion
from .calculator import DIMENSIONS, FormulaConfig


def draft_version() -> SccaFormulaVersion | None:
    return db.session.execute(
        db.select(SccaFormulaVersion).filter_by(status="draft").limit(1)
    ).scalar_one_or_none()


def version_by_code(code: str | None) -> SccaFormulaVersion | None:
    if not code:
        return None
    return db.session.execute(
        db.select(SccaFormulaVersion).filter_by(code=code)
    ).scalar_one_or_none()


def active_version() -> SccaFormulaVersion | None:
    return db.session.execute(
        db.select(SccaFormulaVersion)
        .filter_by(status="active")
        .order_by(SccaFormulaVersion.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def load_config(version: SccaFormulaVersion) -> FormulaConfig:
    questions = {dim: [] for dim in DIMENSIONS}
    allowed = {}
    for q in version.questions:
        questions[q.dimension].append(q.code)
        allowed[q.code] = frozenset(o.rating for o in q.options)

    weights = defaultdict(dict)
    for w in version.weights:
        weights[w.scope][w.key] = w.weight

    thresholds = defaultdict(list)
    for t in version.thresholds:
        thresholds[t.kind].append((t.min_score, t.level))
    for rows in thresholds.values():
        rows.sort(reverse=True)

    return FormulaConfig(
        questions=questions,
        allowed_ratings=allowed,
        weights=dict(weights),
        thresholds=dict(thresholds),
        matrix={(m.cia_level, m.poloss_level): m.category for m in version.matrix},
    )
