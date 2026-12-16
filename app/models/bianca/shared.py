"""Shared BIA links & parameterized approval steps for cancelled BIA Groups."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db

SHARED_LINK_STATUSES = (
    "pending_decision",
    "pending_approval",
    "active",
    "rejected",
    "closed_only",
    "unlinked",
)


class BiancaSharedLink(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """Tracks a cancelled BIA Group's resolution: Shared, Pending Approval, or Closed."""

    __tablename__ = "bianca_shared_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_assessment_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="CASCADE"), unique=True, index=True
    )
    source_prior_status: Mapped[str] = mapped_column(String(20))
    source_directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    source_sub_directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    source_org_group: Mapped[str | None] = mapped_column(String(255), index=True)
    target_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="SET NULL"), index=True
    )
    # pending_decision | pending_approval | active | rejected | closed_only | unlinked
    status: Mapped[str] = mapped_column(
        String(24), default="pending_decision", server_default="pending_decision", index=True
    )
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    share_note: Mapped[str | None] = mapped_column(Text)
    decision_note: Mapped[str | None] = mapped_column(Text)
    pending_step_seq: Mapped[int | None] = mapped_column(Integer)
    submitted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    source_assessment = relationship("BiancaAssessment", foreign_keys=[source_assessment_id])
    target_assessment = relationship("BiancaAssessment", foreign_keys=[target_assessment_id])
    cancelled_by = relationship("User", foreign_keys=[cancelled_by_id])
    submitted_by = relationship("User", foreign_keys=[submitted_by_id])
    signoffs: Mapped[list["BiancaSharedSignoff"]] = relationship(
        back_populates="link",
        order_by="BiancaSharedSignoff.seq",
        cascade="all, delete-orphan",
    )


class BiancaSharedSignoff(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One sequential approval step on a Shared BIA assignment."""

    __tablename__ = "bianca_shared_signoffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    link_id: Mapped[int] = mapped_column(
        ForeignKey("bianca_shared_links.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    # origin | target | shared (when deduplicated across both sides)
    side: Mapped[str] = mapped_column(String(16))
    role: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    # pending | approved | rejected | closed
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)
    pending_since: Mapped[datetime | None] = mapped_column(DateTime)
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    on_behalf_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    link = relationship("BiancaSharedLink", back_populates="signoffs")
    user = relationship("User", foreign_keys=[user_id])
    decided_by = relationship("User", foreign_keys=[decided_by_id])
    on_behalf_by = relationship("User", foreign_keys=[on_behalf_by_id])
