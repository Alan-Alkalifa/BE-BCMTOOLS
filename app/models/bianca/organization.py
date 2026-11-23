"""Organizational units added in Master data, alongside the live HR hierarchy."""

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class OrganizationUnit(db.Model):
    __tablename__ = "bianca_organization_units"
    __table_args__ = (
        UniqueConstraint(
            "directorate", "sub_directorate", "org_group", name="uq_bianca_organization_path"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    directorate: Mapped[str] = mapped_column(String(255))
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), default="")
    code: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    is_active: Mapped[bool] = mapped_column(default=True)
    hr_overlay: Mapped[bool] = mapped_column(default=False)
