"""The hospitals, police stations and fire stations of Indonesia's cities, kept in one table
(services/ra/emergency_places.py): Geoapify's columns (`src_*`, the position, the times it was
seen) are written only by BCM Tools' fetch, the admin's columns by a BCM Administrator here or
by the Sites admin, and the newer `admin_updated_at` wins in both apps."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db


class RaEmergencyPlaceArea(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One regency or city the places are read for: one row for each of the 514 in
    regencies.csv (its code is the key), and one for a building's city that matches none (its
    key starts with "city:"). Geoapify's boundary (`geoapify_place_id`, `bbox`) is asked once and
    kept."""

    __tablename__ = "ra_emergency_place_areas"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    province: Mapped[str] = mapped_column(String(255))
    city: Mapped[str] = mapped_column(String(255))
    geoapify_place_id: Mapped[str | None] = mapped_column(String(255))
    # {"lon1", "lat1", "lon2", "lat2"} as Geoapify gives it.
    bbox: Mapped[dict | None] = mapped_column(JSON)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    places: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # What the last read cost (geocoding and places).
    credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # "Read now" marks every area due, whatever its age.
    due: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class RaEmergencyPlace(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One hospital, police station or fire station. `osm_ref` is what a contact keeps
    ("osm:node/123", else "geoapify:<place_id>"). The shown value of a field is the admin's if
    it is set, else Geoapify's."""

    __tablename__ = "ra_emergency_places"

    id: Mapped[int] = mapped_column(primary_key=True)
    osm_ref: Mapped[str] = mapped_column(String(255), unique=True)
    geoapify_place_id: Mapped[str | None] = mapped_column(String(255))
    # hospital, police or fire_brigade (the contact kinds).
    category: Mapped[str] = mapped_column(String(16), index=True)
    area_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_emergency_place_areas.id", ondelete="SET NULL"), index=True
    )
    # Geoapify's columns: only BCM Tools' fetch writes them.
    src_name: Mapped[str | None] = mapped_column(String(255))
    src_address: Mapped[str | None] = mapped_column(Text)
    src_phone: Mapped[str | None] = mapped_column(String(255))
    src_website: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6, asdecimal=False), index=True)
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6, asdecimal=False))
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime)
    # The admin's columns: a BCM Administrator in BCM Tools, or the Sites admin.
    name: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    # null, "hidden" or "closed".
    status: Mapped[str | None] = mapped_column(String(8))
    verified_by_name: Mapped[str | None] = mapped_column(String(255))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    admin_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # "bcmtools" or "sites": the app the last admin edit was made in.
    admin_source: Mapped[str | None] = mapped_column(String(16))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)

    area = relationship("RaEmergencyPlaceArea")


class RaGeoapifyUsage(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """The Geoapify credits spent on a day (WIB), whoever spent them: `credits` is all of them
    (live lookups, the night read and the urgent reads), `night` and `urgent` the part each of
    those two background reads may spend at most."""

    __tablename__ = "ra_geoapify_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    night: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    urgent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
