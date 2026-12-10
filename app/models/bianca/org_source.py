"""Administration > Organization structure: the directory (LDAP) and HR data, one copy per
upload, and the people for whom a BCM Admin chose the HR unit (D94, D97, 10 Dec 2026).

The directory is the primary source; the HR data is only compared with it. Until the LDAP
connection exists, both come as an export file with the HR columns. The file itself is not kept,
only each person's NIP, name and unit (services/bianca/org_sources.py).
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class OrgSourceUpload(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_org_source_uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    # directory | hr (org_sources.SOURCES).
    source: Mapped[str] = mapped_column(String(16), index=True)
    file_name: Mapped[str] = mapped_column(String(255))
    people: Mapped[int] = mapped_column(default=0)
    # Why no unit changes were proposed (the safeguard, D98 Q20); None when they were.
    warning: Mapped[str | None] = mapped_column(String(255))
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OrgSourcePerson(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_org_source_people"
    __table_args__ = (Index("ix_bianca_org_source_people_upload_nip", "upload_id", "nip"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_org_source_uploads.id", ondelete="CASCADE")
    )
    nip: Mapped[str] = mapped_column(String(64))
    name: Mapped[str | None] = mapped_column(String(255))
    directorate: Mapped[str] = mapped_column(String(255), default="")
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), default="")


class OrgUnitOverride(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """ "Use HR data" for one person: the app places them in this HR unit instead of the
    directory's, until someone stops it or the directory shows the same unit."""

    __tablename__ = "bianca_org_unit_overrides"

    id: Mapped[int] = mapped_column(primary_key=True)
    nip: Mapped[str] = mapped_column(String(64), index=True)
    directorate: Mapped[str] = mapped_column(String(255), default="")
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), default="")
    reason: Mapped[str] = mapped_column(Text)
    set_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    set_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # stopped (by a person) | caught_up (the directory shows the same unit).
    end_reason: Mapped[str | None] = mapped_column(String(16))
