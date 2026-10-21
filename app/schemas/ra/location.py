"""RA locations and their profile: Section B contacts and the LCP sheets."""

from typing import Literal

from ...models.ra import CALL_TREE_LEVELS, CONTACT_KINDS, KINDS, RECOVERY_TEAMS
from .types import Count, Latitude, Long, Longitude, Medium, Name, Required, Schema, Short, text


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
