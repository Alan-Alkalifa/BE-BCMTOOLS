from dataclasses import dataclass
from datetime import UTC, date, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaFormulaVersion,
    RaLocation,
    RaRating,
    RaSignoff,
    User,
)
from ...models.ra import NOT_APPLICABLE, RATING_INPUTS, RATING_TEXT_FIELDS
from ...schemas.ra import AssessmentCreate, AssessmentUpdate, RatingIn
from ..common import add_years, next_ref_no, reject_duplicates
from .calculator import (
    HazardResult,
    Issue,
    Summary,
    hazard_issues,
    hazard_warnings,
    rate_hazard,
    summarise,
)
from .formula import load_config

ADMIN_ROLE = "BCM.Admin"
HEADER_FIELDS = {
    "period_year",
    "assessment_date",
    "due_date",
    "lic_name",
    "lic_phone",
    "licom_name",
    "licom_phone",
}
COPIED_HEADER_FIELDS = ("lic_name", "lic_phone", "licom_name", "licom_phone")


@dataclass(frozen=True)
class Evaluation:
    results: dict[str, HazardResult]
    issues: dict[str, list[Issue]]
    warnings: dict[str, list[Issue]]
    summary: Summary


def to_stored(value):
    return NOT_APPLICABLE if value == "N/A" else value


def to_api(value):
    return "N/A" if value == NOT_APPLICABLE else value


def list_assessments(
    q: str | None,
    location_id: int | None,
    year: int | None,
    level: str | None,
    page: int,
    per_page: int,
):
    query = db.select(RaAssessment).join(RaAssessment.location)
    if q:
        term = f"%{q}%"
        query = query.where(RaLocation.name.ilike(term) | RaAssessment.ref_no.ilike(term))
    if location_id:
        query = query.where(RaAssessment.location_id == location_id)
    if year:
        query = query.where(RaAssessment.period_year == year)
    if level:
        query = query.where(RaAssessment.highest_residual_level == level)
    query = query.order_by(RaAssessment.updated_at.desc(), RaAssessment.id.desc())
    return db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)


def create(data: AssessmentCreate, version: RaFormulaVersion, user: User | None) -> RaAssessment:
    location = db.session.get(RaLocation, data.location_id)
    if location is None or not location.is_active:
        raise ValidationFailed({"location_id": "Choose an active location."})

    with db.session.no_autoflush:
        assessment = _build(data, version, location, user)
    db.session.add(assessment)
    db.session.commit()
    return assessment


def _build(data: AssessmentCreate, version, location: RaLocation, user: User | None):
    # The location is attached last: attaching it adds the assessment to the session, and a
    # validation error must not leave a half-built assessment behind.
    assessment = RaAssessment(formula_version=version, created_by=user, updated_by=user)
    source = _copy_source(data.copy_from_id, location)
    if source is not None:
        for field in COPIED_HEADER_FIELDS:
            setattr(assessment, field, getattr(source, field))
    _apply_header(assessment, data, data.model_fields_set - {"location_id", "copy_from_id"})
    _check_period(assessment, location.id)
    _apply_due_date(assessment, "due_date" in data.model_fields_set)
    assessment.ref_no = next_ref_no(RaAssessment.ref_no, f"RA-{assessment.period_year}-")
    if data.signoffs is not None:
        _upsert_signoffs(assessment, data.signoffs)
    if source is not None:
        _copy_children(assessment, source)
    recompute(assessment)
    assessment.location = location
    return assessment


def update(assessment: RaAssessment, data: AssessmentUpdate, user: User | None) -> RaAssessment:
    fields = data.model_fields_set
    with db.session.no_autoflush:
        _apply_header(assessment, data, fields - {"signoffs"})
        if "period_year" in fields:
            _check_period(assessment, assessment.location_id)
        if fields & {"assessment_date", "due_date"}:
            _apply_due_date(assessment, "due_date" in fields)
        if data.signoffs is not None:
            _upsert_signoffs(assessment, data.signoffs)
    return _save(assessment, user)


def set_ratings(assessment: RaAssessment, items: list[RatingIn], user: User | None):
    reject_duplicates("ratings", [item.code for item in items])
    hazards = {hazard.code: hazard for hazard in assessment.formula_version.hazards}
    unknown = {
        f"ratings.{item.code}": "Unknown hazard." for item in items if item.code not in hazards
    }
    if unknown:
        raise ValidationFailed(unknown)

    existing = {row.hazard.code: row for row in assessment.ratings}
    for item in items:
        row = existing.get(item.code)
        if row is None:
            row = RaRating(hazard=hazards[item.code])
            assessment.ratings.append(row)
        for field in item.model_fields_set - {"code"}:
            value = getattr(item, field)
            setattr(row, field, to_stored(value) if field in RATING_INPUTS else value)
    recompute(assessment)
    return _save(assessment, user)


def evaluate(assessment: RaAssessment) -> Evaluation:
    """Results, issues and warnings per rated hazard, and the assessment summary."""
    config = load_config(assessment.formula_version)
    results, issues, warnings = {}, {}, {}
    for row in assessment.ratings:
        code = row.hazard.code
        inputs = {name: getattr(row, name) for name in RATING_INPUTS}
        texts = {name: getattr(row, name) for name in RATING_TEXT_FIELDS}
        results[code] = rate_hazard(inputs, config.matrix)
        issues[code] = hazard_issues(inputs, texts, results[code])
        warnings[code] = hazard_warnings(results[code])
    return Evaluation(results, issues, warnings, summarise(config, results, issues))


def recompute(assessment: RaAssessment) -> Evaluation:
    evaluation = evaluate(assessment)
    for row in assessment.ratings:
        result = evaluation.results[row.hazard.code]
        row.gross_probability = result.gross_probability
        row.gross_impact = result.gross_impact
        row.gross_level = result.gross_level
        row.residual_impact = result.residual_impact
        row.residual_level = result.residual_level
    summary = evaluation.summary
    assessment.rated_count = summary.rated
    assessment.highest_gross_level = summary.highest_gross_level
    assessment.highest_residual_level = summary.highest_residual_level
    assessment.calculated_at = datetime.now(UTC).replace(tzinfo=None) if summary.complete else None
    return evaluation


def can_delete(assessment: RaAssessment, entra_oid: str, roles: list[str]) -> bool:
    creator = assessment.created_by
    return ADMIN_ROLE in roles or (creator is not None and creator.entra_oid == entra_oid)


def delete(assessment: RaAssessment) -> None:
    db.session.delete(assessment)
    db.session.commit()


def _save(assessment: RaAssessment, user: User | None) -> RaAssessment:
    assessment.updated_by = user
    db.session.commit()
    return assessment


def _apply_header(assessment: RaAssessment, data, fields: set[str]) -> None:
    for field in fields & HEADER_FIELDS:
        setattr(assessment, field, getattr(data, field))


def _check_period(assessment: RaAssessment, location_id: int) -> None:
    query = db.select(RaAssessment.id).where(
        RaAssessment.location_id == location_id,
        RaAssessment.period_year == assessment.period_year,
    )
    if assessment.id is not None:
        query = query.where(RaAssessment.id != assessment.id)
    if db.session.scalar(query) is not None:
        message = f"This location already has an assessment for {assessment.period_year}."
        raise ValidationFailed({"period_year": message})


def _apply_due_date(assessment: RaAssessment, chosen: bool) -> None:
    """Annual review by default: one year after the assessment date, unless a date is chosen."""
    start: date | None = assessment.assessment_date
    if start is None:
        raise ValidationFailed({"assessment_date": "Required."})
    if not chosen or assessment.due_date is None:
        assessment.due_date = add_years(start, 1)
    elif assessment.due_date < start:
        raise ValidationFailed({"due_date": "Cannot be before the assessment date."})


def _upsert_signoffs(assessment: RaAssessment, items) -> None:
    reject_duplicates("signoffs", [item.role for item in items])
    existing = {row.role: row for row in assessment.signoffs}
    for item in items:
        values = item.model_dump()
        row = existing.get(item.role)
        if row is None:
            assessment.signoffs.append(RaSignoff(**values))
        else:
            for name, value in values.items():
                setattr(row, name, value)


def _copy_source(source_id: int | None, location: RaLocation) -> RaAssessment | None:
    if source_id is None:
        return None
    source = db.session.get(RaAssessment, source_id)
    if source is None or source.location_id != location.id:
        raise ValidationFailed({"copy_from_id": "Choose an earlier assessment of this location."})
    return source


def _copy_children(assessment: RaAssessment, source: RaAssessment) -> None:
    """Ratings, matched by hazard code in case the formula version changed. Contacts,
    occupants, the recovery team and the call tree belong to the location, so all cycles
    already share them."""
    hazards = {hazard.code: hazard for hazard in assessment.formula_version.hazards}
    for row in source.ratings:
        hazard = hazards.get(row.hazard.code)
        if hazard is None:
            continue
        values = {name: getattr(row, name) for name in (*RATING_INPUTS, *RATING_TEXT_FIELDS)}
        assessment.ratings.append(RaRating(hazard=hazard, **values))
