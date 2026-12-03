"""SCCA configuration versions: questions, guides, formula, standards, lists, steps, notes."""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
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

from ...extensions import db
from .constants import Score

if TYPE_CHECKING:
    from .window import SccaAssessmentWindow


class SccaFormulaVersion(db.Model):
    """One SCCA configuration version: questions, guides, formula, choice lists, sign-off
    steps and rating notes. One is active; at most one is a draft; the rest are retired.
    An SCCA is always read with the version it was created under."""

    __tablename__ = "scca_formula_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(10), default="draft", server_default="draft", index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)
    renewal_months: Mapped[int] = mapped_column(SmallInteger, default=24, server_default="24")
    based_on_id: Mapped[int | None] = mapped_column(
        ForeignKey("scca_formula_versions.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # DR decision: settings, DR type catalogue and system characteristics (services/scca/dr.py).
    dr_config: Mapped[dict | None] = mapped_column(JSON)

    created_by = relationship("User", foreign_keys=[created_by_id])
    requested_by = relationship("User", foreign_keys=[requested_by_id])
    published_by = relationship("User", foreign_keys=[published_by_id])
    based_on = relationship("SccaFormulaVersion", remote_side=[id])
    list_items: Mapped[list["SccaListItem"]] = relationship(
        order_by="[SccaListItem.list, SccaListItem.sort_order]", cascade="all, delete-orphan"
    )
    steps: Mapped[list["SccaSignoffStep"]] = relationship(
        order_by="SccaSignoffStep.sort_order", cascade="all, delete-orphan"
    )
    rating_notes: Mapped[list["SccaRatingNote"]] = relationship(
        order_by="SccaRatingNote.sort_order", cascade="all, delete-orphan"
    )
    windows: Mapped[list["SccaAssessmentWindow"]] = relationship(
        "SccaAssessmentWindow",
        order_by="[SccaAssessmentWindow.starts_on, SccaAssessmentWindow.sort_order]",
        cascade="all, delete-orphan",
    )

    @property
    def is_active(self) -> bool:
        return self.status == "active"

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

    # Selectin so a version's questions load all their options in one query (the config
    # payload reads every question's options).
    options: Mapped[list["SccaQuestionOption"]] = relationship(
        order_by="SccaQuestionOption.rating.desc()",
        cascade="all, delete-orphan",
        lazy="selectin",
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
    # The bands as numbers, for the gap checks (the text above is what the reports print).
    # A missing "to" means no upper bound ("over 48 hours"); no uptime minimum = not checked.
    mtd_from_h: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    mtd_to_h: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    rto_from_h: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    rto_to_h: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    uptime_min_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    # What the CIMBN recovery architecture standard block of an SCCA is (read-only on the
    # Recovery tab): RPO, HA and DR type are codes of the version's `rpo`, `ha` and `dr_type`
    # lists, DR capacity a percentage. Empty: not set in the configuration.
    ha: Mapped[str | None] = mapped_column(String(64))
    rpo: Mapped[str | None] = mapped_column(String(32))
    dr_capacity: Mapped[str | None] = mapped_column(String(32))
    dr_type: Mapped[str | None] = mapped_column(String(32))


class SccaListItem(db.Model):
    """One value of a choice list (deployment model, RPO, ...) in a configuration version.
    `code` is what an SCCA stores; it never changes once used. `attrs` holds what the rules
    read: hours, rank, percent, counts_for_a3, a3_rating, colour, ..."""

    __tablename__ = "scca_list_items"
    __table_args__ = (UniqueConstraint("formula_version_id", "list", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(
        ForeignKey("scca_formula_versions.id", ondelete="CASCADE")
    )
    list: Mapped[str] = mapped_column(String(32))
    code: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(255))
    report_text: Mapped[str | None] = mapped_column(String(255))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    attrs: Mapped[dict] = mapped_column(JSON, default=dict)


class SccaSignoffStep(db.Model):
    """One sign-off step of a configuration version, in approval order."""

    __tablename__ = "scca_signoff_steps"
    __table_args__ = (UniqueConstraint("formula_version_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(
        ForeignKey("scca_formula_versions.id", ondelete="CASCADE")
    )
    code: Mapped[str] = mapped_column(String(40))
    sort_order: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255))
    short: Mapped[str] = mapped_column(String(64))
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # chosen: picked per SCCA; default: prefilled, can be changed; fixed: always that user.
    signer_mode: Mapped[str] = mapped_column(String(10), default="chosen", server_default="chosen")
    # Role codes allowed to sign; empty = anyone with SCCA access.
    signer_roles: Mapped[list] = mapped_column(JSON, default=list)
    excel_box: Mapped[int | None] = mapped_column(SmallInteger)
    comments_all_tabs: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class SccaStepSigner(db.Model):
    """The live settings of a step, by step code: its default or fixed signer and whether its
    signer comments on every tab. Not part of a version, so a change reaches drafts, the next
    Submit and every SCCA in approval at once."""

    __tablename__ = "scca_step_signers"

    id: Mapped[int] = mapped_column(primary_key=True)
    step_code: Mapped[str] = mapped_column(String(40), unique=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Comments on every tab at this step (live, every SCCA in approval); None follows the
    # SCCA's configuration version.
    comments_all_tabs: Mapped[bool | None] = mapped_column(Boolean)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    user = relationship("User", foreign_keys=[user_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])


class SccaRatingNote(db.Model):
    """A workbook note under a question, checked as a warning: follows (when Q is rated R,
    others should be R too), a3 (A3 from the interdependencies), i4 (I4 from the count)."""

    __tablename__ = "scca_rating_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(
        ForeignKey("scca_formula_versions.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
