"""Schemas for BIANCA assessment windows configuration and window exceptions."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ..common import Schema

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
OrgPart = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
SubDirPart = Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]
ReasonCode = Literal["new_group", "annual_review"]
Availability = Literal["all_year", "windows"]


class BiancaExceptionCreate(Schema):
    """Open one Group for one reason outside the assessment windows until `ends_on`."""

    reason: ReasonCode
    directorate: OrgPart
    sub_directorate: SubDirPart = ""
    org_group: OrgPart
    ends_on: date
    note: Note


class BiancaExceptionUpdate(Schema):
    """Extend or shorten a window exception, or update its justification note."""

    ends_on: date | None = None
    note: Note | None = None


class BiancaWindowIn(Schema):
    """One assessment window of a BIA configuration version."""

    key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    reasons: list[ReasonCode] = Field(min_length=1, max_length=10)
    starts_on: date
    ends_on: date
    grace_days: int = Field(default=0, ge=0, le=90)
    reminder_days: list[int] = Field(default_factory=lambda: [30, 14, 3], max_length=10)
    due_by: date | None = None
    repeat_yearly: bool = False


class BiancaWindowsIn(Schema):
    """Assessment windows and per-reason availability rules of a draft configuration version."""

    window_reasons: dict[ReasonCode, Availability] | None = None
    windows: list[BiancaWindowIn] = Field(default_factory=list, max_length=40)
