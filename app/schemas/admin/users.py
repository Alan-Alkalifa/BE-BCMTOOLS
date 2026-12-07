"""Administration > Users."""

from typing import Annotated

from pydantic import Field, StringConstraints

from ..auth.account import Email, Secret
from ..common import Medium, Name, Schema, text


class UserFields(Schema):
    display_name: Name | None = None
    given_name: Name | None = None
    surname: Name | None = None
    job_title: Name | None = None
    department: Name | None = None
    company_name: Name | None = None
    office_location: Name | None = None
    employee_id: Medium | None = None
    mobile_phone: Medium | None = None
    preferred_language: text(32) | None = None
    is_active: bool | None = None
    directorate: Name | None = None
    sub_directorate: Name | None = None
    org_group: Name | None = None
    division: Name | None = None
    org_level: text(16) | None = None
    city: text(128) | None = None  # type: ignore[valid-type]  # pydantic's str
    province: text(128) | None = None  # type: ignore[valid-type]  # pydantic's str
    district: text(128) | None = None  # type: ignore[valid-type]  # pydantic's str
    supervisor_nip: Medium | None = None
    supervisor_name: Name | None = None
    supervisor_email: Name | None = None


class UserCreate(UserFields):
    email: Email
    display_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    role_ids: list[int] = Field(default_factory=list)
    password: Secret | None = None


class UserUpdate(UserFields):
    email: Email | None = None
    role_ids: list[int] | None = None


class PasswordResetIn(Schema):
    password: Secret | None = None
