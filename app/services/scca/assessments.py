from collections import Counter
from datetime import UTC, date, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    SccaAnswer,
    SccaAssessment,
    SccaFormulaVersion,
    SccaInterdependency,
    SccaRecoveryValue,
    SccaSignoff,
    User,
)
from ...models.scca import CATEGORIES
from ...schemas.scca import (
    AnswerIn,
    AssessmentCreate,
    AssessmentUpdate,
    InterdependencyIn,
)
from .calculator import FormulaConfig, calculate, validate_ratings
from .formula import load_config
from .recovery import (
    interdependency_gaps,
    validate_interdependencies,
    validate_recovery_values,
)

ADMIN_ROLE = "BCM.Admin"
CHILD_FIELDS = {"answers", "interdependencies", "recovery_values", "signoffs"}
LOCKED_FIELDS = {"assessor", "ref_no"}
APPLICATION_FIELDS = {
    "application_code",
    "application_name",
    "assessment_reason",
    "assessment_date",
    "application_owner",
    "it_support",
    "business_stakeholders",
    "deployment_model",
    "customer_facing",
    "business_days",
    "business_hours",
}
RESULT_FIELDS = (
    "confidentiality_score",
    "confidentiality_weight_set",
    "integrity_score",
    "availability_score",
    "cia_score",
    "cia_level",
    "poloss_score",
    "poloss_weight_set",
    "poloss_level",
)
CATEGORY_RANK = {category: rank for rank, category in enumerate(reversed(CATEGORIES))}


def list_assessments(q: str | None, category: str | None, page: int, per_page: int):
    query = db.select(SccaAssessment)
    if q:
        term = f"%{q}%"
        query = query.where(
            SccaAssessment.application_name.ilike(term)
            | SccaAssessment.application_code.ilike(term)
            | SccaAssessment.ref_no.ilike(term)
        )
    if category:
        query = query.where(SccaAssessment.final_category == category)
    query = query.order_by(SccaAssessment.updated_at.desc(), SccaAssessment.id.desc())
    return db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)


def create(
    data: AssessmentCreate, version: SccaFormulaVersion, user: User | None
) -> SccaAssessment:
    assessment = SccaAssessment(formula_version=version, created_by=user, updated_by=user)
    config = load_config(version)

    _apply_fields(assessment, data)
    _assign_creator(assessment, user)
    _apply_due_date(assessment, required=True)
    assessment.ref_no = _next_ref_no(assessment.assessment_date or date.today())
    _upsert_answers(assessment, data.answers, config)
    validate_interdependencies(data.interdependencies)
    _replace_interdependencies(assessment, data.interdependencies)
    _recompute(assessment, config)
    _validate_override(assessment)

    db.session.add(assessment)
    db.session.commit()
    return assessment


def update(assessment: SccaAssessment, data: AssessmentUpdate, user: User | None) -> SccaAssessment:
    _apply_fields(assessment, data)
    if APPLICATION_FIELDS & data.model_fields_set:
        _apply_due_date(assessment, required=True)
    _recompute(assessment, load_config(assessment.formula_version))
    _validate_override(assessment)
    return _save(assessment, user)


def set_answers(
    assessment: SccaAssessment, answers: list[AnswerIn], user: User | None
) -> SccaAssessment:
    config = load_config(assessment.formula_version)
    _upsert_answers(assessment, answers, config)
    _recompute(assessment, config)
    return _save(assessment, user)


def set_interdependencies(
    assessment: SccaAssessment, items: list[InterdependencyIn], user: User | None
) -> SccaAssessment:
    validate_interdependencies(items)
    _replace_interdependencies(assessment, items)
    return _save(assessment, user)


def can_delete(assessment: SccaAssessment, entra_oid: str, roles: list[str]) -> bool:
    creator = assessment.created_by
    return ADMIN_ROLE in roles or (creator is not None and creator.entra_oid == entra_oid)


def delete(assessment: SccaAssessment) -> None:
    db.session.delete(assessment)
    db.session.commit()


def _save(assessment: SccaAssessment, user: User | None) -> SccaAssessment:
    assessment.updated_by = user
    db.session.commit()
    return assessment


def _apply_fields(assessment: SccaAssessment, data: AssessmentUpdate) -> None:
    for field in data.model_fields_set - CHILD_FIELDS - LOCKED_FIELDS:
        setattr(assessment, field, getattr(data, field))
    if data.recovery_values is not None:
        validate_recovery_values(data.recovery_values)
        _upsert_children(
            assessment, "recovery_values", data.recovery_values, SccaRecoveryValue, "kind"
        )
        _refresh_interdependency_gaps(assessment)
    if data.signoffs is not None:
        _upsert_children(assessment, "signoffs", data.signoffs, SccaSignoff, "role")
    if assessment.override_type is None:
        assessment.override_category = None


def _upsert_children(assessment: SccaAssessment, field: str, items: list, model, key: str) -> None:
    _reject_duplicates(field, [getattr(item, key) for item in items])
    rows = getattr(assessment, field)
    existing = {getattr(row, key): row for row in rows}
    for item in items:
        values = item.model_dump()
        row = existing.get(values[key])
        if row is None:
            rows.append(model(**values))
        else:
            for name, value in values.items():
                setattr(row, name, value)


def _upsert_answers(
    assessment: SccaAssessment, answers: list[AnswerIn], config: FormulaConfig
) -> None:
    _reject_duplicates("answers", [a.code for a in answers])
    errors = validate_ratings(config, {a.code: a.rating for a in answers})
    if errors:
        raise ValidationFailed({f"answers.{code}": msg for code, msg in errors.items()})

    questions = {q.code: q for q in assessment.formula_version.questions}
    existing = {row.question.code: row for row in assessment.answers}
    for answer in answers:
        row = existing.get(answer.code)
        if row is None:
            row = SccaAnswer(question=questions[answer.code])
            assessment.answers.append(row)
        row.rating = answer.rating
        if "justification" in answer.model_fields_set:
            row.justification = answer.justification


def _committed_rto(assessment: SccaAssessment) -> str | None:
    return next(
        (row.rto for row in assessment.recovery_values if row.kind == "current_it"),
        None,
    )


def _interdependency_gap_values(row: SccaInterdependency) -> dict:
    return {
        "system_name": row.system_name,
        "criticality_category": row.criticality_category,
        "rto": row.rto,
        "rpo": row.rpo,
        "dr_capacity": row.dr_capacity,
        "dependency": row.dependency,
        "workaround": row.workaround,
    }


def _refresh_interdependency_gaps(assessment: SccaAssessment) -> None:
    committed_rto = _committed_rto(assessment)
    for row in assessment.interdependencies:
        row.gaps = interdependency_gaps(_interdependency_gap_values(row), committed_rto)


def _replace_interdependencies(assessment: SccaAssessment, items: list[InterdependencyIn]) -> None:
    committed_rto = _committed_rto(assessment)
    seq = Counter()
    rows = []
    for item in items:
        seq[item.direction] += 1
        values = item.model_dump()
        values["gaps"] = interdependency_gaps(values, committed_rto)
        rows.append(SccaInterdependency(seq=seq[item.direction], **values))
    assessment.interdependencies = rows


def _recompute(assessment: SccaAssessment, config: FormulaConfig) -> None:
    ratings = {row.question.code: row.rating for row in assessment.answers}
    result = calculate(config, ratings)
    for field in RESULT_FIELDS:
        setattr(assessment, field, getattr(result, field) if result else None)
    assessment.computed_category = result.category if result else None
    assessment.calculated_at = datetime.now(UTC).replace(tzinfo=None) if result else None
    assessment.final_category = (
        assessment.override_category if assessment.override_type else assessment.computed_category
    )


def _assign_creator(assessment: SccaAssessment, user: User | None) -> None:
    assessment.assessor = (user.display_name if user and user.display_name else None) or (
        user.email if user else None
    )


def _add_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def _apply_due_date(assessment: SccaAssessment, required: bool) -> None:
    errors = {}
    if required:
        checks = {
            "application_code": assessment.application_code,
            "application_name": assessment.application_name,
            "assessment_reason": assessment.assessment_reason,
            "assessment_date": assessment.assessment_date,
            "application_owner": assessment.application_owner,
            "it_support": assessment.it_support,
            "business_stakeholders": assessment.business_stakeholders,
            "deployment_model": assessment.deployment_model,
            "customer_facing": assessment.customer_facing,
            "business_days": assessment.business_days,
            "business_hours": assessment.business_hours,
        }
        for field, value in checks.items():
            if value is None or value == "":
                errors[field] = "Required."
    if errors:
        raise ValidationFailed(errors)
    if not assessment.assessment_date or not assessment.assessment_reason:
        return

    standard = _add_years(assessment.assessment_date, 2)
    if assessment.assessment_reason != "system_change":
        assessment.due_date = standard
        return
    chosen = assessment.due_date
    if chosen is None:
        raise ValidationFailed(
            {"due_date": "Required for a system change. It can be sooner than 2 years."}
        )
    if chosen < assessment.assessment_date:
        raise ValidationFailed({"due_date": "Cannot be before the assessment date."})
    if chosen > standard:
        raise ValidationFailed(
            {"due_date": "Cannot be later than 2 years after the assessment date."}
        )
    assessment.due_date = chosen


def _next_ref_no(on: date) -> str:
    prefix = f"SCCA-{on.year}-"
    latest = db.session.scalar(
        db.select(SccaAssessment.ref_no)
        .where(SccaAssessment.ref_no.like(f"{prefix}%"))
        .order_by(SccaAssessment.ref_no.desc())
        .limit(1)
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


def _validate_override(assessment: SccaAssessment) -> None:
    kind = assessment.override_type
    if kind is None:
        return
    errors = {}
    if not assessment.override_category:
        errors["override_category"] = f"Required for a {kind}."
    if not assessment.justification:
        errors["justification"] = f"Required for a {kind}."
    if not assessment.cim_ref_no:
        errors["cim_ref_no"] = "Required for an upgrade or downgrade."

    computed = assessment.computed_category
    if assessment.override_category and computed:
        change = CATEGORY_RANK[assessment.override_category] - CATEGORY_RANK[computed]
        if (kind == "upgrade" and change <= 0) or (kind == "downgrade" and change >= 0):
            direction = "higher" if kind == "upgrade" else "lower"
            errors["override_category"] = f"Must be {direction} than {computed}."
    if errors:
        raise ValidationFailed(errors)


def _reject_duplicates(field: str, keys: list[str]) -> None:
    duplicates = sorted(key for key, count in Counter(keys).items() if count > 1)
    if duplicates:
        raise ValidationFailed({field: f"Duplicate entries: {', '.join(duplicates)}."})
