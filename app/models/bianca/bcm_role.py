"""Operational BCM appointments, independent of authorization roles."""

from typing import Literal, get_args

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db

BcmRole = Literal["bcm_head", "bcm_admin", "bcm_coordinator"]
BCM_ROLES = get_args(BcmRole)


class BcmRoleAssignment(db.Model):
    __tablename__ = "bianca_bcm_role_assignments"
    __table_args__ = (UniqueConstraint("role", "user_id", name="uq_bianca_bcm_role_user"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    description: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(default=True)
