"""Bodies of Administration > RA configuration: versions (hazards and guides, sign-off steps,
statements and notes), the division list and the reminder rules."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.ra import (
    CRITICAL_RATINGS,
    GUIDE_SCALES,
    KINDS,
    MTD_BANDS,
    SIGNER_MODES,
    STEP_CONDITIONS,
)
from ..scca.assessment import EmailText
from .assessment import StepCode
from .types import Long, Name, Schema, text

VersionCode = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=2, max_length=20, pattern=r"^[A-Za-z0-9._-]+$"
    ),
]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
HazardCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Z0-9]{1,8}$")]


class DraftCreate(Schema):
    kind: Literal[KINDS] = "head_office"
    code: VersionCode | None = None
    name: Name | None = None
    notes: Long | None = None


class VersionUpdate(Schema):
    """The draft's name and notes. Its code is given when the draft starts (the next one,
    V.4 then V.5), as SCCA's."""

    name: Label | None = None
    notes: Long | None = None
    renewal_months: int | None = Field(default=None, ge=1, le=120)


class HazardIn(Schema):
    """A hazard (Type of Hazard). Without a code it is new and gets the next free one."""

    code: HazardCode | None = None
    short_name: Label
    name: Annotated[Long, StringConstraints(min_length=1)]


class CategoryIn(Schema):
    """A hazard group. Without a code it is new and gets the next free one."""

    code: HazardCode | None = None
    name: Label
    label: Label
    hazards: list[HazardIn] = Field(min_length=1, max_length=100)


class HazardsIn(Schema):
    categories: list[CategoryIn] = Field(min_length=1, max_length=30)


class GuideIn(Schema):
    rating: int = Field(ge=1, le=5)
    label: text(32) | None = None
    guidance: Annotated[Long, StringConstraints(min_length=1)]


class GuidesIn(Schema):
    guides: dict[Literal[GUIDE_SCALES], list[GuideIn]]


class MitigationExampleIn(Schema):
    area: Label
    example: Annotated[Long, StringConstraints(min_length=1)]


class MitigationExamplesIn(Schema):
    examples: list[MitigationExampleIn] = Field(max_length=100)


class StepIn(Schema):
    """A sign-off step, like SCCA's: its title (`label`, the box heading) and short name (`title`,
    who signs it), whether it is required, who picks the signer, the roles that may sign and its
    box on the report."""

    code: StepCode
    label: Label
    title: Label
    mandatory: bool = True
    signer_mode: Literal[SIGNER_MODES] = "chosen"
    signer_roles: list[text(64)] = Field(default_factory=list, max_length=20)
    report_box: int | None = Field(default=None, ge=1, le=4)
    # always, or building_pending: signs only an RA whose building is new and waiting for
    # approval (such an RA can be submitted only when its version has one).
    condition: Literal[STEP_CONDITIONS] = "always"


class StepsIn(Schema):
    steps: list[StepIn] = Field(min_length=1, max_length=10)


class SignerIn(Schema):
    """The live default or fixed signer of a step (users.id); null clears it."""

    user_id: int | None = None


class TextsIn(Schema):
    """The version's texts. An empty text falls back to the default."""

    type_description: Long | None = None
    hazard_intro: Long | None = None
    signoff_statement_en: Long | None = None
    risk_summary_note_en: Long | None = None
    building_pending_note_en: Long | None = None


class DivisionIn(Schema):
    name: text(255, min_length=1)
    mtd: Literal[MTD_BANDS]
    critical_rating: Literal[CRITICAL_RATINGS]


class DivisionUpdate(Schema):
    name: text(255, min_length=1) = None
    mtd: Literal[MTD_BANDS] = None
    critical_rating: Literal[CRITICAL_RATINGS] = None
    is_active: bool = None


class AssessmentPeriodDates(Schema):
    """One period of the Dates setting: its first and last day, both included."""

    start_date: date | None = None
    end_date: date | None = None


class AssessmentPeriodIn(Schema):
    """RA configuration > Assessment period of one module: when New building and Annual review
    RAs can be started (services/ra/assessment_period.py). The mode and the fields it needs are
    checked there, with a message per field."""

    limit: bool = False
    mode: str = "dates"
    periods: list[AssessmentPeriodDates] | None = None
    # The one period of a frontend that doesn't send `periods`.
    start_date: date | None = None
    end_date: date | None = None
    repeat_yearly: bool = True
    quarters: list[int] = Field(default_factory=lambda: [1, 2, 3, 4], max_length=4)
    # RA Branch only: follow the head office's period.
    same_as_head_office: bool | None = None


class SettingsIn(Schema):
    """The reminder rules, like SCCA's (SccaSettingsIn)."""

    reminders_enabled: bool = True
    reminder_after_days: int = Field(ge=1, le=60)
    reminder_every_days: int = Field(ge=1, le=30)
    escalate_after_days: int = Field(ge=1, le=90)
    extra_escalation_emails: list[EmailText] = Field(default_factory=list, max_length=20)
    renewal_notice_days: list[int] = Field(min_length=1, max_length=6)
    overdue_repeat_days: int = Field(ge=1, le=365)
    window_start_hour: int = Field(ge=0, le=23)
    window_end_hour: int = Field(ge=1, le=24)
    # A declared disaster waiting for approval (any hour): remind every N hours, escalate after M.
    incident_reminder_hours: int = Field(default=1, ge=1, le=24)
    incident_escalate_hours: int = Field(default=4, ge=1, le=72)
