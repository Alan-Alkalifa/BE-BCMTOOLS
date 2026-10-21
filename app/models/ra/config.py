"""RA reference data, versioned like the SCCA formula: hazards and their categories, the
Lampiran rating guides, the risk matrix and the suggested mitigation strategies."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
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
