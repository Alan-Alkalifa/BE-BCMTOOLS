"""Administration > Applications."""

from typing import Annotated

from pydantic import StringConstraints

from ..common import Name, Schema, Short, text

Code = Annotated[Short, StringConstraints(min_length=1)]
Description = text(2_000)


class ApplicationCreate(Schema):
    application_code: Code
    application_name: Annotated[Name, StringConstraints(min_length=1)]
    category: Short | None = None
    rto_hours: text(8) | None = None
    rpo: text(8) | None = None
    description: Description | None = None
    directorate: Name | None = None
    is_active: bool = True


class ApplicationUpdate(Schema):
    """Fields omitted from the body are left unchanged."""

    application_code: Code | None = None
    application_name: Annotated[Name, StringConstraints(min_length=1)] | None = None
    category: Short | None = None
    rto_hours: text(8) | None = None
    rpo: text(8) | None = None
    description: Description | None = None
    directorate: Name | None = None
    is_active: bool | None = None
