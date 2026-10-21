"""Risk Assessment Location (RA / LRP scorecard) models.

Reference data (hazards, rating guides, the risk matrix) is versioned like the SCCA formula, so
a new workbook version can be seeded without changing the results of older assessments.

Two workbooks share these tables, told apart by `kind`:
- head_office: the HO workbook. Gross risk and residual (after mitigation) risk per hazard.
- branch: the Cabang workbook (RA Branch). One residual risk per hazard: the probability is
  rated as is and the impact after mitigation; there is no gross impact.
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db

KINDS = ("head_office", "branch")
LEVELS = ("Low", "Medium", "High")
# Ratings are stored as 1-5, 0 for "N/A" (not applicable) and NULL when not filled in yet.
NOT_APPLICABLE = 0
IMPACTS = ("monetary", "human", "reputation", "infrastructure")
GUIDE_SCALES = ("historical", "probability", *IMPACTS)
GROSS_INPUTS = ("historical", "probability", *IMPACTS)
RESIDUAL_INPUTS = ("residual_probability", *(f"residual_{impact}" for impact in IMPACTS))
RATING_INPUTS = (*GROSS_INPUTS, *RESIDUAL_INPUTS)
RESIDUAL_IMPACTS = tuple(f"residual_{impact}" for impact in IMPACTS)
# The inputs each workbook asks for. The branch residual probability is MAX(historical,
# probability), so the after-mitigation probability column is not used for branches.
KIND_INPUTS = {
    "head_office": RATING_INPUTS,
    "branch": ("historical", "probability", *RESIDUAL_IMPACTS),
}
RATING_TEXT_FIELDS = ("mitigation", "action_plan", "cim_ref_no")
CONTACT_KINDS = ("floor_warden", "hospital", "police", "fire_brigade", "other")
KIND_SIGNOFF_ROLES = {
    "head_office": ("prepared_by", "acknowledged_by_unit", "reviewed_by", "acknowledged_by_bcm"),
    # Prepared by the BOSM, approved by the branch manager, reviewed by the NRSOH.
    "branch": ("prepared_by", "approved_by", "reviewed_by"),
}
SIGNOFF_ROLES = tuple(dict.fromkeys(r for roles in KIND_SIGNOFF_ROLES.values() for r in roles))
REF_PREFIXES = {"head_office": "RA", "branch": "RAB"}
# Sign-off workflow. A draft is editable; submitting locks it and the signers approve one after
# another in KIND_SIGNOFF_ROLES order; returning it (with a comment) unlocks it and clears the
# approvals; the last approval makes it approved.
STATUSES = ("draft", "in_signoff", "approved")
SIGNOFF_ACTIONS = ("submitted", "approved", "returned")
# LCP-Recovery Team Structure: the Location Recovery Team is level 1, the other teams level 2.
RECOVERY_TEAMS = (
    "location_recovery_team",
    "damage_assessment_team",
    "emergency_response_team",
    "core_support_team",
)
CALL_TREE_LEVELS = (1, 2, 3)
OCCUPANT_FIELDS = (
    "floor",
    "directorate",
    "unit_name",
    "company",
    "employee_count",
    "disabled_count",
    "pregnant_count",
    "pregnant_due_dates",
    "shift_work",
    "shift_times",
    "mtd",
    "has_bcp",
    "alternate_site",
    "remarks",
)
RECOVERY_TEAM_FIELDS = ("team", "role", "name", "mobile", "home_phone")
CALL_TREE_FIELDS = ("level", "caller", "contact_name", "division", "mobile", "home_phone")


class RaFormulaVersion(db.Model):
    __tablename__ = "ra_formula_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    kind: Mapped[str] = mapped_column(
        String(16), default="head_office", server_default="head_office"
    )
    name: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    instructions: Mapped[str | None] = mapped_column(Text)
    signoff_statement: Mapped[str | None] = mapped_column(Text)
    risk_summary_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    categories: Mapped[list["RaHazardCategory"]] = relationship(
        order_by="RaHazardCategory.sort_order", cascade="all, delete-orphan"
    )
    hazards: Mapped[list["RaHazard"]] = relationship(
        order_by="RaHazard.no", cascade="all, delete-orphan"
    )
    guides: Mapped[list["RaRatingGuide"]] = relationship(cascade="all, delete-orphan")
    matrix: Mapped[list["RaRiskMatrix"]] = relationship(cascade="all, delete-orphan")
    mitigation_examples: Mapped[list["RaMitigationExample"]] = relationship(
        order_by="RaMitigationExample.sort_order", cascade="all, delete-orphan"
    )


class RaHazardCategory(db.Model):
    __tablename__ = "ra_hazard_categories"
    __table_args__ = (UniqueConstraint("formula_version_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    code: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(255))
    sort_order: Mapped[int] = mapped_column(Integer)

    hazards: Mapped[list["RaHazard"]] = relationship(
        order_by="RaHazard.no", back_populates="category"
    )


class RaHazard(db.Model):
    __tablename__ = "ra_hazards"
    __table_args__ = (UniqueConstraint("formula_version_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    category_id: Mapped[int] = mapped_column(ForeignKey("ra_hazard_categories.id"))
    code: Mapped[str] = mapped_column(String(8))
    no: Mapped[int] = mapped_column(Integer)
    short_name: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(Text)

    category: Mapped[RaHazardCategory] = relationship(back_populates="hazards")


class RaRatingGuide(db.Model):
    __tablename__ = "ra_rating_guides"
    __table_args__ = (UniqueConstraint("formula_version_id", "scale", "rating"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    scale: Mapped[str] = mapped_column(String(16))
    rating: Mapped[int] = mapped_column(SmallInteger)
    label: Mapped[str | None] = mapped_column(String(32))
    guidance: Mapped[str] = mapped_column(Text)


class RaRiskMatrix(db.Model):
    __tablename__ = "ra_risk_matrix"
    __table_args__ = (UniqueConstraint("formula_version_id", "probability", "impact"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    probability: Mapped[int] = mapped_column(SmallInteger)
    impact: Mapped[int] = mapped_column(SmallInteger)
    level: Mapped[str] = mapped_column(String(8))


class RaMitigationExample(db.Model):
    __tablename__ = "ra_mitigation_examples"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    sort_order: Mapped[int] = mapped_column(Integer)
    area: Mapped[str] = mapped_column(String(255))
    example: Mapped[str] = mapped_column(Text)


class RaLocation(db.Model):
    """An office building (head_office) or a branch (branch, with its region)."""

    __tablename__ = "ra_locations"
    __table_args__ = (UniqueConstraint("kind", "name", name="uq_ra_locations_kind_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(
        String(16), default="head_office", server_default="head_office", index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(String(255))
    # The building's pin on the map (WGS 84). Both are set, or neither. Six decimals is ~10 cm.
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    assessments: Mapped[list["RaAssessment"]] = relationship(
        back_populates="location",
        order_by="[RaAssessment.period_year.desc(), RaAssessment.id.desc()]",
    )
    # The building's profile, kept up to date on the location and used by every RA cycle:
    # Section B of the LRP and the LCP sheets (occupants, recovery team, call tree).
    contacts: Mapped[list["RaContact"]] = relationship(
        order_by="[RaContact.kind, RaContact.seq]", cascade="all, delete-orphan"
    )
    occupants: Mapped[list["RaOccupantUnit"]] = relationship(
        order_by="RaOccupantUnit.seq", cascade="all, delete-orphan"
    )
    recovery_team: Mapped[list["RaRecoveryTeamMember"]] = relationship(
        order_by="RaRecoveryTeamMember.seq", cascade="all, delete-orphan"
    )
    call_tree: Mapped[list["RaCallTreeEntry"]] = relationship(
        order_by="[RaCallTreeEntry.level, RaCallTreeEntry.seq]", cascade="all, delete-orphan"
    )


class RaAssessment(db.Model):
    __tablename__ = "ra_assessments"
    __table_args__ = (UniqueConstraint("location_id", "period_year"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("ra_locations.id"), index=True)

    ref_no: Mapped[str | None] = mapped_column(String(20), unique=True)
    period_year: Mapped[int] = mapped_column(Integer, index=True)
    assessment_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    lic_name: Mapped[str | None] = mapped_column(String(255))
    lic_phone: Mapped[str | None] = mapped_column(String(64))
    licom_name: Mapped[str | None] = mapped_column(String(255))
    licom_phone: Mapped[str | None] = mapped_column(String(64))

    status: Mapped[str] = mapped_column(
        String(16), default="draft", server_default="draft", index=True
    )
    # The role whose signer is up next while in sign-off.
    current_signoff_role: Mapped[str | None] = mapped_column(String(32))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    submitted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The latest return to draft, shown until the assessment is submitted again.
    returned_at: Mapped[datetime | None] = mapped_column(DateTime)
    returned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    returned_comment: Mapped[str | None] = mapped_column(Text)

    rated_count: Mapped[int] = mapped_column(Integer, default=0)
    highest_gross_level: Mapped[str | None] = mapped_column(String(8))
    highest_residual_level: Mapped[str | None] = mapped_column(String(8), index=True)
    calculated_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    formula_version: Mapped[RaFormulaVersion] = relationship()
    location: Mapped[RaLocation] = relationship(back_populates="assessments")
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    submitted_by = relationship("User", foreign_keys=[submitted_by_id])
    returned_by = relationship("User", foreign_keys=[returned_by_id])
    ratings: Mapped[list["RaRating"]] = relationship(cascade="all, delete-orphan")
    signoffs: Mapped[list["RaSignoff"]] = relationship(cascade="all, delete-orphan")
    signoff_events: Mapped[list["RaSignoffEvent"]] = relationship(
        order_by="RaSignoffEvent.id", cascade="all, delete-orphan"
    )


class RaRating(db.Model):
    __tablename__ = "ra_ratings"
    __table_args__ = (UniqueConstraint("assessment_id", "hazard_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("ra_assessments.id", ondelete="CASCADE"))
    hazard_id: Mapped[int] = mapped_column(ForeignKey("ra_hazards.id"))

    historical: Mapped[int | None] = mapped_column(SmallInteger)
    probability: Mapped[int | None] = mapped_column(SmallInteger)
    monetary: Mapped[int | None] = mapped_column(SmallInteger)
    human: Mapped[int | None] = mapped_column(SmallInteger)
    reputation: Mapped[int | None] = mapped_column(SmallInteger)
    infrastructure: Mapped[int | None] = mapped_column(SmallInteger)
    mitigation: Mapped[str | None] = mapped_column(Text)
    residual_probability: Mapped[int | None] = mapped_column(SmallInteger)
    residual_monetary: Mapped[int | None] = mapped_column(SmallInteger)
    residual_human: Mapped[int | None] = mapped_column(SmallInteger)
    residual_reputation: Mapped[int | None] = mapped_column(SmallInteger)
    residual_infrastructure: Mapped[int | None] = mapped_column(SmallInteger)
    action_plan: Mapped[str | None] = mapped_column(Text)
    cim_ref_no: Mapped[str | None] = mapped_column(String(64))

    # Computed on save. The residual probability is the after-mitigation input itself.
    gross_probability: Mapped[int | None] = mapped_column(SmallInteger)
    gross_impact: Mapped[int | None] = mapped_column(SmallInteger)
    gross_level: Mapped[str | None] = mapped_column(String(8))
    residual_impact: Mapped[int | None] = mapped_column(SmallInteger)
    residual_level: Mapped[str | None] = mapped_column(String(8))

    hazard: Mapped[RaHazard] = relationship()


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


class RaSignoff(db.Model):
    """One sign-off role: the BCM Tools user assigned to it and, once given, the approval.
    `name` keeps the signer's name as assigned; `signed_on` is the approval date."""

    __tablename__ = "ra_signoffs"
    __table_args__ = (UniqueConstraint("assessment_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("ra_assessments.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(32))
    signer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    signed_on: Mapped[date | None] = mapped_column(Date)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Who pressed Approve: the signer, or a BCM.Admin on their behalf.
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)

    signer = relationship("User", foreign_keys=[signer_id])
    approved_by = relationship("User", foreign_keys=[approved_by_id])


class RaSignoffEvent(db.Model):
    """The sign-off history: submitted, approved (per role) and returned, with comments."""

    __tablename__ = "ra_signoff_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(16))
    role: Mapped[str | None] = mapped_column(String(32))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user = relationship("User", foreign_keys=[user_id])


class RaOccupantUnit(db.Model):
    """A unit working in the building: LCP-Profil Pengguna Gedung (Section C) and, for the same
    rows, the business continuity strategy (Section F)."""

    __tablename__ = "ra_location_occupants"

    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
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
