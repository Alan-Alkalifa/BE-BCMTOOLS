"""SCCA configuration > Access scope: who may start Annual reviews and System changes, see their
directorate's renewals and generated drafts, and generate annual reviews (services/scca/scope.py).

A user is in scope when any active rule matches them. The rules are live settings, like the
reminder rules: not part of a configuration version, and each change is in the audit log.
"""

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db

RENEWAL_STATUSES = ("overdue", "due_30", "due_90", "active")


class SccaAccessRule(db.Model):
    __tablename__ = "scca_access_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # Organization levels the rule covers (e.g. ["D-1", "D-2"]); ignored when `user_ids` is set.
    levels: Mapped[list] = mapped_column(JSON, default=list)
    # Empty: the applications of the user's own directorate. Otherwise: the applications of
    # these directorates.
    directorates: Mapped[list] = mapped_column(JSON, default=list)
    # Reason codes the rule opens (annual_review, system_change).
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    # Application categories (of the last final SCCA); empty = all.
    categories: Mapped[list] = mapped_column(JSON, default=list)
    # For Annual review: overdue, due_30, due_90, active; empty = all.
    renewal_statuses: Mapped[list] = mapped_column(JSON, default=list)
    can_generate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Levels a generated annual review's contributor may have (from any directorate).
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
