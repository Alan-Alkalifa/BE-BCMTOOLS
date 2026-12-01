"""Answers of outside lookups kept in the database, so they survive a restart and the public
services they come from are asked as little as possible: emsifa's administrative regions
(services/ra/wilayah.py) and OpenStreetMap's nearby emergency places (services/ra/nearby.py)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class RaWilayahCache(db.Model):
    """One answer of the region list (provinces, a province's regencies, a boundary, ...), by
    its path at the source, e.g. "regencies/31". The data hardly changes: kept 30 days."""

    __tablename__ = "ra_wilayah_cache"

    path: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict | list] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime)


class RaNearbyCache(db.Model):
    """The hospitals, police and fire stations OpenStreetMap had around one position: the
    coordinates rounded to 4 decimals (about 11 m) and the radius asked for. Kept 7 days."""

    __tablename__ = "ra_nearby_cache"

    position: Mapped[str] = mapped_column(String(48), primary_key=True)
    places: Mapped[list] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime)


class RaNearbyUsage(db.Model):
    """How many times Overpass was asked on a day (WIB), for the daily cap."""

    __tablename__ = "ra_nearby_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
