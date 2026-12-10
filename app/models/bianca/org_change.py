"""Master data > Organization structure: the change history and the changes an HR import found.

A change is a unit's path before and after (Directorate > Sub Directorate > Group). Its kind is
derived (services/bianca/org_changes.py): only a previous path is `closed`, only a current one
`new`, the same parent `rename`, another parent `move`. HR data is often late, so a detected
change waits for an administrator (`bianca_organization_detected`) before it is history.
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class _Paths:
    kind: Mapped[str] = mapped_column(String(16))
    level: Mapped[str] = mapped_column(String(16))
    prev_directorate: Mapped[str] = mapped_column(String(255), default="")
    prev_sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    prev_org_group: Mapped[str] = mapped_column(String(255), default="")
    directorate: Mapped[str] = mapped_column(String(255), default="")
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), default="")


class OrganizationChange(_Paths, db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_organization_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    reference: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), default="manual")
    recorded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OrganizationDetected(_Paths, db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bianca_organization_detected"

    id: Mapped[int] = mapped_column(primary_key=True)
    people_moved: Mapped[int] = mapped_column(default=0)
    people_total: Mapped[int] = mapped_column(default=0)
    import_file: Mapped[str | None] = mapped_column(String(255))
    detected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    change_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_organization_changes.id", ondelete="SET NULL")
    )
    # The directory upload that proposed it (10 Dec 2026); None for the Users import's.
    source_upload_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_org_source_uploads.id", ondelete="SET NULL"), index=True
    )
