"""RA locations and their profile: Section B contacts and the LCP sheets."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...models.ra import CALL_TREE_LEVELS, CONTACT_KINDS, KINDS, RECOVERY_TEAMS
from .types import Count, Latitude, Long, Longitude, Medium, Name, Required, Schema, Short, text

ZipCode = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=10, pattern=r"^[0-9A-Za-z -]+$"
    ),
]
# Building Data Entry: every field is required (the region is no longer asked for).
Address = text(20_000, min_length=1)
# Kemendagri codes from the region list (services/ra/wilayah.py).
ProvinceCode = Annotated[str, StringConstraints(pattern=r"^\d{2}$")]
RegencyCode = Annotated[str, StringConstraints(pattern=r"^\d{2}\.\d{2}$")]
DistrictCode = Annotated[str, StringConstraints(pattern=r"^\d{2}\.\d{2}\.\d{2}$")]
# What a contact taken from the nearby places is known by: its OpenStreetMap element
# ("osm:node/123", or "node/123" as saved before Geoapify), else Geoapify's id of the place.
OsmRef = Annotated[
    str,
    StringConstraints(
        max_length=255,
        pattern=r"^((osm:)?(node|way|relation)/\d{1,20}|geoapify:[0-9A-Za-z_-]+)$",
    ),
]


class LocationCreate(Schema):
    """Building Data Entry: the name and the full address are required. The region is
    optional (kept for branches added before it was dropped from the form)."""

    kind: Literal[KINDS] = "head_office"
    name: Required
    address: Address
    province: Required
    city: Required
    district: Required
    zip_code: ZipCode
    # The codes of the province, city and district picked from the region list; null (or
    # left out) for typed names.
    province_code: ProvinceCode | None = None
    regency_code: RegencyCode | None = None
    district_code: DistrictCode | None = None
    # How many people the building can hold on site: 0 when left out (or sent as null).
    onsite_capacity: Count | None = 0
    # How many evacuees from other buildings it can receive: 0 (receives nobody) when left out
    # (or sent as null).
    evacuee_allowance: Count | None = 0
    # A Hyspace in the building: its floor and capacity are required with it (checked when
    # saving) and cleared without it. The floor is stored as "Lantai 12": "12" is accepted too.
    hyspace_available: bool = False
    hyspace_floor: Short | None = None
    hyspace_capacity: Count | None = None
    # A branch's region (Sub Directorate) and area (Group) from the region directory.
    region: Name | None = None
    area: Name | None = None
    # The building's own description of its region (free text).
    region_description: Name | None = None
    # The organization it belongs to (the user master's HR fields). A branch's directorate
    # and Sub Directorate come from its region; a head office building's directorate follows
    # its Sub Directorate when none is sent.
    directorate: Name | None = None
    sub_directorate: Name | None = None
    org_group: Name | None = None
    org_level: Name | None = None
    division: Name | None = None
    department: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    is_active: bool = True


class LocationUpdate(Schema):
    """Fields omitted from the body are left unchanged. The kind cannot be changed. The map pin
    is set or cleared as a pair: latitude and longitude together."""

    name: Required = None
    address: Address = None
    province: Required = None
    city: Required = None
    district: Required = None
    zip_code: ZipCode = None
    # A name changed without its code clears the code.
    province_code: ProvinceCode | None = None
    regency_code: RegencyCode | None = None
    district_code: DistrictCode | None = None
    onsite_capacity: Count | None = None
    evacuee_allowance: Count | None = None
    hyspace_available: bool = None
    hyspace_floor: Short | None = None
    hyspace_capacity: Count | None = None
    region: Name | None = None
    area: Name | None = None
    # The building's own description of its region (free text).
    region_description: Name | None = None
    directorate: Name | None = None
    sub_directorate: Name | None = None
    org_group: Name | None = None
    org_level: Name | None = None
    division: Name | None = None
    department: Name | None = None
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
    osm_ref: OsmRef | None = None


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
    # Removed (BCM, Dec 2026): accepted from a frontend deployed before, never stored.
    disabled_count: Count | None = Field(default=None, exclude=True)
    pregnant_count: Count | None = Field(default=None, exclude=True)
    pregnant_due_dates: Long | None = Field(default=None, exclude=True)
    shift_work: bool | None = None
    shift_times: Name | None = None
    mtd: Medium | None = None
    has_bcp: bool | None = None
    alternate_site: bool | None = None
    remarks: Long | None = None


class OccupantsIn(Schema):
    occupants: list[OccupantIn]


class RecoveryTeamMemberIn(Schema):
    """The role, the name and the mobile are required, as free text like the workbook's: a
    person and a number, or a note such as "Sesuai Tab LRP (front)" for the floor wardens,
    "(Sesuai Shift)" for security or "Sesuai dokumen BCP masing-masing" for a phone. The home
    phone is optional. A role with several people is sent once per person, in order.
    `user_id`: the BCM Tools user picked as the name, if any."""

    team: Literal[RECOVERY_TEAMS]
    role: Required
    name: Required
    mobile: Required
    home_phone: Name | None = None
    user_id: int | None = None


class RecoveryTeamIn(Schema):
    members: list[RecoveryTeamMemberIn]


class CallTreeEntryIn(Schema):
    """The caller, the contact and the mobile are required, as free text like the workbook's: a
    person and a number, or a note such as "Sesuai dokumen BCP masing-masing" or "(RTF Sesuai
    dokumen BC Plan masing-masing Critical Business Function)". The division and the home
    phone are optional and can be text too ("(Jika ada)", "(Sesuai struktur)"). A caller who
    calls several contacts is sent once per contact, in order (the workbook's merged caller
    cell). `user_id`: the BCM Tools user picked as the contact, if any."""

    level: Literal[CALL_TREE_LEVELS]
    caller: Required
    contact_name: Required
    division: Name | None = None
    mobile: Required
    home_phone: Name | None = None
    user_id: int | None = None


class CallTreeIn(Schema):
    entries: list[CallTreeEntryIn]


class EmergencyPlaceIn(Schema):
    """A BCM Administrator's correction of a hospital, police station or fire station while
    reviewing an RA: only the fields sent are changed, an empty text goes back to Geoapify's
    value. `status` hides the place, marks it closed, or restores it (null)."""

    name: Name | None = None
    address: Long | None = None
    phone: Name | None = None
    notes: Long | None = None
    status: Literal["hidden", "closed"] | None = None
