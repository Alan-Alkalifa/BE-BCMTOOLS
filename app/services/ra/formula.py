from ...extensions import db
from ...models import RaFormulaVersion
from .calculator import RiskConfig


def active_version() -> RaFormulaVersion | None:
    return db.session.execute(
        db.select(RaFormulaVersion)
        .filter_by(is_active=True)
        .order_by(RaFormulaVersion.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def load_config(version: RaFormulaVersion) -> RiskConfig:
    return RiskConfig(
        hazards=tuple(hazard.code for hazard in version.hazards),
        matrix={(m.probability, m.impact): m.level for m in version.matrix},
    )
