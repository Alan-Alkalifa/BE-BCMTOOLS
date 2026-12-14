"""Master business function (MoM 10 Dec): every business function a Group has put in a BIA,
for the other Groups to look up instead of typing it again.

One master row per Group and function name (`name_key`: the name without case or extra spaces);
its content is kept one version per BIA (`BiancaFunctionVersion`): updated while that BIA is a
draft, left as it was once the BIA goes on, and a later BIA of the Group (the next period) adds
the next version, so the versions show what changed. Master data > Business functions renames a
row or takes it off the lookup (`is_active`); those changes are `BiancaFunctionMasterEvent`s.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class BiancaFunctionMaster(db.Model):  # type: ignore[name-defined]  # db.Model is made at runtime
    __tablename__ = "bianca_function_masters"
    __table_args__ = (
        UniqueConstraint("org_group", "name_key", name="uq_bianca_function_master_group_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # The Group the function is of (its directorate and sub directorate as its latest BIA has
    # them).
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    sub_directorate: Mapped[str | None] = mapped_column(String(255))
    org_group: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    versions: Mapped[list["BiancaFunctionVersion"]] = relationship(
        back_populates="master",
        cascade="all, delete-orphan",
        order_by="BiancaFunctionVersion.id",
    )
    events: Mapped[list["BiancaFunctionMasterEvent"]] = relationship(
        cascade="all, delete-orphan", order_by="BiancaFunctionMasterEvent.id"
    )
    updated_by = relationship("User", foreign_keys=[updated_by_id])


class BiancaFunctionVersion(db.Model):  # type: ignore[name-defined]  # db.Model is made at runtime
    """What one BIA has for the function: its name as typed there and its Part 1 to Part 4."""

    __tablename__ = "bianca_function_versions"
    __table_args__ = (
        UniqueConstraint("master_id", "assessment_id", name="uq_bianca_function_version_bia"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    master_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_function_masters.id", ondelete="CASCADE"), index=True
    )
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    period: Mapped[str | None] = mapped_column(String(160))  # period.py: a window run or a year
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    master: Mapped[BiancaFunctionMaster] = relationship(back_populates="versions")
    assessment = relationship("BiancaAssessment")


class BiancaFunctionMasterEvent(db.Model):  # type: ignore[name-defined]  # db.Model is made at runtime
    """A change made in Master data: `renamed` (old -> new name), `deactivated`, `reactivated`."""

    __tablename__ = "bianca_function_master_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    master_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_function_masters.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    old_value: Mapped[str | None] = mapped_column(String(255))
    new_value: Mapped[str | None] = mapped_column(String(255))
    by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    by = relationship("User", foreign_keys=[by_id])
