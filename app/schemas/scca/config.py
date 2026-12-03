"""Bodies of the SCCA configuration admin API (Administration > SCCA configuration)."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.scca import CATEGORIES, NOTE_KINDS, SIGNER_MODES
from ..common import Long, Medium, Name, Schema, text

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
StepCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=40, pattern=r"^[a-z0-9_]+$"),
]
VersionCode = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=2, max_length=20, pattern=r"^[A-Za-z0-9._-]+$"
    ),
]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class DraftCreate(Schema):
    code: VersionCode | None = None
    name: Name | None = None
    notes: Long | None = None


class VersionUpdate(Schema):
    name: Label | None = None
    notes: Long | None = None
    renewal_months: int | None = Field(default=None, ge=1, le=120)


class ListItemIn(Schema):
    code: Code
    label: Label
    report_text: Name | None = None
    active: bool = True
    attrs: dict[str, bool | int | float | str | None] = Field(default_factory=dict)


class ListIn(Schema):
    items: list[ListItemIn] = Field(min_length=1, max_length=100)


class OptionIn(Schema):
    rating: int = Field(ge=1, le=5)
    label: text(32)
    guidance: Long | None = None


class QuestionIn(Schema):
    code: Medium
    component: Label
    label: Label
    question: Annotated[Long, StringConstraints(min_length=1)]
    options: list[OptionIn] = Field(min_length=1, max_length=5)


class QuestionsIn(Schema):
    questions: list[QuestionIn] = Field(min_length=1)


class StepIn(Schema):
    code: StepCode
    title: Label
    short: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    mandatory: bool = True
    signer_mode: Literal[SIGNER_MODES] = "chosen"
    signer_roles: list[text(64)] = Field(default_factory=list, max_length=20)
    excel_box: int | None = Field(default=None, ge=1, le=8)
    comments_all_tabs: bool = False


class StepsIn(Schema):
    steps: list[StepIn] = Field(min_length=1, max_length=20)


class WindowIn(Schema):
    """An assessment window. `key` is sent back for a window that already exists (it keeps the
    campaign the same across versions); a new window has none."""

    key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    reasons: list[Code] = Field(min_length=1, max_length=20)
    starts_on: date
    ends_on: date
    grace_days: int = Field(default=0, ge=0, le=90)
    reminder_days: list[int] = Field(default_factory=lambda: [30, 14, 3], max_length=10)
    due_by: date | None = None
    # Every year on the same days (Q1 each year, say), from this year on.
    repeat_yearly: bool = False


class WindowsIn(Schema):
    windows: list[WindowIn] = Field(max_length=50)


class WeightIn(Schema):
    scope: text(16)
    key: text(8)
    weight: float = Field(ge=0, le=1)


class ThresholdIn(Schema):
    kind: Literal["CIA", "POLOSS"]
    level: int = Field(ge=1, le=5)
    min_score: float = Field(ge=0, le=1)


class MatrixIn(Schema):
    cia_level: int = Field(ge=1, le=5)
    poloss_level: int = Field(ge=1, le=5)
    category: Literal[CATEGORIES]


Hours = float | None


class StandardIn(Schema):
    category: Literal[CATEGORIES]
    mtd: Medium | None = None
    rto: Medium | None = None
    uptime: Medium | None = None
    mtd_from_h: Hours = Field(default=None, ge=0, le=10_000)
    mtd_to_h: Hours = Field(default=None, ge=0, le=10_000)
    rto_from_h: Hours = Field(default=None, ge=0, le=10_000)
    rto_to_h: Hours = Field(default=None, ge=0, le=10_000)
    uptime_min_pct: float | None = Field(default=None, ge=0, le=100)
    # The CIMBN recovery architecture standard block of an SCCA takes these (read-only there).
    ha: Medium | None = None
    dr_capacity: float | None = Field(default=None, ge=0, le=100)
    dr_type: Medium | None = None
    rpo: Medium | None = None


class FormulaIn(Schema):
    """Every part is optional; a part that is sent replaces that part whole."""

    weights: list[WeightIn] | None = None
    thresholds: list[ThresholdIn] | None = None
    matrix: list[MatrixIn] | None = None
    recovery_standards: list[StandardIn] | None = None


class NoteIn(Schema):
    kind: Literal[NOTE_KINDS]
    params: dict = Field(default_factory=dict)


class NotesIn(Schema):
    notes: list[NoteIn] = Field(max_length=50)


class DrIn(Schema):
    """The DR decision tab: any part may be sent; the service checks the merged result."""

    settings: dict | None = None
    catalogue: list[dict] | None = Field(default=None, max_length=20)
    characteristics: dict | None = None


class CalculateDraftIn(Schema):
    ratings: dict[str, int]


class SignerIn(Schema):
    user_id: int | None = None


class StepCommentsIn(Schema):
    comments_all_tabs: bool
