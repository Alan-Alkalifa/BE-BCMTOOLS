"""Import from Excel (`/api/ra/imports`): what the review page adds to the workbook."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from ...models.ra import REASONS
from .location import Address, ZipCode
from .types import Latitude, Longitude, MobilePhone, Name, Required, Schema


class ImportLocation(Schema):
    """A new building: what the workbook lacks (its single address cell is split into the
    parts BCM Tools keeps). The name and address default to the workbook's."""

    name: Required | None = None
    address: Address | None = None
    province: Required
    city: Required
    district: Required
    zip_code: ZipCode
    # A branch: its region and area from the region directory, and its own description of
    # the region (defaults to the workbook's "Nama Region Cabang").
    region: Name | None = None
    area: Name | None = None
    region_description: Name | None = None
    directorate: Name | None = None
    sub_directorate: Name | None = None
    org_group: Name | None = None
    org_level: Name | None = None
    division: Name | None = None
    department: Name | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None


class ImportAssessment(Schema):
    """The draft RA: the importer is its LIC (the assessor); the LICOM is a BCM Tools user."""

    period_year: Annotated[int, Field(ge=2000, le=2100)]
    assessment_date: date
    reason: Literal[tuple(REASONS)] | None = None
    licom_user_id: int
    lic_phone: MobilePhone | None = None
    licom_phone: MobilePhone | None = None
    # A Structural change picks its renewal date (at most a year after the assessment date), as
    # on New assessment; every other reason renews one year after it.
    due_date: date | None = None


class ImportOptions(Schema):
    """`location_id` uses an existing building of the workbook's kind; otherwise `location`
    creates one. `replace_profile` replaces an existing building's profile with the workbook's
    (a new building always gets it). Without `assessment` only the building is imported."""

    location_id: int | None = None
    location: ImportLocation | None = None
    replace_profile: bool = False
    assessment: ImportAssessment | None = None
