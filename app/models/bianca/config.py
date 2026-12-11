"""Versioned BIA parameters. Published payloads are immutable."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class BiancaConfigVersion(db.Model):
    __tablename__ = "bianca_config_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="draft")
    # Database-enforced singleton active/draft; retired versions have NULL slots.
    slot: Mapped[str | None] = mapped_column(String(10), unique=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    payload: Mapped[dict] = mapped_column(JSON)
    based_on_id: Mapped[int | None] = mapped_column(ForeignKey("bianca_config_versions.id"))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    windows = relationship(
        "BiancaAssessmentWindow",
        order_by="BiancaAssessmentWindow.sort_order, BiancaAssessmentWindow.id",
        cascade="all, delete-orphan",
    )
