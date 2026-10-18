from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..models.scca import (
    ASSESSMENT_REASONS,
    BUSINESS_DAYS,
    BUSINESS_HOURS,
    CATEGORIES,
    DEPENDENCIES,
    DEPLOYMENT_MODELS,
    DIRECTIONS,
    OVERRIDE_TYPES,
    RECOVERY_KINDS,
    SIGNOFF_ROLES,
)

Category = Literal[CATEGORIES]


def text(max_length: int | None = None):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=max_length)]


Short = text(32)
Medium = text(64)
Name = text(255)
Long = text(20_000)


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AnswerIn(Schema):
    code: Medium
    rating: int = Field(ge=1, le=5)
    justification: Long | None = None


class AnswersIn(Schema):
    answers: list[AnswerIn]


class CalculateIn(Schema):
    ratings: dict[str, int]


class InterdependencyIn(Schema):
    direction: Literal[DIRECTIONS]
    system_name: Annotated[Name, StringConstraints(min_length=1)]
    criticality_category: Category | None = None
    rto: Medium | None = None
    rpo: Medium | None = None
    dr_capacity: Short | None = None
    processing_mode: Medium | None = None
    dependency: Literal[DEPENDENCIES] | None = None
    workaround: Long | None = None
    gaps: Long | None = None


class InterdependenciesIn(Schema):
    interdependencies: list[InterdependencyIn]


class RecoveryValueIn(Schema):
    kind: Literal[RECOVERY_KINDS]
    availability_sla: Short | None = None
    mtd: Medium | None = None
    rto: Medium | None = None
    rpo: Medium | None = None
    ha: Medium | None = None
    dr_capacity: Short | None = None
    instance_type: Short | None = None
    dr_type: Short | None = None


class SignoffIn(Schema):
    role: Literal[SIGNOFF_ROLES]
    name: Name | None = None
    designation: Name | None = None
    sub_dir: Name | None = None


class AssessmentUpdate(Schema):
    """Fields omitted from the body are left unchanged."""

    application_code: Medium | None = None
    application_name: Annotated[Name, StringConstraints(min_length=1)] = None
    application_description: Long | None = None
    assessment_reason: Literal[ASSESSMENT_REASONS] | None = None
    assessment_date: date | None = None
    due_date: date | None = None
    application_owner: Name | None = None
    it_support: Name | None = None
    business_stakeholders: Long | None = None
    assessor: Name | None = None

    country: Medium | None = None
    vendor_name: Name | None = None
    deployment_model: Literal[DEPLOYMENT_MODELS] | None = None
    customer_facing: bool | None = None
    business_days: Literal[BUSINESS_DAYS] | None = None
    business_hours: Literal[BUSINESS_HOURS] | None = None

    override_type: Literal[OVERRIDE_TYPES] | None = None
    override_category: Category | None = None
    justification: Long | None = None
    cim_ref_no: Medium | None = None

    recovery_values: list[RecoveryValueIn] | None = None
    signoffs: list[SignoffIn] | None = None


class AssessmentCreate(AssessmentUpdate):
    application_name: Annotated[Name, StringConstraints(min_length=1)]
    answers: list[AnswerIn] = []
    interdependencies: list[InterdependencyIn] = []
