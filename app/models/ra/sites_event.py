"""The disasters and incidents declared in SPAPM's Sites app, read for the RA hazard page's
historical review (services/ra/sites_events.py). Sites keeps BCM Tools' building ids, so its
affected buildings are this app's buildings."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class RaSitesEvent(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One disaster or incident from the Sites app, by its reference (DS-…, IC-…): open or
    closed. `url` opens it in the Sites app."""

    __tablename__ = "ra_sites_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ref_no: Mapped[str] = mapped_column(String(20), unique=True)
    # disaster or incident, by its hazard in the Sites app.
    type: Mapped[str] = mapped_column(String(8))
    hazard_code: Mapped[str] = mapped_column(String(8), index=True)
    hazard_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(8))
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    radius_m: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    magnitude: Mapped[Decimal | None] = mapped_column(Numeric(3, 1))
    url: Mapped[str | None] = mapped_column(String(500))
    # When the Sites app last changed it, and when this app last read it.
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    read_at: Mapped[datetime] = mapped_column(DateTime)

    locations: Mapped[list[RaSitesEventLocation]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )


class RaSitesEventLocation(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """A building a Sites event affected (within its radius, or its own building), and how far
    it is from the event point."""

    __tablename__ = "ra_sites_event_locations"
    __table_args__ = (
        UniqueConstraint("event_id", "location_id", name="uq_ra_sites_event_locations"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("ra_sites_events.id", ondelete="CASCADE"), index=True
    )
    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), index=True
    )
    distance_km: Mapped[Decimal] = mapped_column(Numeric(8, 2))

    event: Mapped[RaSitesEvent] = relationship(back_populates="locations")
