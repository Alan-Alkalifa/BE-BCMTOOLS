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

CATEGORIES = ("Critical", "Very Important", "Important", "Necessary", "Other")
ASSESSMENT_REASONS = ("new_application", "annual_review", "system_change")
# Workbook: "On Premises/ SaaS/ PaaS/ IaaS". "On-premise" is the stored value for On Premises.
DEPLOYMENT_MODELS = ("On-premise", "SaaS", "PaaS", "IaaS")
BUSINESS_DAYS = ("Mon-Fri", "Mon-Sat", "Mon-Sun")
BUSINESS_HOURS = ("08-18", "08-21", "00-24")
DIMENSIONS = ("C", "I", "A", "P")
OVERRIDE_TYPES = ("upgrade", "downgrade")
DIRECTIONS = ("upstream", "downstream")
DEPENDENCIES = ("Full", "Partial", "No")
RECOVERY_KINDS = ("current_it", "business", "regulatory", "cimbn_standard", "final")
# 1-24 h, plus 36/48/72 h so the Necessary (24-48 h) and Other (> 48 h) MTD bands fit.
RECOVERY_EXTRA_HOURS = (36, 48, 72)
RECOVERY_HOURS = (
    "NA",
    *(str(hour) for hour in range(1, 25)),
    *(str(hour) for hour in RECOVERY_EXTRA_HOURS),
)
RECOVERY_RPO = ("LDB", "NA", "LST")
RECOVERY_HA = ("Yes (Prod)", "Active - Active", "Active - Passive", "No")
RECOVERY_INSTANCE = ("Shared", "Different")
RECOVERY_DR_TYPES = ("Hot DR", "Warm DR", "Cold DR")
RECOVERY_DR_CAPACITY = ("100%", "50% - 50%", "NA")
PROCESSING_MODES = ("Online", "Batch")
RECOVERY_KIND_FIELDS = {
    "current_it": ("availability_sla", "rto", "rpo", "ha", "dr_capacity", "instance_type"),
    "business": ("availability_sla", "mtd", "rto", "rpo", "dr_capacity"),
    "regulatory": ("mtd", "rto", "rpo"),
    "cimbn_standard": ("availability_sla", "rto", "rpo", "ha", "dr_capacity", "dr_type"),
    "final": ("availability_sla", "mtd", "rto", "rpo", "ha", "dr_capacity"),
}
RECOVERY_KIND_LABELS = {
    "current_it": "Current IT committed values",
    "business": "Business requirements",
    "regulatory": "Regulatory requirements",
    "cimbn_standard": "CIMBN recovery architecture standard",
    "final": "Final system characteristics",
}
RECOVERY_VALUE_FIELDS = (
    "availability_sla",
    "mtd",
    "rto",
    "rpo",
    "ha",
    "dr_capacity",
    "instance_type",
    "dr_type",
)
SIGNOFF_ROLES = (
    "system_user_lead",
    "it_support_pic",
    "enterprise_architecture",
    "service_level_mgmt",
    "app_owner_d2",
    "app_owner_d1",
    "it_support_approval",
    "bcm_acknowledgement",
)

Score = Numeric(6, 4)


class SccaFormulaVersion(db.Model):
    __tablename__ = "scca_formula_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    questions: Mapped[list["SccaQuestion"]] = relationship(
        order_by="SccaQuestion.sort_order", cascade="all, delete-orphan"
    )
    weights: Mapped[list["SccaWeight"]] = relationship(cascade="all, delete-orphan")
    thresholds: Mapped[list["SccaLevelThreshold"]] = relationship(cascade="all, delete-orphan")
    matrix: Mapped[list["SccaCategoryMatrix"]] = relationship(cascade="all, delete-orphan")
    recovery_standards: Mapped[list["SccaRecoveryStandard"]] = relationship(
        order_by="SccaRecoveryStandard.sort_order", cascade="all, delete-orphan"
    )


class SccaQuestion(db.Model):
    __tablename__ = "scca_questions"
    __table_args__ = (UniqueConstraint("formula_version_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))
    dimension: Mapped[str] = mapped_column(String(1))
    code: Mapped[str] = mapped_column(String(8))
    sort_order: Mapped[int] = mapped_column(Integer)
    component: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(255))
    question: Mapped[str] = mapped_column(Text)

    options: Mapped[list["SccaQuestionOption"]] = relationship(
        order_by="SccaQuestionOption.rating.desc()", cascade="all, delete-orphan"
    )


class SccaQuestionOption(db.Model):
    __tablename__ = "scca_question_options"
    __table_args__ = (UniqueConstraint("question_id", "rating"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("scca_questions.id"))
    rating: Mapped[int] = mapped_column(SmallInteger)
    label: Mapped[str] = mapped_column(String(32))
    guidance: Mapped[str | None] = mapped_column(Text)


class SccaWeight(db.Model):
    __tablename__ = "scca_weights"
    __table_args__ = (UniqueConstraint("formula_version_id", "scope", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))
    scope: Mapped[str] = mapped_column(String(16))
    key: Mapped[str] = mapped_column(String(8))
    weight: Mapped[Decimal] = mapped_column(Score)


class SccaLevelThreshold(db.Model):
    __tablename__ = "scca_level_thresholds"
    __table_args__ = (UniqueConstraint("formula_version_id", "kind", "level"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))
    kind: Mapped[str] = mapped_column(String(8))
    level: Mapped[int] = mapped_column(SmallInteger)
    min_score: Mapped[Decimal] = mapped_column(Score)


class SccaCategoryMatrix(db.Model):
    __tablename__ = "scca_category_matrix"
    __table_args__ = (UniqueConstraint("formula_version_id", "cia_level", "poloss_level"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))
    cia_level: Mapped[int] = mapped_column(SmallInteger)
    poloss_level: Mapped[int] = mapped_column(SmallInteger)
    category: Mapped[str] = mapped_column(String(32))


class SccaRecoveryStandard(db.Model):
    __tablename__ = "scca_recovery_standards"
    __table_args__ = (UniqueConstraint("formula_version_id", "category"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))
    category: Mapped[str] = mapped_column(String(32))
    sort_order: Mapped[int] = mapped_column(Integer)
    mtd: Mapped[str | None] = mapped_column(String(64))
    rto: Mapped[str | None] = mapped_column(String(64))
    uptime: Mapped[str | None] = mapped_column(String(64))


class SccaAssessment(db.Model):
    __tablename__ = "scca_assessments"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("scca_formula_versions.id"))

    ref_no: Mapped[str | None] = mapped_column(String(20), unique=True)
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

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    formula_version: Mapped[SccaFormulaVersion] = relationship()
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    answers: Mapped[list["SccaAnswer"]] = relationship(cascade="all, delete-orphan")
    interdependencies: Mapped[list["SccaInterdependency"]] = relationship(
        order_by="[SccaInterdependency.direction.desc(), SccaInterdependency.seq]",
        cascade="all, delete-orphan",
    )
    recovery_values: Mapped[list["SccaRecoveryValue"]] = relationship(cascade="all, delete-orphan")
    signoffs: Mapped[list["SccaSignoff"]] = relationship(cascade="all, delete-orphan")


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

    question: Mapped[SccaQuestion] = relationship()


class SccaInterdependency(db.Model):
    __tablename__ = "scca_interdependencies"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("scca_assessments.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(10))
    seq: Mapped[int] = mapped_column(Integer)
    system_name: Mapped[str] = mapped_column(String(255))
    criticality_category: Mapped[str | None] = mapped_column(String(32))
    rto: Mapped[str | None] = mapped_column(String(64))
    rpo: Mapped[str | None] = mapped_column(String(64))
    dr_capacity: Mapped[str | None] = mapped_column(String(32))
    processing_mode: Mapped[str | None] = mapped_column(String(64))
    dependency: Mapped[str | None] = mapped_column(String(10))
    workaround: Mapped[str | None] = mapped_column(Text)
    gaps: Mapped[str | None] = mapped_column(Text)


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
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    sub_dir: Mapped[str | None] = mapped_column(String(255))
