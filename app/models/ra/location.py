"""RA locations (head office buildings and branches) and their profile: Section B contacts and
the LCP sheets (occupants, recovery team, call tree)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    and_,
    func,
    or_,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db

if TYPE_CHECKING:
    from .assessment import RaAssessment


class RaLocation(db.Model):
    """An office building (head_office) or a branch (branch, with its region)."""

    __tablename__ = "ra_locations"
    # Names are unique per kind among buildings not deleted (services/ra/locations.py): a
    # deleted building keeps its name, so the database can't enforce it.
    __table_args__ = (db.Index("uq_ra_locations_code", "code", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(
        String(16), default="head_office", server_default="head_office", index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    # The building's permanent ID: HO-0001… (head office) or BR-0001… (branch), numbered
    # per kind in order of creation; never changed or reused (services/ra/locations.py).
    code: Mapped[str | None] = mapped_column(String(16))
    address: Mapped[str | None] = mapped_column(Text)
    province: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str | None] = mapped_column(String(255))
    district: Mapped[str | None] = mapped_column(String(255))
    zip_code: Mapped[str | None] = mapped_column(String(16))
    # The Kemendagri codes of the province, city (regency) and district picked from the region
    # list (services/ra/wilayah.py), e.g. "31", "31.74", "31.74.07". The names above are what
    # the reports, exports and the past-disaster match read; empty when they were typed.
    province_code: Mapped[str | None] = mapped_column(String(2))
    regency_code: Mapped[str | None] = mapped_column(String(5))
    district_code: Mapped[str | None] = mapped_column(String(8))
    # How many people the building can hold on site (Buildings: On-site Capacity): 0 until
    # someone says, never empty.
    onsite_capacity: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    # How many evacuees from other buildings it can receive during an event: 0 (it receives
    # nobody) until someone says, never empty. Never above the on-site capacity when that is
    # set. The Sites app shows it (sites_export.py).
    evacuee_allowance: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Whether the building has a Hyspace (Building details: "Hyspace Available?"), and then on
    # which floor and for how many people. Both are cleared when it has none.
    hyspace_available: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    hyspace_floor: Mapped[str | None] = mapped_column(String(100))
    hyspace_capacity: Mapped[int | None] = mapped_column(Integer)
    # A branch's place in the Network organisation (the region directory, RaNetworkUnit):
    # directorate, region (the Sub Directorate) and area (the Group).
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    region: Mapped[str | None] = mapped_column(String(255))
    area: Mapped[str | None] = mapped_column(String(255))
    # A branch's own words for its region (free text, below its name on the form), e.g. the
    # "Nama Region Cabang" of the Cabang workbook. The region above is the directory's.
    region_description: Mapped[str | None] = mapped_column(String(255))
    # The organization the location belongs to, with the column names of the user master's HR
    # fields (SCCA's application owner): Directorate above, Sub Directorate, Group, Organisation
    # level, Division and Department (the last two are no longer on the form but kept). A
    # branch's Sub Directorate is its region and its Group its area. Monitoring
    # filters by them and the access scope opens a location to the users of its directorate
    # (services/ra/scope.py).
    sub_directorate: Mapped[str | None] = mapped_column(String(255))
    org_group: Mapped[str | None] = mapped_column(String(255))
    org_level: Mapped[str | None] = mapped_column(String(64))
    division: Mapped[str | None] = mapped_column(String(255))
    department: Mapped[str | None] = mapped_column(String(255))
    # The building's pin on the map (WGS 84). Both are set, or neither. Six decimals is ~10 cm.
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Four-eyes approval, like publishing an RA configuration version: a new building
    # (approval_action "register") and making it inactive ("deactivate") wait until someone
    # else with sites.approve approves. Buildings from before this were approved.
    approval_status: Mapped[str] = mapped_column(
        String(16), default="approved", server_default="approved", index=True
    )
    approval_action: Mapped[str | None] = mapped_column(String(16))
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)
    # The approvers' reminders while it waits (services/ra/approvals.py): how many were sent,
    # the last one, and when it was escalated to BCM. Cleared by a new request.
    approval_reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    approval_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    approval_escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    # Soft delete: a deleted building is kept (with its ID) but hidden everywhere.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    deleted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    @hybrid_property
    def in_service(self) -> bool:
        """Active and approved as a building. A new building waiting for approval and a
        rejected one count as inactive; a building whose deactivation waits for approval is
        still active. Inactive places are on the building map, but no disaster or earthquake
        affects them."""
        return bool(self.is_active) and (
            self.approval_status == "approved" or self.approval_action == "deactivate"
        )

    @in_service.inplace.expression
    @classmethod
    def _in_service_expression(cls):
        # COALESCE, so that NOT in_service is true (not NULL) for a building without an action.
        return and_(
            cls.is_active.is_(True),
            or_(
                cls.approval_status == "approved",
                func.coalesce(cls.approval_action, "") == "deactivate",
            ),
        )

    @hybrid_property
    def assessable(self) -> bool:
        """A new RA can be made for it: active and not rejected. A new building waiting for
        approval can have one (it signs with the building approver); an inactive or rejected
        building can't."""
        return bool(self.is_active) and self.approval_status != "rejected"

    @assessable.inplace.expression
    @classmethod
    def _assessable_expression(cls):
        return and_(cls.is_active.is_(True), cls.approval_status != "rejected")

    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    deleted_by = relationship("User", foreign_keys=[deleted_by_id])
    requested_by = relationship("User", foreign_keys=[requested_by_id])
    decided_by = relationship("User", foreign_keys=[decided_by_id])
    assessments: Mapped[list[RaAssessment]] = relationship(
        back_populates="location",
        order_by="[RaAssessment.period_year.desc(), RaAssessment.id.desc()]",
    )
    # The building's profile, kept up to date on the location and used by every RA cycle:
    # Section B of the LRP and the LCP sheets (occupants, recovery team, call tree).
    contacts: Mapped[list[RaContact]] = relationship(
        order_by="[RaContact.kind, RaContact.seq]", cascade="all, delete-orphan"
    )
    occupants: Mapped[list[RaOccupantUnit]] = relationship(
        order_by="RaOccupantUnit.seq", cascade="all, delete-orphan"
    )
    recovery_team: Mapped[list[RaRecoveryTeamMember]] = relationship(
        order_by="RaRecoveryTeamMember.seq", cascade="all, delete-orphan"
    )
    call_tree: Mapped[list[RaCallTreeEntry]] = relationship(
        order_by="[RaCallTreeEntry.level, RaCallTreeEntry.seq]", cascade="all, delete-orphan"
    )


class RaContact(db.Model):
    """Section B of the LRP: floor wardens, hospital, police, fire brigade."""

    __tablename__ = "ra_location_contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    seq: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(255))
    group_name: Mapped[str | None] = mapped_column(String(255))
    floor: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str | None] = mapped_column(Text)
    # What a hospital, police or fire station taken from the nearby places is known by:
    # "osm:node/123" (its OpenStreetMap element; "node/123" before Geoapify), else
    # "geoapify:<place_id>". Empty for one typed by hand.
    osm_ref: Mapped[str | None] = mapped_column(String(255))


class RaNetworkUnit(db.Model):
    """One unit of the Network organisation that branches belong to, as the DataRegion sheet
    (and, in production, LDAP) lists it: Directorate › Sub Directorate (the region) › Group
    (the area), with its organisation level (D-1 heads a region, D-2 an area), its head and the
    office and city the head works from. Filled by `flask ra import-regions`; the LDAP API
    integration replaces that in production (services/ra/regions.py)."""

    __tablename__ = "ra_network_units"

    id: Mapped[int] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    directorate: Mapped[str] = mapped_column(String(255))
    sub_directorate: Mapped[str] = mapped_column(String(255), index=True)
    # Empty for the region's own row (its head, level D-1).
    group_name: Mapped[str | None] = mapped_column(String(255))
    org_level: Mapped[str | None] = mapped_column(String(16))
    head_name: Mapped[str | None] = mapped_column(String(255))
    office: Mapped[str | None] = mapped_column(String(255))
    city: Mapped[str | None] = mapped_column(String(255))


class RaDivision(db.Model):
    """The division list from before configuration versions held it (RaVersionDivision). Read
    only, kept until a later release so an older one still runs after a rollback."""

    __tablename__ = "ra_divisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    mtd: Mapped[str] = mapped_column(String(32))
    critical_rating: Mapped[str] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    created_by = relationship("User", foreign_keys=[created_by_id])


class RaOccupantUnit(db.Model):
    """A unit working in the building: LCP-Profil Pengguna Gedung (Section C) and, for the same
    rows, the business continuity strategy (Section F). A unit picked from the division list
    takes the division's name and MTD; rows from before the list keep their typed name."""

    __tablename__ = "ra_location_occupants"

    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    # The division picked: RaVersionDivision.ref (column `division_ref`).
    division_id: Mapped[int | None] = mapped_column("division_ref", Integer, index=True)
    # The old division list's id (column `division_id`), written only while the old table has
    # the division, so an older release still finds it after a rollback.
    legacy_division_id: Mapped[int | None] = mapped_column(
        "division_id", ForeignKey("ra_divisions.id", ondelete="SET NULL"), index=True
    )
    floor: Mapped[str | None] = mapped_column(String(64))
    directorate: Mapped[str | None] = mapped_column(String(255))
    unit_name: Mapped[str] = mapped_column(String(500))
    company: Mapped[str | None] = mapped_column(String(255))
    employee_count: Mapped[int | None] = mapped_column(Integer)
    disabled_count: Mapped[int | None] = mapped_column(Integer)
    pregnant_count: Mapped[int | None] = mapped_column(Integer)
    pregnant_due_dates: Mapped[str | None] = mapped_column(Text)
    shift_work: Mapped[bool | None] = mapped_column(Boolean)
    shift_times: Mapped[str | None] = mapped_column(String(255))
    mtd: Mapped[str | None] = mapped_column(String(64))
    has_bcp: Mapped[bool | None] = mapped_column(Boolean)
    alternate_site: Mapped[bool | None] = mapped_column(Boolean)
    remarks: Mapped[str | None] = mapped_column(Text)


class RaRecoveryTeamMember(db.Model):
    """LCP-Recovery Team Structure (Section D of the LCP)."""

    __tablename__ = "ra_location_recovery_team"

    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    team: Mapped[str] = mapped_column(String(32))
    role: Mapped[str | None] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    mobile: Mapped[str | None] = mapped_column(String(255))
    home_phone: Mapped[str | None] = mapped_column(String(255))
    # The BCM Tools user picked as the name, if any. The name text is what reports show.
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )


class RaCallTreeEntry(db.Model):
    """LCP-Call Tree (Section E): who calls whom at levels 1-3."""

    __tablename__ = "ra_location_call_tree"

    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[int] = mapped_column(SmallInteger)
    seq: Mapped[int] = mapped_column(Integer)
    caller: Mapped[str | None] = mapped_column(String(255))
    contact_name: Mapped[str] = mapped_column(String(255))
    division: Mapped[str | None] = mapped_column(String(255))
    mobile: Mapped[str | None] = mapped_column(String(255))
    home_phone: Mapped[str | None] = mapped_column(String(255))
    # The BCM Tools user picked as the contact, if any. The contact text is what reports show.
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )


class RaLocationCounter(db.Model):
    """The last building ID number given per kind, so a deleted building's ID is never reused."""

    __tablename__ = "ra_location_counters"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, default=0)
