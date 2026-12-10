"""The organization structure in effect: one row per unit at every level (Directorate, Sub
Directorate, Group), from LDAP, HR's corrections, a manual change or the BIA (`origin`).

Until 2026-12-02 the structure was read from the users' HR fields and these rows only held
extra details (`hr_overlay`); that column is kept for older builds but no longer read."""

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
    # The unit one level up (D98, 10 Dec 2026); None for a Directorate. Kept in step with the
    # three name columns by services/bianca/organization.link_parent.
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_organization_units.id", ondelete="SET NULL"), index=True
    )
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    is_active: Mapped[bool] = mapped_column(default=True)
    hr_overlay: Mapped[bool] = mapped_column(default=False)
    # ldap | hr | manual | bia (services/bianca/organization.py ORIGINS).
    origin: Mapped[str] = mapped_column(String(8), default="manual", server_default="manual")
    updated_by_import_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_organization_imports.id", ondelete="SET NULL")
    )
