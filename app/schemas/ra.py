from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..models.ra import CALL_TREE_LEVELS, CONTACT_KINDS, KINDS, RECOVERY_TEAMS, SIGNOFF_ROLES


def text(max_length: int | None = None, min_length: int = 0):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=max_length, min_length=min_length),
    ]


Short = text(32)
Medium = text(64)
Name = text(255)
Long = text(20_000)
Required = text(255, min_length=1)

Count = Annotated[int, Field(ge=0, le=100_000)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]

# "N/A" (not applicable), 1-5, or null while not filled in yet.
Rating = Literal["N/A"] | Annotated[int, Field(ge=1, le=5)] | None


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LocationCreate(Schema):
    kind: Literal[KINDS] = "head_office"
    name: Required
    address: Long | None = None
    region: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    is_active: bool = True


class LocationUpdate(Schema):
    """Fields omitted from the body are left unchanged. The kind cannot be changed. The map pin
    is set or cleared as a pair: latitude and longitude together."""

    name: Required = None
    address: Long | None = None
    region: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    is_active: bool = None


class RatingIn(Schema):
    """One hazard. Only the fields sent are changed, so a single hazard can be saved."""

    code: text(8, min_length=1)
    historical: Rating = None
    probability: Rating = None
    monetary: Rating = None
    human: Rating = None
    reputation: Rating = None
    infrastructure: Rating = None
    mitigation: Long | None = None
    residual_probability: Rating = None
    residual_monetary: Rating = None
    residual_human: Rating = None
    residual_reputation: Rating = None
    residual_infrastructure: Rating = None
    action_plan: Long | None = None
    cim_ref_no: Medium | None = None


class RatingsIn(Schema):
    ratings: list[RatingIn]


class ContactIn(Schema):
    kind: Literal[CONTACT_KINDS]
    name: Required
    phone: Name | None = None
    group_name: Name | None = None
    floor: Short | None = None
    address: Long | None = None


class ContactsIn(Schema):
    contacts: list[ContactIn]


class OccupantIn(Schema):
    """One unit in the building (Section C) with its continuity strategy (Section F)."""

    floor: Medium | None = None
    directorate: Name | None = None
    unit_name: text(500, min_length=1)
    company: Name | None = None
    employee_count: Count | None = None
    disabled_count: Count | None = None
    pregnant_count: Count | None = None
    pregnant_due_dates: Long | None = None
    shift_work: bool | None = None
    shift_times: Name | None = None
    mtd: Medium | None = None
    has_bcp: bool | None = None
    alternate_site: bool | None = None
    remarks: Long | None = None


class OccupantsIn(Schema):
    occupants: list[OccupantIn]


class RecoveryTeamMemberIn(Schema):
    team: Literal[RECOVERY_TEAMS]
    role: Name | None = None
    name: Required
    mobile: Name | None = None
    home_phone: Name | None = None


class RecoveryTeamIn(Schema):
    members: list[RecoveryTeamMemberIn]


class CallTreeEntryIn(Schema):
    level: Literal[CALL_TREE_LEVELS]
    caller: Name | None = None
    contact_name: Required
    division: Name | None = None
    mobile: Name | None = None
    home_phone: Name | None = None


class CallTreeIn(Schema):
    entries: list[CallTreeEntryIn]


class SignoffIn(Schema):
    """Who signs a role: a BCM Tools user (users.id). The designation defaults to their job
    title. Approvals are given through the sign-off endpoints, not here."""

    role: Literal[SIGNOFF_ROLES]
    signer_id: int | None = None
    designation: Name | None = None


class ApproveIn(Schema):
    comment: Long | None = None


class ReturnIn(Schema):
    comment: text(20_000, min_length=1)


class AssessmentUpdate(Schema):
    """Fields omitted from the body are left unchanged. The location incident team (LIC and
    LICOM, name and phone) is required: it can be changed but not cleared."""

    period_year: Annotated[int, Field(ge=2000, le=2100)] = None
    assessment_date: date = None
    due_date: date | None = None
    lic_name: Required = None
    lic_phone: text(64, min_length=1) = None
    licom_name: Required = None
    licom_phone: text(64, min_length=1) = None
    signoffs: list[SignoffIn] | None = None


class AssessmentCreate(AssessmentUpdate):
    location_id: int
    period_year: Annotated[int, Field(ge=2000, le=2100)]
    assessment_date: date
    copy_from_id: int | None = None
