"""RA and RA Branch assessment windows, as SCCA's (models/scca/window.py): when a reason marked
"Windows only" can be started.

- `RaAssessmentWindow` belongs to a configuration version of one module (copied with it, changed
  only by publishing a version).
- `RaWindowException` is a day-to-day BCM action: one building or branch, one reason, until a
  date.
- `RaWindowNotice` records each window email, so it goes out once.
"""

from __future__ import annotations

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
from ..scca.window import DEFAULT_REMINDER_DAYS


class RaAssessmentWindow(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One campaign window of a configuration version: its reasons can be started from
    `starts_on` to `ends_on` (both inclusive). Drafts started in it can still be changed for
    `grace_days` after the end. `due_by`: an Annual review covers buildings due by then. With
    `repeat_yearly` it runs every year on the same days, from `starts_on`'s year on. `key` stays
    the same when a version is copied, so the same window in the next version is still the same
    campaign (its emails go out once, its drafts stay its drafts)."""

    __tablename__ = "ra_assessment_windows"

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(
        ForeignKey("ra_formula_versions.id", ondelete="CASCADE"), index=True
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


class RaWindowException(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """BCM opens one building or branch for one reason until `ends_on`, outside the windows. A
    new building not registered yet is named by `location_name`. A Structural change exception
    lets a building with an overdue renewal take a Structural change."""

    __tablename__ = "ra_window_exceptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    reason: Mapped[str] = mapped_column(String(32))
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="SET NULL"), index=True
    )
    location_name: Mapped[str | None] = mapped_column(String(255))
    ends_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text)
    granted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(DateTime)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    location = relationship("RaLocation", foreign_keys=[location_id])
    granted_by = relationship("User", foreign_keys=[granted_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    revoked_by = relationship("User", foreign_keys=[revoked_by_id])


class RaWindowNotice(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One window email to one user: `open` (days_before 0) or a `reminder` N days before the
    end. Keyed by the window's `key`, which survives publishing a new version, and the module
    (RA and RA Branch can each have a window with the same key after the period's conversion)."""

    __tablename__ = "ra_window_notices"
    __table_args__ = (
        UniqueConstraint(
            "kind", "window_key", "notice", "days_before", "user_id", name="uq_ra_window_notices"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    window_key: Mapped[str] = mapped_column(String(32), index=True)
    notice: Mapped[str] = mapped_column(String(20))
    days_before: Mapped[int] = mapped_column(SmallInteger, default=0)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
