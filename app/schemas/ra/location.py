"""RA locations and their profile: Section B contacts and the LCP sheets."""

from typing import Annotated, Literal

from pydantic import StringConstraints

from ...models.ra import CALL_TREE_LEVELS, CONTACT_KINDS, KINDS, RECOVERY_TEAMS
from .types import Count, Latitude, Long, Longitude, Medium, Name, Required, Schema, Short, text

ZipCode = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=10, pattern=r"^[0-9A-Za-z -]*$")
]


class LocationCreate(Schema):
    kind: Literal[KINDS] = "head_office"
    name: Required
    address: Long | None = None
    province: Name | None = None
    city: Name | None = None
    district: Name | None = None
    zip_code: ZipCode | None = None
    region: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    is_active: bool = True


class LocationUpdate(Schema):
    """Fields omitted from the body are left unchanged. The kind cannot be changed. The map pin
    is set or cleared as a pair: latitude and longitude together."""

    name: Required = None
    address: Long | None = None
    province: Name | None = None
    city: Name | None = None
    district: Name | None = None
    zip_code: ZipCode | None = None
    region: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    is_active: bool = None


class ContactIn(Schema):
    """Every field is required: the name and phone, and (checked when saving) a floor
    warden's group and floor, any other contact's address."""

    kind: Literal[CONTACT_KINDS]
    name: Required
    phone: Required
    group_name: Name | None = None
    floor: Short | None = None
    address: Long | None = None


class ContactsIn(Schema):
    contacts: list[ContactIn]


class OccupantIn(Schema):
    """One unit in the building (Section C) with its continuity strategy (Section F). A unit
    picked from the division list (`division_id`) takes the division's name and MTD; the
    `unit_name` and `mtd` sent are then ignored."""

    division_id: int | None = None
    floor: Medium | None = None
    directorate: Name | None = None
    unit_name: text(500) | None = None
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
    """Everything but the home phone is required."""

    team: Literal[RECOVERY_TEAMS]
    role: Required
    name: Required
    mobile: Required
    home_phone: Name | None = None


class RecoveryTeamIn(Schema):
    members: list[RecoveryTeamMemberIn]


class CallTreeEntryIn(Schema):
    """Everything but the home phone is required."""

    level: Literal[CALL_TREE_LEVELS]
    caller: Required
    contact_name: Required
    division: Required
    mobile: Required
    home_phone: Name | None = None


class CallTreeIn(Schema):
    entries: list[CallTreeEntryIn]
