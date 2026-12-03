"""SCCA assessment windows: when a reason marked "Windows only" can be started.

- `SccaAssessmentWindow` belongs to a configuration version (copied with it, changed only by
  publishing a version).
- `SccaWindowException` is a day-to-day BCM action: one application, one reason, until a date.
- `SccaWindowNotice` records each window email, so it goes out once.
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

# A reason's `availability` (attrs of the `assessment_reason` list item).
AVAILABILITY = ("all_year", "windows")
DEFAULT_REMINDER_DAYS = [30, 14, 3]
WINDOW_NOTICE_KINDS = ("open", "reminder")


class SccaAssessmentWindow(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One campaign window of a configuration version: its reasons can be started from
    `starts_on` to `ends_on` (both inclusive). Drafts started in it can still be changed for
    `grace_days` after the end. `due_by`: an Annual review covers applications due by then.
    With `repeat_yearly` it runs every year on the same days, from `starts_on`'s year on.
    `key` stays the same when a version is copied, so the same window in the next version is
    still the same campaign (its emails go out once, its drafts stay its drafts)."""

    __tablename__ = "scca_assessment_windows"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(
        ForeignKey("scca_formula_versions.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(32), index=True, default=lambda: uuid4().hex)
    name: Mapped[str] = mapped_column(String(120))
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    grace_days: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    reminder_days: Mapped[list] = mapped_column(JSON, default=lambda: list(DEFAULT_REMINDER_DAYS))
    due_by: Mapped[date | None] = mapped_column(Date)
    # Every year on the same days (and the cut-off moves along), from the first year on.
    repeat_yearly: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class SccaWindowException(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """BCM opens one application for one reason until `ends_on`, outside the windows. For a New
    application not in the application list yet, the code and name identify it. A System
    change exception lets an overdue application take a System change."""

    __tablename__ = "scca_window_exceptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str] = mapped_column(String(20))
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL"), index=True
    )
    application_code: Mapped[str | None] = mapped_column(String(64), index=True)
    application_name: Mapped[str | None] = mapped_column(String(255))
    ends_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text)
    granted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(DateTime)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    application = relationship("Application", foreign_keys=[application_id])
    granted_by = relationship("User", foreign_keys=[granted_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    revoked_by = relationship("User", foreign_keys=[revoked_by_id])


class SccaWindowNotice(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One window email to one user: `open` (days_before 0) or a `reminder` N days before the
    end. Keyed by the window's `key`, which survives publishing a new version."""

    __tablename__ = "scca_window_notices"
    __table_args__ = (UniqueConstraint("window_key", "kind", "days_before", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    window_key: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    days_before: Mapped[int] = mapped_column(SmallInteger, default=0)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
