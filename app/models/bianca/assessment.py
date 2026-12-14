"""BIANCA: one business impact analysis (BIA) of a Group, with its business functions.

The workbook's sheets map to tables like this: Sign Off Page and RA Questionnaire are the
assessment row; Part 1 (impact), Part 3 (recovery strategies) and Part 4 (critical timings) are
columns of the business function row; Part 2a is `bianca_it_dependencies` (four rows per
function) and Part 2b `bianca_dependencies` (four upstream/downstream rows per function). The
application and office-location masters are the `applications` and `ra_locations` tables.
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db

Hours = Numeric(8, 2)


class BiancaAssessment(db.Model):
    __tablename__ = "bianca_assessments"

    id: Mapped[int] = mapped_column(primary_key=True)
    ref_no: Mapped[str | None] = mapped_column(String(20), unique=True)
    config_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_config_versions.id"), index=True
    )
    # Stable grade codes -> counts. NULL means the legacy five columns are the source.
    personnel_counts: Mapped[dict | None] = mapped_column(JSON)
    personnel_notes: Mapped[dict | None] = mapped_column(JSON)
    signoff_users: Mapped[dict | None] = mapped_column(JSON)

    # Section A of the Sign Off Page. The organisation is the signed-in user's at creation
    # (users.directorate / sub_directorate / org_group), kept as a copy on the BIA.
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    sub_directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    org_group: Mapped[str | None] = mapped_column(String(255), index=True)
    group_description: Mapped[str | None] = mapped_column(Text)
    main_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="RESTRICT"), index=True
    )
    main_floor: Mapped[str | None] = mapped_column(String(64))
    main_location_mode: Mapped[str | None] = mapped_column(String(16))
    alt_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="RESTRICT"), index=True
    )
    alt_floor: Mapped[str | None] = mapped_column(String(64))
    alt_location_mode: Mapped[str | None] = mapped_column(String(16))
    recovery_strategy: Mapped[str | None] = mapped_column(Text)

    # The BCM Coordinator and Alternate, picked from the user directory: their name, NIK, phone
    # and email below are copies from that user (services/bianca/assessments.py), typed only
    # where the directory has nothing. No user: typed (an older BIA, or an Excel upload naming
    # someone who isn't a user).
    bcm_coordinator_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_bianca_assessments_bcm_coordinator_id", ondelete="SET NULL"
        ),
        index=True,
    )
    bcm_alternate_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_bianca_assessments_bcm_alternate_id", ondelete="SET NULL"),
        index=True,
    )
    bcm_coordinator: Mapped[str | None] = mapped_column(String(255))
    bcm_coordinator_nik: Mapped[str | None] = mapped_column(String(64))
    bcm_coordinator_phone: Mapped[str | None] = mapped_column(String(64))
    # Only when the number above no longer works (not in the workbook: web form only).
    bcm_coordinator_phone_2: Mapped[str | None] = mapped_column(String(64))
    bcm_coordinator_email: Mapped[str | None] = mapped_column(String(255))
    bcm_alternate: Mapped[str | None] = mapped_column(String(255))
    bcm_alternate_nik: Mapped[str | None] = mapped_column(String(64))
    bcm_alternate_phone: Mapped[str | None] = mapped_column(String(64))
    bcm_alternate_phone_2: Mapped[str | None] = mapped_column(String(64))  # as the coordinator's
    bcm_alternate_email: Mapped[str | None] = mapped_column(String(255))

    # Risk assessment questions of the Sign Off Page.
    ra_considers_bc: Mapped[bool | None] = mapped_column(Boolean)
    ra_tools: Mapped[str | None] = mapped_column(Text)
    ra_controls_included: Mapped[bool | None] = mapped_column(Boolean)
    ra_justification: Mapped[str | None] = mapped_column(Text)

    # RA Questionnaire: head count per grade (the total is worked out) and whether the
    # location's Business Continuity Risk Assessment is done.
    staff_senior: Mapped[int | None] = mapped_column(Integer)
    staff_middle: Mapped[int | None] = mapped_column(Integer)
    staff_manager: Mapped[int | None] = mapped_column(Integer)
    staff_non_staff: Mapped[int | None] = mapped_column(Integer)
    staff_others: Mapped[int | None] = mapped_column(Integer)
    staff_others_note: Mapped[str | None] = mapped_column(String(255))
    ra_completed: Mapped[bool | None] = mapped_column(Boolean)

    # Notes under the tables: Part 1 formula and the two rating justifications, Part 2a's
    # RTO justification, Part 2b's planned capacity / MTD justification.
    loss_formula: Mapped[str | None] = mapped_column(Text)
    justification_regulatory: Mapped[str | None] = mapped_column(Text)
    justification_customer: Mapped[str | None] = mapped_column(Text)
    justification_rto: Mapped[str | None] = mapped_column(Text)
    justification_dependency: Mapped[str | None] = mapped_column(Text)

    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default="draft", index=True
    )
    # Why the BIA was cancelled (organization unit closure or manual BCM cancellation).
    invalid_reason: Mapped[str | None] = mapped_column(Text)
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Final BIAs flagged Need Update (after a unit rename/move or manually by BCM Admin).
    needs_update: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", index=True
    )
    needs_update_reason: Mapped[str | None] = mapped_column(Text)
    needs_update_at: Mapped[datetime | None] = mapped_column(DateTime)
    needs_update_change_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_organization_changes.id", ondelete="SET NULL")
    )
    # The sign-off role the BIA waits on while in approval.
    pending_role: Mapped[str | None] = mapped_column(String(40))
    # 'web' or 'excel': how the content was last entered.
    input_method: Mapped[str] = mapped_column(String(10), default="web", server_default="web")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    finalised_at: Mapped[datetime | None] = mapped_column(DateTime)

    # The final BIA this draft renews (Start renewal, or BCM's renewals in Monitoring).
    renewal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="SET NULL"), index=True
    )
    # Assessment windows: reason (`new_group` / `annual_review`), the window or exception an
    # unsubmitted draft started under, and the last day it can be changed and submitted.
    assessment_reason: Mapped[str | None] = mapped_column(String(20))
    window_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_assessment_windows.id", ondelete="SET NULL")
    )
    exception_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_window_exceptions.id", ondelete="SET NULL")
    )
    edit_until: Mapped[date | None] = mapped_column(Date)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    main_location = relationship("RaLocation", foreign_keys=[main_location_id])
    alt_location = relationship("RaLocation", foreign_keys=[alt_location_id])
    coordinator_user = relationship("User", foreign_keys=[bcm_coordinator_id])
    alternate_user = relationship("User", foreign_keys=[bcm_alternate_id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    cancelled_by = relationship("User", foreign_keys=[cancelled_by_id])
    renewal_of = relationship("BiancaAssessment", remote_side=[id], foreign_keys=[renewal_of_id])
    window = relationship("BiancaAssessmentWindow", foreign_keys=[window_id])
    window_exception = relationship("BiancaWindowException", foreign_keys=[exception_id])
    functions: Mapped[list["BiancaFunction"]] = relationship(
        order_by="BiancaFunction.seq", cascade="all, delete-orphan"
    )
    signoffs: Mapped[list["BiancaSignoff"]] = relationship(
        order_by="BiancaSignoff.id", cascade="all, delete-orphan"
    )
    attachments: Mapped[list["BiancaAttachment"]] = relationship(
        back_populates="assessment",
        cascade="all, delete-orphan",
        order_by="BiancaAttachment.id",
    )
    events: Mapped[list["BiancaApprovalEvent"]] = relationship(
        order_by="BiancaApprovalEvent.id", cascade="all, delete-orphan"
    )

    comments: Mapped[list["BiancaComment"]] = relationship(
        order_by="[BiancaComment.created_at, BiancaComment.id]", cascade="all, delete-orphan"
    )
    # The Alternate BCM Coordinators (none, one or more). The bcm_alternate_* columns hold the
    # first one's user and all of their names, NIKs, phones and emails, comma-separated: the
    # workbook's one set of cells.
    alternates: Mapped[list["BiancaAlternate"]] = relationship(
        order_by="BiancaAlternate.seq", cascade="all, delete-orphan"
    )

    @property
    def in_revision(self) -> bool:
        """A draft an approver rejected, not resubmitted yet."""
        return self.status == "draft" and any(row.status == "rejected" for row in self.signoffs)


class BiancaFunction(db.Model):
    """One business function (a row of Part 1 to Part 4; at most 30 per BIA)."""

    __tablename__ = "bianca_functions"
    __table_args__ = (UniqueConstraint("assessment_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(String(255))
    # Looked up from Master business function (function_master.py): its content was copied
    # from that master row and the name is the master's (it can't be typed). None: typed.
    lookup_master_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "bianca_function_masters.id",
            name="fk_bianca_functions_lookup_master_id",
            ondelete="SET NULL",
        ),
        index=True,
    )

    # Part 1, over the eight periods (constants.PERIODS): cumulative loss in IDR and the
    # regulatory (A) and customer service (B) scores 1-3. Lists of eight; None = left empty.
    loss: Mapped[list | None] = mapped_column(JSON)
    regulatory_scores: Mapped[list | None] = mapped_column(JSON)
    customer_scores: Mapped[list | None] = mapped_column(JSON)
    suggested_mtd: Mapped[str | None] = mapped_column(String(16))

    # Part 2a: the Expected MTD (the category is looked up from it and stored for filtering).
    expected_mtd: Mapped[str | None] = mapped_column(String(16))
    category: Mapped[str | None] = mapped_column(String(32), index=True)

    # Part 3.
    planned_capacity: Mapped[str | None] = mapped_column(String(8))
    total_staff: Mapped[int | None] = mapped_column(Integer)
    staff_required: Mapped[int | None] = mapped_column(Integer)
    recovery_level: Mapped[str | None] = mapped_column(String(8))
    prioritization_strategy: Mapped[str | None] = mapped_column(Text)
    outstanding_strategy: Mapped[str | None] = mapped_column(Text)
    alt_site_strategy: Mapped[str | None] = mapped_column(String(128))
    seats_current: Mapped[int | None] = mapped_column(Integer)
    seats_required: Mapped[int | None] = mapped_column(Integer)
    res_pc: Mapped[int | None] = mapped_column(Integer)
    res_phone: Mapped[int | None] = mapped_column(Integer)
    res_fax: Mapped[int | None] = mapped_column(Integer)
    res_copier: Mapped[int | None] = mapped_column(Integer)
    res_others: Mapped[str | None] = mapped_column(Text)
    vital_record: Mapped[str | None] = mapped_column(Text)
    vital_record_location: Mapped[str | None] = mapped_column(Text)

    # Part 4.
    description: Mapped[str | None] = mapped_column(Text)
    frequency: Mapped[str | None] = mapped_column(String(64))
    critical_timings: Mapped[str | None] = mapped_column(Text)
    critical_activity: Mapped[str | None] = mapped_column(Text)

    it_dependencies: Mapped[list["BiancaItDependency"]] = relationship(
        order_by="BiancaItDependency.seq", cascade="all, delete-orphan"
    )
    dependencies: Mapped[list["BiancaDependency"]] = relationship(
        order_by="BiancaDependency.seq", cascade="all, delete-orphan"
    )
    lookup_master = relationship("BiancaFunctionMaster")


class BiancaItDependency(db.Model):
    """Part 2a: an IT application system a function depends on (up to four per function)."""

    __tablename__ = "bianca_it_dependencies"
    __table_args__ = (UniqueConstraint("function_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    function_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_functions.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(SmallInteger)
    # From the application master; RTO and RPO are copied when it is picked, as stored here
    # even after the master changes. Left empty for an "Others" system (the user types it).
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("applications.id", ondelete="RESTRICT"), index=True
    )
    application_name: Mapped[str | None] = mapped_column(String(255))
    is_other: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The text as the master (or the user, for Others) has it, e.g. "6-12 hrs".
    rto: Mapped[str | None] = mapped_column(String(64))
    rpo: Mapped[str | None] = mapped_column(String(64))
    workaround: Mapped[str | None] = mapped_column(String(3))
    backlog_hours: Mapped[Decimal | None] = mapped_column(Hours)
    system_usage: Mapped[str | None] = mapped_column(String(32))
    gaps: Mapped[str | None] = mapped_column(Text)
    # Worked out by the app (services/bianca/calculator.daat), stored so it can be listed.
    daat_hours: Mapped[Decimal | None] = mapped_column(Hours)

    application = relationship("Application")


class BiancaDependency(db.Model):
    """Part 2b: one row of internal/external critical dependencies, with the upstream and the
    downstream side by side (up to four rows per function)."""

    __tablename__ = "bianca_dependencies"
    __table_args__ = (UniqueConstraint("function_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    function_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_functions.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(SmallInteger)
    up_name: Mapped[str | None] = mapped_column(String(255))
    up_capacity: Mapped[str | None] = mapped_column(String(8))
    up_mtd: Mapped[str | None] = mapped_column(String(16))
    up_sla: Mapped[str | None] = mapped_column(String(64))
    up_outsourced: Mapped[str | None] = mapped_column(String(3))
    up_material: Mapped[str | None] = mapped_column(String(3))
    down_name: Mapped[str | None] = mapped_column(String(255))
    down_capacity: Mapped[str | None] = mapped_column(String(8))
    down_mtd: Mapped[str | None] = mapped_column(String(16))
    down_sla: Mapped[str | None] = mapped_column(String(64))
    down_outsourced: Mapped[str | None] = mapped_column(String(3))
    down_material: Mapped[str | None] = mapped_column(String(3))
    # Why a lower capacity or a longer MTD than the function's is accepted (Part 2b note *).
    up_justification: Mapped[str | None] = mapped_column(Text)
    down_justification: Mapped[str | None] = mapped_column(Text)


class BiancaSignoff(db.Model):
    """One sign-off from the assessment's saved configuration template."""

    __tablename__ = "bianca_signoffs"
    __table_args__ = (UniqueConstraint("assessment_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(40))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    # Snapshot of the user's profile when picked (shown on the report).
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str | None] = mapped_column(String(10))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)
    # The reminder clock of a pending step.
    pending_since: Mapped[datetime | None] = mapped_column(DateTime)
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    on_behalf_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action_token_jti: Mapped[str | None] = mapped_column(String(64))

    user = relationship("User", foreign_keys=[user_id])
    on_behalf_by = relationship("User", foreign_keys=[on_behalf_by_id])


class BiancaApprovalEvent(db.Model):
    """Approval history: submitted, approved, rejected, reassigned, nudged, finalised."""

    __tablename__ = "bianca_approval_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(24))
    role: Mapped[str | None] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str | None] = mapped_column(Text)
    from_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    actor = relationship("User", foreign_keys=[actor_id])
    from_user = relationship("User", foreign_keys=[from_user_id])
    to_user = relationship("User", foreign_keys=[to_user_id])


class BiancaAttachment(db.Model):
    """A file kept with a BIA: the Group's organisation structure (RA Questionnaire), or the
    evidence of an approval on behalf. An organisation structure that was replaced or removed is
    kept for audit (MoM 9 Dec): `superseded_at` / `_by` / `_reason` ("replaced", "removed") say
    when, by whom and why; the current one has none."""

    __tablename__ = "bianca_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(32))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = deferred(
        mapped_column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False)
    )
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime)
    superseded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    superseded_reason: Mapped[str | None] = mapped_column(String(10))

    assessment = relationship("BiancaAssessment", back_populates="attachments")
    uploaded_by = relationship("User", foreign_keys=[uploaded_by_id])
    superseded_by = relationship("User", foreign_keys=[superseded_by_id])


class BiancaComment(db.Model):
    """A review comment on one tab of a BIA, written by its approvers while it is in approval."""

    __tablename__ = "bianca_comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    tab: Mapped[str] = mapped_column(String(16))
    role: Mapped[str | None] = mapped_column(String(40))
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    author = relationship("User", foreign_keys=[author_id])


class BiancaAlternate(db.Model):
    """An Alternate BCM Coordinator of a BIA, picked from the user directory (or named by an
    Excel upload); its details are copied from the directory when picked."""

    __tablename__ = "bianca_alternates"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(default=1)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    name: Mapped[str | None] = mapped_column(String(255))
    nik: Mapped[str | None] = mapped_column(String(64))
    phone: Mapped[str | None] = mapped_column(String(64))
    phone_2: Mapped[str | None] = mapped_column(String(64))
    email: Mapped[str | None] = mapped_column(String(255))

    user = relationship("User", foreign_keys=[user_id])
