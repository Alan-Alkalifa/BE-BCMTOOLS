"""Bodies of Administration > RA configuration: versions (hazards and guides, sign-off roles,
statements and notes), the division list and the reminder rules."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.ra import CRITICAL_RATINGS, GUIDE_SCALES, KINDS, MTD_BANDS
from ..scca.assessment import EmailText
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
    name: Label | None = None
    notes: Long | None = None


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


class RoleIn(Schema):
    role: text(40, min_length=1)
    label: Label
    title: Label


class RolesIn(Schema):
    roles: list[RoleIn] = Field(min_length=1, max_length=10)


class TextsIn(Schema):
    """The version's texts. An empty text falls back to the default."""

    type_description: Long | None = None
    hazard_intro: Long | None = None
    instructions: Long | None = None
    signoff_statement: Long | None = None
    signoff_statement_en: Long | None = None
    risk_summary_note: Long | None = None
    risk_summary_note_en: Long | None = None


class DivisionIn(Schema):
    name: text(255, min_length=1)
    mtd: Literal[MTD_BANDS]
    critical_rating: Literal[CRITICAL_RATINGS]


class DivisionUpdate(Schema):
    name: text(255, min_length=1) = None
    mtd: Literal[MTD_BANDS] = None
    critical_rating: Literal[CRITICAL_RATINGS] = None
    is_active: bool = None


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
