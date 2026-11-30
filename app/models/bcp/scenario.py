"""Master data > BCP scenario and procedure: the scenarios of each workaround condition and their
standard procedures, edited live (no draft).

A BCP never reads these tables: a BCP configuration version takes a copy of them (its
`scenarios` part) when it is drafted, saved, submitted and published
(services/bcp/scenario_master.apply), so a BCP keeps the procedures it was made with.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class BcpScenario(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bcp_scenarios"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    condition_code: Mapped[str] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    procedures: Mapped[list["BcpProcedure"]] = relationship(
        order_by="BcpProcedure.sort_order", cascade="all, delete-orphan"
    )


class BcpProcedure(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bcp_procedures"
    __table_args__ = (UniqueConstraint("scenario_id", "code", name="uq_bcp_procedures_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scenario_id: Mapped[int] = mapped_column(
        ForeignKey("bcp_scenarios.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(255))
    procedure: Mapped[str] = mapped_column(Text)
    form: Mapped[str | None] = mapped_column(Text, default="")
    pic: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
