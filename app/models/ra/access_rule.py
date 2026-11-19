"""RA configuration > Access scope: who may start Annual reviews and Structural changes of a
location, see its renewals and generate annual reviews (services/ra/scope.py), as SCCA's.

A user is in scope when any active rule matches them. The rules are live settings, like the
reminder rules: not part of a configuration version, and each change is in the audit log.
"""

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db

# The reasons that pick a location with a final RA (New building picks one without).
SCOPED_REASONS = ("annual_review", "structural_change")
RENEWAL_STATUSES = ("overdue", "due_30", "due_90", "active")


class RaAccessRule(db.Model):
    __tablename__ = "ra_access_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # Organization levels the rule covers (e.g. ["D-1", "D-2"]); ignored when `user_ids` is set.
    levels: Mapped[list] = mapped_column(JSON, default=list)
    # Empty: the locations of the user's own directorate. Otherwise: these directorates.
    directorates: Mapped[list] = mapped_column(JSON, default=list)
    # head_office, branch; empty = both.
    kinds: Mapped[list] = mapped_column(JSON, default=list)
    # Reason codes the rule opens (annual_review, structural_change).
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    # For Annual review: overdue, due_30, due_90, active; empty = all.
    renewal_statuses: Mapped[list] = mapped_column(JSON, default=list)
    # Highest residual risk of the location's last final RA (Low, Medium, High); empty = all.
    risk_levels: Mapped[list] = mapped_column(JSON, default=list)
    can_generate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Levels a generated annual review's LICOM may have (from any directorate).
    contributor_levels: Mapped[list] = mapped_column(JSON, default=lambda: ["D-2"])
    # Optional: only these users (a named stand-in); then `valid_until` is required.
    user_ids: Mapped[list] = mapped_column(JSON, default=list)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User")
