"""BIANCA master MTD: the MTD choices of the BIA (Administration > Master data > Master MTD).

One row per choice ("1 hour", "2 days", "NA", ...), with the Business Function Category it gives
(the workbook's BIA Category sheet), its length in hours (for DAAT and the MTD comparisons) and
where it is offered: `for_it` in Part 2a (the function's Expected MTD), `for_non_it` in Part 2b
(an upstream / downstream MTD). BIAs keep the chosen name as a copy, so renaming or deactivating
a choice never changes a BIA already made.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class BiancaMtd(db.Model):
    __tablename__ = "bianca_mtds"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    # Business Critical, Important or Others; empty for NA and SLA (no category).
    category: Mapped[str | None] = mapped_column(String(32))
    # Its length in hours (1 day = 24, 1 week = 168); empty for NA and SLA.
    hours: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    for_it: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    for_non_it: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    description: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User", foreign_keys=[updated_by_id])
