"""Bodies of the SCCA window exceptions API (SCCA > Window exceptions)."""

from datetime import date
from typing import Annotated

from pydantic import StringConstraints

from ..common import Schema

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
AppName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class ExceptionCreate(Schema):
    """One application, one reason, until `ends_on`. A New application not in the application
    list yet is named by its code and name instead of `application_id`."""

    reason: Reason
    application_id: int | None = None
    application_code: Code | None = None
    application_name: AppName | None = None
    ends_on: date
    note: Note


class ExceptionUpdate(Schema):
    """Extend or shorten an exception, or change its note."""

    ends_on: date | None = None
    note: Note | None = None


class ExceptionRevoke(Schema):
    """Why the exception ends now (optional on the API; the Control Center asks for it)."""

    note: Note | None = None
