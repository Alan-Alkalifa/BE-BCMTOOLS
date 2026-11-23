"""Master data > Master MTD: the MTD choices of the BIA, edited live (no draft).

Two kinds of rows, each kept in its own order:
- `suggested`: the Suggested MTD durations of Part 1 (workbook MST_MTD Time, "Suggested").
- `option`: the Expected MTD (Part 2a, IT) and dependency MTD (Part 2b, non-IT) choices, with
  their Business Function Category (workbook MST_MTD Time "UpDownStream" and BIA Category).

A BIA never reads this table: a BIA configuration version takes a copy of it when the version
is drafted, saved, submitted and published (services/bianca/mtd_master.py), so a published
version, and the BIAs that use it, keep the choices they were made with.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class BiancaMtd(db.Model):
    __tablename__ = "bianca_mtd_master"
    __table_args__ = (UniqueConstraint("kind", "value", name="uq_bianca_mtd_master_value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    sort_order: Mapped[int] = mapped_column(default=0)
    # Only `option` rows have a code; Suggested MTD is identified by its duration.
    code: Mapped[str | None] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(32))
    use_it: Mapped[bool] = mapped_column(default=False)
    use_non_it: Mapped[bool] = mapped_column(default=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
