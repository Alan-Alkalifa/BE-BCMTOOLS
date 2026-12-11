"""BIANCA assessment windows: when a reason marked "Windows only" can be started.

- `BiancaAssessmentWindow` belongs to a BIA configuration version (copied with it, changed only
  by publishing a version).
- `BiancaWindowException` is a day-to-day BCM action: one Group, one reason, until a date.
- `BiancaWindowNotice` records each window email, so it goes out once.
"""

from datetime import date, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db

AVAILABILITY = ("all_year", "windows")
DEFAULT_REMINDER_DAYS = [30, 14, 3]
WINDOW_NOTICE_KINDS = ("open", "reminder")
BIA_WINDOW_REASONS = (
    ("new_group", "Initial assessment"),
    ("annual_review", "Annual review"),
)


class BiancaAssessmentWindow(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One campaign window of a BIA configuration version: its reasons can be started from
    `starts_on` to `ends_on` (both inclusive). Unsubmitted drafts started in it can still be
    changed for `grace_days` after the end. `due_by`: an Annual review covers Groups due by then.
    With `repeat_yearly` it runs every year on the same days, from `starts_on`'s year on."""

    __tablename__ = "bianca_assessment_windows"

    id: Mapped[int] = mapped_column(primary_key=True)
    config_version_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_config_versions.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(32), index=True, default=lambda: uuid4().hex)
    name: Mapped[str] = mapped_column(String(120))
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    grace_days: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    reminder_days: Mapped[list] = mapped_column(JSON, default=lambda: list(DEFAULT_REMINDER_DAYS))
    due_by: Mapped[date | None] = mapped_column(Date)
    repeat_yearly: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class BiancaWindowException(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """BCM opens one Group for one reason until `ends_on`, outside the windows. An Annual
    review exception ignores the window's due-by cut-off."""

    __tablename__ = "bianca_window_exceptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str] = mapped_column(String(20))
    directorate: Mapped[str] = mapped_column(String(255))
    sub_directorate: Mapped[str] = mapped_column(String(255), default="")
    org_group: Mapped[str] = mapped_column(String(255), index=True)
    ends_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text)
    granted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(DateTime)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    granted_by = relationship("User", foreign_keys=[granted_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    revoked_by = relationship("User", foreign_keys=[revoked_by_id])


class BiancaWindowNotice(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One window email to one user: `open` (days_before 0) or a `reminder` N days before the
    end. Keyed by the window's `key`, which survives publishing a new version."""

    __tablename__ = "bianca_window_notices"
    __table_args__ = (UniqueConstraint("window_key", "kind", "days_before", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    window_key: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    days_before: Mapped[int] = mapped_column(SmallInteger, default=0)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
