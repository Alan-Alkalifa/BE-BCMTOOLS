"""Administration > Organization structure: the unit lists HR (and, for now, an LDAP export)
upload, each kept as it came with its original file.

An upload stays a `preview` until someone confirms or discards it; confirming applies its
differences to the structure (services/bianca/org_imports.py). `base_change_id` is the latest
recorded change when the file came in: a change recorded after it makes the preview stale.
"""

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, LargeBinary, String, func
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db


class OrganizationImport(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_organization_imports"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(8))
    file_name: Mapped[str] = mapped_column(String(255))
    file: Mapped[bytes] = deferred(
        mapped_column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False)
    )
    effective_date: Mapped[date] = mapped_column(Date)
    reference: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="preview", index=True)
    counts: Mapped[dict | None] = mapped_column(JSON)
    base_change_id: Mapped[int | None] = mapped_column()
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    confirmed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)

    units: Mapped[list["OrganizationImportUnit"]] = relationship(
        order_by="OrganizationImportUnit.line",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    uploaded_by = relationship("User", foreign_keys=[uploaded_by_id])
    confirmed_by = relationship("User", foreign_keys=[confirmed_by_id])


class OrganizationImportUnit(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_organization_import_units"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_organization_imports.id", ondelete="CASCADE"), index=True
    )
    line: Mapped[int] = mapped_column()
    directorate: Mapped[str] = mapped_column(String(255))
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), default="")
    code: Mapped[str | None] = mapped_column(String(64))
