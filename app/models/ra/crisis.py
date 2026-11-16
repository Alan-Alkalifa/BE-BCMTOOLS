"""Crisis events declared on the location map, their history, and the crisis playbook."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db
from .location import RaLocation


class RaPlaybook(db.Model):
    """BCM's standard crisis steps for one hazard code. `reviewed` is false for the starter
    steps seeded with the module until someone in BCM saves them."""

    __tablename__ = "ra_playbooks"

    id: Mapped[int] = mapped_column(primary_key=True)
    hazard_code: Mapped[str] = mapped_column(String(8), unique=True)
    reviewed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User", foreign_keys=[updated_by_id])
    steps: Mapped[list[RaPlaybookStep]] = relationship(
        order_by="[RaPlaybookStep.phase_order, RaPlaybookStep.seq]", cascade="all, delete-orphan"
    )


class RaPlaybookStep(db.Model):
    __tablename__ = "ra_playbook_steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    playbook_id: Mapped[int] = mapped_column(
        ForeignKey("ra_playbooks.id", ondelete="CASCADE"), index=True
    )
    phase: Mapped[str] = mapped_column(String(16))
    # PLAYBOOK_PHASES index, so steps sort immediate, stabilise, recover.
    phase_order: Mapped[int] = mapped_column(Integer)
    seq: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)


class RaHazardType(db.Model):
    """Whether a hazard (by code, the codes both workbooks share) is a disaster or an incident.
    A live setting (Administration > RA configuration > Disaster or incident), audited. A hazard
    without a row follows DISASTER_CATEGORY (services/ra/crisis.py: hazard_types)."""

    __tablename__ = "ra_hazard_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    hazard_code: Mapped[str] = mapped_column(String(8), unique=True)
    type: Mapped[str] = mapped_column(String(8))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User", foreign_keys=[updated_by_id])


class RaCrisisEvent(db.Model):
    """A crisis happening now (open) or in the past (closed): a hazard at a point, usually a
    location's pin, with the radius of the affected area."""

    __tablename__ = "ra_crisis_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ref_no: Mapped[str] = mapped_column(String(20), unique=True)
    hazard_code: Mapped[str] = mapped_column(String(8), index=True)
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="SET NULL"), index=True
    )
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    radius_m: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    # pending (declared, waiting for someone else's approval), open, closed, rejected.
    status: Mapped[str] = mapped_column(
        String(8), default="pending", server_default="open", index=True
    )
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)
    # The approvers' reminders while it is pending (services/ra/approvals.py).
    approval_reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    approval_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    approval_escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    closing_note: Mapped[str | None] = mapped_column(Text)
    declared_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # Soft delete (a disaster declared by mistake): kept, but hidden everywhere.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    deleted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # The BMKG earthquake it was declared from, if any (services/ra/bmkg.py).
    earthquake_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_earthquakes.id", ondelete="SET NULL"), index=True
    )

    location: Mapped[RaLocation | None] = relationship()
    earthquake: Mapped[RaEarthquake | None] = relationship(back_populates="incidents")
    declared_by = relationship("User", foreign_keys=[declared_by_id])
    deleted_by = relationship("User", foreign_keys=[deleted_by_id])
    closed_by = relationship("User", foreign_keys=[closed_by_id])
    decided_by = relationship("User", foreign_keys=[decided_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    updates: Mapped[list[RaCrisisUpdate]] = relationship(
        order_by="RaCrisisUpdate.id", cascade="all, delete-orphan"
    )


class RaCrisisUpdate(db.Model):
    """The crisis history: declared, approved or rejected, updated (what changed), notes, closed,
    reopened."""

    __tablename__ = "ra_crisis_updates"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("ra_crisis_events.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user = relationship("User", foreign_keys=[user_id])


class RaEarthquake(db.Model):
    """An earthquake from BMKG's open data (data.bmkg.go.id/gempabumi), kept when it is relevant:
    magnitude 5.0 or more (RaSettings.bmkg_min_magnitude), or felt by people. One row per
    earthquake (its UTC time and epicentre), merged from the feeds that list it."""

    __tablename__ = "ra_earthquakes"

    id: Mapped[int] = mapped_column(primary_key=True)
    # BMKG's DateTime (UTC, ISO 8601) and Coordinates: the same earthquake in every feed.
    source_key: Mapped[str] = mapped_column(String(64), unique=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    magnitude: Mapped[Decimal] = mapped_column(Numeric(3, 1))
    depth_km: Mapped[int | None] = mapped_column(Integer)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    # Wilayah: where the epicentre is, in BMKG's words.
    region: Mapped[str | None] = mapped_column(String(500))
    # Potensi: the tsunami potential, in BMKG's words.
    tsunami: Mapped[str | None] = mapped_column(String(255))
    # Dirasakan: where it was felt, with the MMI intensity ("III Sigi, II Palu").
    felt: Mapped[str | None] = mapped_column(Text)
    is_felt: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The shakemap image's file name at static.bmkg.go.id.
    shakemap: Mapped[str | None] = mapped_column(String(64))
    # The feeds that listed it (autogempa, gempaterkini, gempadirasakan) and BMKG's records.
    feeds: Mapped[list] = mapped_column(JSON, default=list)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    # BCM was emailed once about it (only when a building or branch is within the alert radius).
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime)
    alert_sent: Mapped[bool | None] = mapped_column(Boolean)
    alerted_location_ids: Mapped[list | None] = mapped_column(JSON)

    incidents: Mapped[list[RaCrisisEvent]] = relationship(back_populates="earthquake")
