"""SCCA assessments and their answers, interdependencies, recovery values, sign-offs,
comments, approval events, attachments, notices and settings."""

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
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db
from .config import SccaFormulaVersion, SccaQuestion
from .constants import (
    Score,
)


class SccaAssessment(db.Model):
    __tablename__ = "scca_assessments"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))

    ref_no: Mapped[str | None] = mapped_column(String(20), unique=True)
    # The application master row; code and name below are this SCCA's own copy.
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("applications.id", ondelete="RESTRICT"), index=True
    )
    application_code: Mapped[str | None] = mapped_column(String(64), index=True)
    application_name: Mapped[str] = mapped_column(String(255), index=True)
    application_description: Mapped[str | None] = mapped_column(Text)
    assessment_reason: Mapped[str | None] = mapped_column(String(20))
    assessment_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    application_owner: Mapped[str | None] = mapped_column(String(255))
    it_support: Mapped[str | None] = mapped_column(String(255))
    business_stakeholders: Mapped[str | None] = mapped_column(Text)
    assessor: Mapped[str | None] = mapped_column(String(255))

    country: Mapped[str | None] = mapped_column(String(64))
    vendor_name: Mapped[str | None] = mapped_column(String(255))
    deployment_model: Mapped[str | None] = mapped_column(String(32))
    customer_facing: Mapped[bool | None] = mapped_column(Boolean)
    business_days: Mapped[str | None] = mapped_column(String(64))
    business_hours: Mapped[str | None] = mapped_column(String(64))

    override_type: Mapped[str | None] = mapped_column(String(10))
    override_category: Mapped[str | None] = mapped_column(String(32))
    # The DR Decision Tree (Lampiran 9): the two answers, and the stored outcome (a copy of the
    # catalogue row and characteristics used, so a later configuration change doesn't alter it).
    dr_alt_process: Mapped[bool | None] = mapped_column(Boolean)
    dr_alt_process_note: Mapped[str | None] = mapped_column(Text)
    dr_business_accepts: Mapped[bool | None] = mapped_column(Boolean)
    dr_accept_note: Mapped[str | None] = mapped_column(Text)
    dr_accepted_by: Mapped[str | None] = mapped_column(String(255))
    dr_decision: Mapped[dict | None] = mapped_column(JSON)
    justification: Mapped[str | None] = mapped_column(Text)
    cim_ref_no: Mapped[str | None] = mapped_column(String(64))

    confidentiality_score: Mapped[Decimal | None] = mapped_column(Score)
    confidentiality_weight_set: Mapped[str | None] = mapped_column(String(16))
    integrity_score: Mapped[Decimal | None] = mapped_column(Score)
    availability_score: Mapped[Decimal | None] = mapped_column(Score)
    cia_score: Mapped[Decimal | None] = mapped_column(Score)
    cia_level: Mapped[int | None] = mapped_column(SmallInteger)
    poloss_score: Mapped[Decimal | None] = mapped_column(Score)
    poloss_weight_set: Mapped[str | None] = mapped_column(String(16))
    poloss_level: Mapped[int | None] = mapped_column(SmallInteger)
    computed_category: Mapped[str | None] = mapped_column(String(32))
    final_category: Mapped[str | None] = mapped_column(String(32), index=True)
    calculated_at: Mapped[datetime | None] = mapped_column(DateTime)

    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default="draft", index=True
    )
    pending_role: Mapped[str | None] = mapped_column(String(40))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    finalised_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    contributor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # The application owner as a user (for the department); set when the name matches one.
    application_owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # The final SCCA this one renews (Start renewal).
    renewal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="SET NULL"), index=True
    )
    # Brought in from a signed workbook by Administration > SCCA migration: when, in which
    # run, and the day it was approved on paper (its steps read "Approved outside BCM Tools").
    # `record_only`: a workbook of an older form, kept without ratings.
    migrated_at: Mapped[datetime | None] = mapped_column(DateTime)
    migration_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_migration_runs.id", ondelete="SET NULL"), index=True
    )
    approved_outside_on: Mapped[date | None] = mapped_column(Date)
    record_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Assessment windows: the window or BCM exception a "Windows only" reason started under,
    # and the last day the draft can be changed and submitted (None: no limit).
    window_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_assessment_windows.id", ondelete="SET NULL")
    )
    exception_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_window_exceptions.id", ondelete="SET NULL")
    )
    edit_until: Mapped[date | None] = mapped_column(Date)
    # New application: the planned go-live date (required before Submit, not in the past).
    planned_go_live: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    formula_version: Mapped[SccaFormulaVersion] = relationship()
    application = relationship("Application", foreign_keys=[application_id])
    application_owner_user = relationship("User", foreign_keys=[application_owner_user_id])
    renewal_of = relationship("SccaAssessment", remote_side=[id], foreign_keys=[renewal_of_id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    contributor = relationship("User", foreign_keys=[contributor_id])
    window = relationship("SccaAssessmentWindow", foreign_keys=[window_id])
    window_exception = relationship("SccaWindowException", foreign_keys=[exception_id])
    answers: Mapped[list["SccaAnswer"]] = relationship(cascade="all, delete-orphan")
    interdependencies: Mapped[list["SccaInterdependency"]] = relationship(
        foreign_keys="SccaInterdependency.assessment_id",
        order_by="[SccaInterdependency.direction.desc(), SccaInterdependency.seq]",
        cascade="all, delete-orphan",
    )
    recovery_values: Mapped[list["SccaRecoveryValue"]] = relationship(cascade="all, delete-orphan")
    signoffs: Mapped[list["SccaSignoff"]] = relationship(cascade="all, delete-orphan")
    comments: Mapped[list["SccaComment"]] = relationship(
        order_by="SccaComment.id", cascade="all, delete-orphan"
    )
    events: Mapped[list["SccaApprovalEvent"]] = relationship(
        order_by="SccaApprovalEvent.id", cascade="all, delete-orphan"
    )

    @property
    def in_revision(self) -> bool:
        """A draft a signer rejected, not resubmitted yet (Submit resets the sign-off rows)."""
        return self.status == "draft" and any(row.status == "rejected" for row in self.signoffs)


class SccaAnswer(db.Model):
    __tablename__ = "scca_answers"
    __table_args__ = (UniqueConstraint("assessment_id", "question_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE")
    )
    question_id: Mapped[int] = mapped_column(ForeignKey("scca_questions.id"))
    rating: Mapped[int] = mapped_column(SmallInteger)
    justification: Mapped[str | None] = mapped_column(Text)

    # Joined so loading an assessment's answers (including the reload after a commit expires
    # them) brings their questions in the same query instead of one SELECT per answer.
    question: Mapped[SccaQuestion] = relationship(lazy="joined")


class SccaInterdependency(db.Model):
    __tablename__ = "scca_interdependencies"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(10))
    seq: Mapped[int] = mapped_column(Integer)
    # The upstream/downstream application, picked from the application master.
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("applications.id", ondelete="RESTRICT"), index=True
    )
    system_name: Mapped[str] = mapped_column(String(255))
    criticality_category: Mapped[str | None] = mapped_column(String(32))
    rto: Mapped[str | None] = mapped_column(String(64))
    rpo: Mapped[str | None] = mapped_column(String(64))
    dr_capacity: Mapped[str | None] = mapped_column(String(32))
    processing_mode: Mapped[str | None] = mapped_column(String(64))
    dependency: Mapped[str | None] = mapped_column(String(10))
    workaround: Mapped[str | None] = mapped_column(Text)
    # Worked out by the app (services/scca/recovery.py).
    gaps: Mapped[str | None] = mapped_column(Text)
    # The assessor's own gap notes, kept next to the automatic ones.
    gaps_note: Mapped[str | None] = mapped_column(Text)
    # The final SCCA of `application` the category, RTO, RPO and DR capacity were taken from
    # when the row was saved (kept as stored here even after that application is reassessed).
    source_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="SET NULL")
    )

    application = relationship("Application")
    source = relationship("SccaAssessment", foreign_keys=[source_assessment_id])


class SccaRecoveryValue(db.Model):
    __tablename__ = "scca_recovery_values"
    __table_args__ = (UniqueConstraint("assessment_id", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(20))
    availability_sla: Mapped[str | None] = mapped_column(String(32))
    mtd: Mapped[str | None] = mapped_column(String(64))
    rto: Mapped[str | None] = mapped_column(String(64))
    rpo: Mapped[str | None] = mapped_column(String(64))
    ha: Mapped[str | None] = mapped_column(String(64))
    dr_capacity: Mapped[str | None] = mapped_column(String(32))
    instance_type: Mapped[str | None] = mapped_column(String(32))
    dr_type: Mapped[str | None] = mapped_column(String(32))


class SccaSignoff(db.Model):
    __tablename__ = "scca_signoffs"
    __table_args__ = (UniqueConstraint("assessment_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(40))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    # Snapshot of the user's directory profile when they were picked (shown on the reports).
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    sub_dir: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str | None] = mapped_column(String(10))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)
    # The reminder clock of a pending step (services/scca/reminders.py).
    pending_since: Mapped[datetime | None] = mapped_column(DateTime)
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Set when BCM approved this step on the approver's behalf.
    on_behalf_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    attachment_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_attachments.id", ondelete="SET NULL")
    )
    # An optional step left without a signer is skipped at Submit ("Not required").
    skipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    user = relationship("User", foreign_keys=[user_id])
    on_behalf_by = relationship("User", foreign_keys=[on_behalf_by_id])
    attachment = relationship("SccaAttachment")


class SccaComment(db.Model):
    """A review comment on one tab, written while the assessment is in approval."""

    __tablename__ = "scca_comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
    )
    tab: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    author_role: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    author = relationship("User")


class SccaApprovalEvent(db.Model):
    """Approval history: submitted, approved, rejected, recalled, finalised."""

    __tablename__ = "scca_approval_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(24))
    role: Mapped[str | None] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str | None] = mapped_column(Text)
    # Reassigned: from → to. Approved on behalf: from = the approver, plus the evidence.
    from_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    attachment_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_attachments.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    actor = relationship("User", foreign_keys=[actor_id])
    from_user = relationship("User", foreign_keys=[from_user_id])
    to_user = relationship("User", foreign_keys=[to_user_id])
    attachment = relationship("SccaAttachment")


class SccaAttachment(db.Model):
    """A file kept with an SCCA: today the evidence for an approval on someone's behalf."""

    __tablename__ = "scca_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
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

    uploaded_by = relationship("User")


class SccaNotice(db.Model):
    """A renewal notice sent for a final SCCA, so each one goes out once."""

    __tablename__ = "scca_notices"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    email_outbox_id: Mapped[int | None] = mapped_column(Integer)


class SccaSettings(db.Model):
    """Reminder, escalation and renewal-notice rules. One row, edited in Administration."""

    __tablename__ = "scca_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    reminder_after_days: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    reminder_every_days: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    escalate_after_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    extra_escalation_emails: Mapped[list] = mapped_column(JSON, default=list)
    # Also email the waiting approver's direct supervisor (users.supervisor_email) on escalation.
    escalate_to_supervisor: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    renewal_notice_days: Mapped[list] = mapped_column(JSON, default=lambda: [90, 30, 7])
    overdue_repeat_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    window_start_hour: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    window_end_hour: Mapped[int] = mapped_column(Integer, default=17, server_default="17")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User")


class SccaMigrationRun(db.Model):
    """One run of Administration > SCCA migration: who, when, and what happened to each
    workbook (`result`: imported / skipped / failed rows). `undone_at`: the run was reversed."""

    __tablename__ = "scca_migration_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    imported: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    result: Mapped[list | None] = mapped_column(JSON)
    # False while workbooks are still being added (the links are saved when it finishes).
    finished: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)
    undone_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    created_by = relationship("User", foreign_keys=[created_by_id])
    undone_by = relationship("User", foreign_keys=[undone_by_id])
