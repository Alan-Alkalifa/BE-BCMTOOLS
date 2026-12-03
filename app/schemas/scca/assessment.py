from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.scca import CATEGORIES, COMMENT_TABS, DIRECTIONS, OVERRIDE_TYPES, RECOVERY_KINDS
from ..common import Medium, Name, Schema, Short, text

# Long SCCA text (descriptions, justifications, workarounds, gap notes, comments, notes): the
# forms show a counter up to this many characters.
Long = text(2_000)

# The choice lists (reasons, deployment models, business days and hours, dependencies, ...)
# and the sign-off steps come from the SCCA's configuration version, so these fields are
# plain codes here and the services check them against that version (services/scca/config.py).

Category = Literal[CATEGORIES]


class AnswerIn(Schema):
    code: Medium
    rating: int = Field(ge=1, le=5)
    justification: Long | None = None


class AnswersIn(Schema):
    answers: list[AnswerIn]


class CalculateIn(Schema):
    ratings: dict[str, int]
    # Optional: also run the DR Decision Tree for the category (the Recovery tab's live panel).
    dr_alt_process: bool | None = None
    dr_business_accepts: bool | None = None


class InterdependencyIn(Schema):
    direction: Literal[DIRECTIONS]
    # The application from the application master; its name is stored as `system_name`.
    application_id: int | None = None
    system_name: Name | None = None
    criticality_category: Category | None = None
    rto: Medium | None = None
    rpo: Medium | None = None
    dr_capacity: Short | None = None
    processing_mode: Medium | None = None
    dependency: Medium | None = None
    workaround: Long | None = None
    # Worked out by the app; any value sent is replaced.
    gaps: text(20_000) | None = None
    gaps_note: Long | None = None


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
    """Pick a user for a sign-off step (null clears it). Name, designation and
    sub-directorate come from the user's directory profile."""

    role: text(40)
    user_id: int | None = None


class DecisionIn(Schema):
    note: Long | None = None


class CommentIn(Schema):
    tab: Literal[COMMENT_TABS]
    body: Annotated[Long, StringConstraints(min_length=1)]


class AssessmentUpdate(Schema):
    """Fields omitted from the body are left unchanged."""

    # The application master row (Annual review, System change). A New application types its
    # code and name instead.
    application_id: int | None = None
    application_code: Short | None = None
    application_name: Annotated[Name, StringConstraints(min_length=1)] = None
    application_description: Long | None = None
    assessment_reason: Medium | None = None
    assessment_date: date | None = None
    due_date: date | None = None
    # New application: when it goes live (required before Submit, not in the past).
    planned_go_live: date | None = None
    application_owner: Name | None = None
    it_support: Name | None = None
    business_stakeholders: Long | None = None
    assessor: Name | None = None
    contributor_id: int | None = None

    country: Medium | None = None
    vendor_name: Name | None = None
    deployment_model: Short | None = None
    customer_facing: bool | None = None
    business_days: Medium | None = None
    business_hours: Medium | None = None

    override_type: Literal[OVERRIDE_TYPES] | None = None
    override_category: Category | None = None
    justification: Long | None = None
    cim_ref_no: Medium | None = None

    # DR Decision Tree answers (Recovery tab, draft only).
    dr_alt_process: bool | None = None
    dr_alt_process_note: Long | None = None
    dr_business_accepts: bool | None = None
    dr_accept_note: Long | None = None
    dr_accepted_by: Name | None = None

    recovery_values: list[RecoveryValueIn] | None = None
    signoffs: list[SignoffIn] | None = None


class AssessmentCreate(AssessmentUpdate):
    application_name: Annotated[Name, StringConstraints(min_length=1)]
    answers: list[AnswerIn] = []
    interdependencies: list[InterdependencyIn] = []


EmailText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]


class GenerateIn(Schema):
    """Monitoring > Renewals > Generate annual review: the last final SCCAs and, optionally, one
    contributor."""

    assessment_ids: list[int] = Field(min_length=1, max_length=200)
    contributor_id: int | None = None


class BulkNudgeIn(Schema):
    assessment_ids: list[int] = Field(min_length=1, max_length=200)


class ReassignIn(Schema):
    user_id: int
    reason: Long | None = None


class SccaSettingsIn(Schema):
    reminders_enabled: bool = True
    reminder_after_days: int = Field(ge=1, le=60)
    reminder_every_days: int = Field(ge=1, le=30)
    escalate_after_days: int = Field(ge=1, le=90)
    extra_escalation_emails: list[EmailText] = Field(default_factory=list, max_length=20)
    escalate_to_supervisor: bool = True
    renewal_notice_days: list[int] = Field(min_length=1, max_length=6)
    overdue_repeat_days: int = Field(ge=1, le=365)
    window_start_hour: int = Field(ge=0, le=23)
    window_end_hour: int = Field(ge=1, le=24)
