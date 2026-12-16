"""BIANCA request bodies: a BIA's header (Sign Off Page, RA Questionnaire, the notes under the
tables) and its business functions (Part 1 to Part 4).

A draft may be saved incomplete, so every field is optional here and only checks what a value
is allowed to be (a list choice, a range, a length). That the BIA is complete is a separate
check (services/bianca/completeness.py), made when it is submitted or uploaded.
"""

import math
import re
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from ...models.bianca import constants as c
from ..common import Medium, Name, Schema, text

# A BIA's free texts (justifications, descriptions, strategies...): 500 characters, as BCM set it
# (MoM 26 Nov); the form counts them down.
Long = text(500)
Count = Field(default=None, ge=0, le=1_000_000)

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

Percent = text(8)
Capacity = text(8)
DependencyMtd = text(16)
YesNo = text(3)


def _periods(values, low: float, high: float | None, kind: type):
    if values is None:
        return None
    if not 1 <= len(values) <= 24:
        raise ValueError("Give between 1 and 24 period values.")
    for value in values:
        if value is None:
            continue
        if not math.isfinite(value) or value < low or (high is not None and value > high):
            limit = f"between {low:g} and {high:g}" if high is not None else f"{low:g} or more"
            raise ValueError(f"Must be {limit}.")
        if kind is int and int(value) != value:
            raise ValueError("Must be a whole number.")
    return [None if v is None else kind(v) for v in values]


class ItDependencyIn(Schema):
    """Part 2a: one IT application system. Either a system of the application master
    (`application_id`; its RTO and RPO are taken from the master), a system typed in under
    Others (`is_other`, with its own RTO and RPO), or "NA" (`application_name` NA)."""

    application_id: int | None = None
    application_name: Name | None = None
    is_other: bool = False
    rto: Medium | None = None
    rpo: Medium | None = None
    workaround: YesNo | None = None
    backlog_hours: float | None = Field(default=None, ge=0, le=100_000)
    system_usage: text(32) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    gaps: Long | None = None


class DependencyIn(Schema):
    """Part 2b: one row of internal and external critical dependencies."""

    up_name: Name | None = None
    up_capacity: Capacity | None = None
    up_mtd: DependencyMtd | None = None
    up_sla: Medium | None = None
    up_outsourced: YesNo | None = None
    up_material: YesNo | None = None
    down_name: Name | None = None
    down_capacity: Capacity | None = None
    down_mtd: DependencyMtd | None = None
    down_sla: Medium | None = None
    down_outsourced: YesNo | None = None
    down_material: YesNo | None = None
    # Asked when the capacity is lower or the MTD longer than the function's.
    up_justification: Long | None = None
    down_justification: Long | None = None


class FunctionIn(Schema):
    name: Name
    # Looked up from Master business function: the master row (its name replaces `name`).
    lookup_master_id: int | None = None
    # Part 1: eight values each, one per period (constants.PERIODS); null = left empty.
    loss: list[float | None] | None = None
    regulatory_scores: list[int | None] | None = None
    customer_scores: list[int | None] | None = None
    suggested_mtd: text(16) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    # Part 2a
    expected_mtd: text(16) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    it_dependencies: list[ItDependencyIn] = Field(default_factory=list, max_length=c.MAX_IT_SYSTEMS)
    # Part 2b
    planned_capacity: Percent | None = None
    dependencies: list[DependencyIn] = Field(default_factory=list, max_length=c.MAX_DEPENDENCY_ROWS)
    # Part 3
    total_staff: int | None = Count
    staff_required: int | None = Count
    recovery_level: Percent | None = None
    prioritization_strategy: Long | None = None
    outstanding_strategy: Long | None = None
    alt_site_strategy: text(128) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    seats_current: int | None = Count
    seats_required: int | None = Count
    res_pc: int | None = Count
    res_phone: int | None = Count
    res_fax: int | None = Count
    res_copier: int | None = Count
    res_others: Long | None = None
    vital_record: Long | None = None
    vital_record_location: Long | None = None
    # Part 4
    description: Long | None = None
    frequency: text(64) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    critical_timings: Long | None = None
    critical_activity: Long | None = None

    @field_validator("loss")
    @classmethod
    def _loss(cls, values):
        return _periods(values, 0, 1e15, float)

    @field_validator("regulatory_scores", "customer_scores")
    @classmethod
    def _scores(cls, values):
        return _periods(values, min(c.SCORES), max(c.SCORES), int)


class AlternateIn(Schema):
    """An Alternate BCM Coordinator: picked from the user directory (`user_id`; the directory's
    details then replace these), or named by an Excel upload."""

    user_id: int | None = None
    name: Name | None = None
    nik: Medium | None = None
    phone: Medium | None = None
    phone_2: Medium | None = None
    email: Medium | None = None


class AssessmentIn(Schema):
    """A BIA's content. On update, only the fields sent change; `functions`, when sent,
    replaces the whole list (the order is the Part 1 order, at most 30)."""

    # Sign Off Page, section A. The organisation is picked from the database (users' HR
    # fields: Directorate > Sub Directorate > Group); left out on create, it is the user's own.
    directorate: Name | None = None
    sub_directorate: Name | None = None
    org_group: Name | None = None
    config_version_id: int | None = Field(default=None, gt=0)
    personnel_counts: (
        dict[str, Annotated[int, Field(strict=True, ge=0, le=1_000_000)] | None] | None
    ) = None
    personnel_notes: dict[str, text(2_000) | None] | None = None  # type: ignore[valid-type]  # pydantic constrained type
    signoff_users: dict[str, int | None] | None = None
    group_description: Long | None = None
    main_location_id: int | None = None
    main_location_mode: Literal["work_from_home", "hyspace"] | None = None
    main_floor: Name | None = None
    alt_location_id: int | None = None
    alt_location_mode: Literal["work_from_home", "hyspace"] | None = None
    alt_floor: Name | None = None
    recovery_strategy: Long | None = None
    # Picked from the user directory (/bianca/people); the user's name, NIK, phone and email
    # then replace what is sent, except what the directory has nothing for. Null: typed.
    bcm_coordinator_id: int | None = None
    bcm_alternate_id: int | None = None
    bcm_coordinator: Name | None = None
    bcm_coordinator_nik: Medium | None = None
    bcm_coordinator_phone: Medium | None = None
    bcm_coordinator_phone_2: Medium | None = None
    bcm_coordinator_email: Medium | None = None
    bcm_alternate: Name | None = None
    bcm_alternate_nik: Medium | None = None
    bcm_alternate_phone: Medium | None = None
    bcm_alternate_phone_2: Medium | None = None
    bcm_alternate_email: Medium | None = None
    # Optional, as many as the Group names (the first is also bcm_alternate_*). Sent: replaces
    # the list.
    bcm_alternates: list[AlternateIn] | None = Field(default=None, max_length=10)
    ra_considers_bc: bool | None = None
    ra_tools: Long | None = None
    ra_controls_included: bool | None = None
    ra_justification: Long | None = None
    # RA Questionnaire
    staff_senior: int | None = Count
    staff_middle: int | None = Count
    staff_manager: int | None = Count
    staff_non_staff: int | None = Count
    staff_others: int | None = Count
    staff_others_note: Name | None = None
    ra_completed: bool | None = None
    # Notes under the tables
    loss_formula: Long | None = None
    justification_regulatory: Long | None = None
    justification_customer: Long | None = None
    justification_rto: Long | None = None
    justification_dependency: Long | None = None
    # As many functions as the Group has (the Excel template has rows for 30); the bound only
    # keeps a request to a sane size.
    functions: list[FunctionIn] | None = Field(default=None, max_length=c.MAX_FUNCTIONS_WEB)

    @field_validator("bcm_coordinator_email", "bcm_alternate_email")
    @classmethod
    def _email(cls, value):
        if value is None or not value.strip():
            return None
        if not _EMAIL.fullmatch(value.strip()):
            raise ValueError("Enter a valid email address.")
        return value.strip()


class DecisionIn(Schema):
    """Approve (an optional note) or return for changes (the reason is required)."""

    note: text(2_000) | None = None  # type: ignore[valid-type]  # pydantic constrained type


class ReassignIn(Schema):
    """Hand the current (or admin-selected) approval step to another user, with a reason."""

    user_id: int
    reason: Medium
    role: str | None = None


class BulkNudgeIn(Schema):
    """Send a reminder to the current approver of each selected BIA or Shared BIA."""

    assessment_ids: list[int] = Field(default_factory=list, max_length=100)
    shared_link_ids: list[int] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _non_empty(self) -> Self:
        if not self.assessment_ids and not self.shared_link_ids:
            raise ValueError("Choose at least one BIA to remind.")
        if len(self.assessment_ids) + len(self.shared_link_ids) > 100:
            raise ValueError("Select at most 100 BIAs at once.")
        return self


class EmailActionIn(Schema):
    """Confirm an email-link BIA approval or return decision without a browser session."""

    token: str = Field(min_length=16, max_length=2048)
    action: Literal["approve", "reject"] | None = None
    note: text(2_000) | None = None  # type: ignore[valid-type]  # pydantic constrained type
