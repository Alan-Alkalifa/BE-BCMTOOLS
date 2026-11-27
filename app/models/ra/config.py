"""RA reference data, versioned like the SCCA formula: hazards and their categories, the
Lampiran rating guides, the risk matrix and the suggested mitigation strategies."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class RaFormulaVersion(db.Model):
    """One RA configuration version of a kind (RA or RA Branch): hazards and guides, sign-off
    steps, statements and notes. Per kind one is active (`is_active`, status "active"), at
    most one is a draft and the others are retired. An assessment keeps its version."""

    __tablename__ = "ra_formula_versions"
    # Codes (V.4, V.5, …) are numbered per kind, so RA and RA Branch can both have V.4.
    __table_args__ = (UniqueConstraint("kind", "code", name="uq_ra_formula_versions_kind_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(
        String(16), default="head_office", server_default="head_office"
    )
    name: Mapped[str] = mapped_column(String(255))
    renewal_months: Mapped[int] = mapped_column(SmallInteger, default=12, server_default="12")
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(
        String(10), default="draft", server_default="draft", index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)
    instructions: Mapped[str | None] = mapped_column(Text)
    # Texts shown on the assessment; NULL falls back to the defaults (services/ra/texts.py).
    signoff_statement: Mapped[str | None] = mapped_column(Text)
    signoff_statement_en: Mapped[str | None] = mapped_column(Text)
    risk_summary_note: Mapped[str | None] = mapped_column(Text)
    risk_summary_note_en: Mapped[str | None] = mapped_column(Text)
    # The card on an RA the building approver signs first (its building waits for approval).
    building_pending_note_en: Mapped[str | None] = mapped_column(Text)
    hazard_intro: Mapped[str | None] = mapped_column(Text)
    type_description: Mapped[str | None] = mapped_column(Text)
    # The sign-off steps in approval order (services/ra/texts.py): [{"code", "label", "title",
    # "mandatory", "signer_mode", "signer_roles", "report_box"}]. JSON without DEFAULT (MySQL);
    # NULL uses the workbook's default steps.
    signoff_steps: Mapped[list | None] = mapped_column(JSON)
    based_on_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_formula_versions.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    based_on = relationship("RaFormulaVersion", remote_side=[id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    requested_by = relationship("User", foreign_keys=[requested_by_id])
    published_by = relationship("User", foreign_keys=[published_by_id])

    categories: Mapped[list[RaHazardCategory]] = relationship(
        order_by="RaHazardCategory.sort_order", cascade="all, delete-orphan"
    )
    hazards: Mapped[list[RaHazard]] = relationship(
        order_by="RaHazard.no", cascade="all, delete-orphan"
    )
    guides: Mapped[list[RaRatingGuide]] = relationship(cascade="all, delete-orphan")
    matrix: Mapped[list[RaRiskMatrix]] = relationship(cascade="all, delete-orphan")
    mitigation_examples: Mapped[list[RaMitigationExample]] = relationship(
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

    hazards: Mapped[list[RaHazard]] = relationship(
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


class RaStepSigner(db.Model):
    """The live default or fixed signer of a sign-off step, per kind and step code (picked on
    Administration > RA configuration > Sign-off steps). Not versioned, like SCCA's."""

    __tablename__ = "ra_step_signers"
    __table_args__ = (UniqueConstraint("kind", "step_code", name="uq_ra_step_signers_kind_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    step_code: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    user = relationship("User", foreign_keys=[user_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
