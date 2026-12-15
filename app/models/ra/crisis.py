"""Events declared on the location map, their history, and the event playbook."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...extensions import db
from .location import RaLocation


class RaPlaybook(db.Model):
    """BCM's standard event steps for one hazard code. `reviewed` is false for the starter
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
    A live setting (Administration > Sites configuration > Disaster or incident), audited. A hazard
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
    """An event happening now (open) or in the past (closed): a hazard at a point, usually a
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
    """The event history: declared, approved or rejected, updated (what changed), notes, closed,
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


class RaPastDisaster(db.Model):
    """A disaster BNPB recorded in DIBI (Data Informasi Bencana Indonesia, dibi.bnpb.go.id), read
    by `flask ra sync-dibi` (services/ra/dibi.py). One row per DIBI record, by its id. The RA's
    hazard page counts them per regency to suggest the Historical of occurrence rating."""

    __tablename__ = "ra_past_disasters"
    # The table of RA configuration > Past disasters in its default order, newest first.
    __table_args__ = (Index("ix_ra_past_disasters_newest", "year", "occurred_at", "id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    year: Mapped[int] = mapped_column(Integer, index=True)
    province: Mapped[str | None] = mapped_column(String(255))
    # DIBI's kabupaten (a regency or city, "Cianjur", "Kota Adm. Jakarta Selatan"), its BPS code,
    # and the name as buildings are matched to it (scope.regency_key).
    regency: Mapped[str | None] = mapped_column(String(255))
    regency_code: Mapped[str | None] = mapped_column(String(16))
    regency_key: Mapped[str | None] = mapped_column(String(255), index=True)
    # DIBI's jenis_bencana and kategori_bencana ("Banjir", "Kebakaran hutan dan lahan").
    kind: Mapped[str | None] = mapped_column(String(255))
    category: Mapped[str | None] = mapped_column(String(255), index=True)
    is_disaster: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    events: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    deaths: Mapped[int | None] = mapped_column(Integer)
    missing: Mapped[int | None] = mapped_column(Integer)
    injured: Mapped[int | None] = mapped_column(Integer)
    displaced: Mapped[int | None] = mapped_column(Integer)
    # The total of the three house damage counts below (heavy, moderate, light): the Historical
    # card and the hazard page read it.
    houses_damaged: Mapped[int | None] = mapped_column(Integer)
    synced_at: Mapped[datetime] = mapped_column(DateTime)
    # Every other column of DIBI's table (Master data > Historical data shows them all), as BNPB
    # gives them (dibi.FIELDS). Empty until the year is read again (flask ra sync-dibi
    # --all-years) for rows read before 2026-12-15.
    week: Mapped[int | None] = mapped_column(Integer)  # "Minggu", the week of the year
    month: Mapped[int | None] = mapped_column(Integer)  # "Bulan"
    province_code: Mapped[str | None] = mapped_column(String(16))  # "Kode Provinsi"
    kind_code: Mapped[str | None] = mapped_column(String(16))  # "Kode Jenis Kejadian"
    # "Jumlah Kejadian" as BNPB gives it: a disaster over several regencies is split (0.5).
    event_share: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    houses_heavy: Mapped[int | None] = mapped_column(Integer)  # "Rumah Rusak Berat"
    houses_moderate: Mapped[int | None] = mapped_column(Integer)  # "Rumah Rusak Sedang"
    houses_light: Mapped[int | None] = mapped_column(Integer)  # "Rumah Rusak Ringan"
    houses_flooded: Mapped[int | None] = mapped_column(Integer)  # "Rumah Terendam"
    schools_damaged: Mapped[int | None] = mapped_column(Integer)  # "Satuan Pendidikan Rusak"
    worship_damaged: Mapped[int | None] = mapped_column(Integer)  # "Rumah Ibadat Rusak"
    # "Fasilitas Pelayanan Kesehatan Rusak"
    health_damaged: Mapped[int | None] = mapped_column(Integer)
    offices_damaged: Mapped[int | None] = mapped_column(Integer)  # "Kantor Rusak"
    bridges_damaged: Mapped[int | None] = mapped_column(Integer)  # "Jembatan Rusak"
    # The record as BNPB sent it, every column, so a column BNPB adds later isn't lost.
    source_row: Mapped[dict | None] = mapped_column(JSON)


class RaOutbreakNews(db.Model):
    """A WHO Disease Outbreak News item about the country (who.int, services/ra/outbreaks.py), one
    row per item by its UrlName. Counted to suggest the epidemic hazard's Historical of occurrence
    rating. `occurred_on` is the date the item is about: WHO republished its older items in 2024,
    so their publication date is not when they happened."""

    __tablename__ = "ra_outbreak_news"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    don_id: Mapped[str | None] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(500))
    occurred_on: Mapped[date] = mapped_column(Date, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    synced_at: Mapped[datetime] = mapped_column(DateTime)


class RaAirQuality(db.Model):
    """PM2.5 at the OpenAQ station nearest to a building (services/ra/air_quality.py): over the
    window, the days with a daily average, those above the threshold, the worst and the latest
    day. Re-read every RaSettings.openaq_every_days days. Without a station within 25 km,
    `station_id` is empty and `error` says so."""

    __tablename__ = "ra_air_quality"

    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), primary_key=True
    )
    station_id: Mapped[int | None] = mapped_column(Integer)
    station_name: Mapped[str | None] = mapped_column(String(255))
    sensor_id: Mapped[int | None] = mapped_column(Integer)
    distance_m: Mapped[int | None] = mapped_column(Integer)
    threshold: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unhealthy_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    first_on: Mapped[date | None] = mapped_column(Date)
    last_on: Mapped[date | None] = mapped_column(Date)
    worst_value: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    worst_on: Mapped[date | None] = mapped_column(Date)
    latest_value: Mapped[Decimal | None] = mapped_column(Numeric(7, 1))
    read_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    error: Mapped[str | None] = mapped_column(Text)


class RaAirDaily(db.Model):
    """One OpenAQ sensor's PM2.5 daily average (local day), kept so that a hazard's review years
    and the building map's trend can be counted and drawn for any years read
    (services/ra/air_quality.py). Shared by every building whose nearest station it is."""

    __tablename__ = "ra_air_daily"

    sensor_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[Decimal] = mapped_column(Numeric(7, 1))


class RaWeatherWarning(db.Model):
    """A BMKG weather early warning (peringatan dini cuaca, the nowcast's CAP alert), read by
    `flask ra poll-bmkg` (services/ra/weather.py), by its CAP identifier. Times are UTC. The
    polygons ([[lat, lon], ...] each) are where it applies, and their bounding box finds the
    warnings over a building quickly. `location_ids` are the pinned places inside when it was
    read; a warning over no place is dropped after two years."""

    __tablename__ = "ra_weather_warnings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    code: Mapped[str | None] = mapped_column(String(32), index=True)
    event: Mapped[str | None] = mapped_column(String(255))
    headline: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    province: Mapped[str | None] = mapped_column(String(255))
    severity: Mapped[str | None] = mapped_column(String(16))
    urgency: Mapped[str | None] = mapped_column(String(16))
    certainty: Mapped[str | None] = mapped_column(String(16))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    effective_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    polygons: Mapped[list] = mapped_column(JSON)
    min_lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    max_lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    min_lon: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    max_lon: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    location_ids: Mapped[list | None] = mapped_column(JSON)
    # Other CAP identifiers BMKG published the same warning under (same event, headline, start
    # and end), merged into this row so it shows once (services/ra/weather.py).
    aliases: Mapped[list | None] = mapped_column(JSON)
    affects_places: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", index=True
    )
    infographic_url: Mapped[str | None] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)


class RaGdeltPoint(db.Model):
    """A place a news article put on GDELT's map for a disaster theme: read from GDELT's GKG
    GeoJSON (v1) by `flask ra poll-bmkg` every hour (services/ra/gdelt.py) and kept for the
    building map's last 7 days. One row per article, hazard and place. Times are UTC."""

    __tablename__ = "ra_gdelt_points"
    __table_args__ = (
        UniqueConstraint(
            "url_hash", "hazard_code", "latitude", "longitude", name="uq_ra_gdelt_points_article"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(String(1000))
    url_hash: Mapped[str] = mapped_column(String(40))
    hazard_code: Mapped[str] = mapped_column(String(8), index=True)
    theme: Mapped[str] = mapped_column(String(120))
    name: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    domain: Mapped[str | None] = mapped_column(String(255))
    language: Mapped[str | None] = mapped_column(String(16))
    tone: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    # The article's title (og:title or <title>, read from the page when its address doesn't
    # carry the hazard and the place) and whether its headline names both: None until checked,
    # then True (shown on the map) or False (left out, the hazard or the place was only in the
    # article's body).
    title: Mapped[str | None] = mapped_column(String(500))
    title_ok: Mapped[bool | None] = mapped_column(Boolean, index=True)


class RaFirmsHotspot(db.Model):
    """A fire hotspot NASA FIRMS detected over Indonesia (a satellite pixel), read every hour by
    `flask ra poll-bmkg` (services/ra/firms.py) and kept for the building map's last 7 days.
    Times are UTC."""

    __tablename__ = "ra_firms_hotspots"
    __table_args__ = (
        UniqueConstraint(
            "source", "latitude", "longitude", "acquired_at", name="uq_ra_firms_hotspots_pixel"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    latitude: Mapped[Decimal] = mapped_column(Numeric(8, 5))
    longitude: Mapped[Decimal] = mapped_column(Numeric(8, 5))
    acquired_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # low, nominal or high (VIIRS's l/n/h; MODIS's 0-100 as below 30, 30-79, 80 and up).
    confidence: Mapped[str] = mapped_column(String(8))
    frp: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    brightness: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    satellite: Mapped[str | None] = mapped_column(String(16))
    daynight: Mapped[str | None] = mapped_column(String(1))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)


class RaFirmsRead(db.Model):
    """How far NASA FIRMS has been read around one building for the hazard page's history:
    `held_from` is the first day covered, `read_until` the last (services/ra/firms.py)."""

    __tablename__ = "ra_firms_reads"

    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), primary_key=True
    )
    held_from: Mapped[date | None] = mapped_column(Date)
    read_until: Mapped[date | None] = mapped_column(Date)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)


class RaFirmsDaily(db.Model):
    """Fire hotspots within the radius of one building on one day (UTC), with the strongest
    one's fire radiative power (MW). Days without any are not stored."""

    __tablename__ = "ra_firms_daily"

    location_id: Mapped[int] = mapped_column(
        ForeignKey("ra_locations.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    max_frp: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))


class RaGdacsEvent(db.Model):
    """A disaster alert GDACS (Global Disaster Alert and Coordination System) published over
    Indonesia: earthquake, tropical cyclone, flood, volcano, drought or forest fire, with its
    latest episode. Read every hour by `flask ra poll-bmkg` and kept for good, the past year
    read once (services/ra/gdacs.py). Times are UTC."""

    __tablename__ = "ra_gdacs_events"
    __table_args__ = (UniqueConstraint("event_type", "event_id", name="uq_ra_gdacs_events_event"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(4))
    event_id: Mapped[int] = mapped_column(Integer)
    episode_id: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(String(500))
    alert_level: Mapped[str] = mapped_column(String(8))
    alert_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    severity: Mapped[str | None] = mapped_column(String(255))
    country: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    from_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    to_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    report_url: Mapped[str | None] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class RaMediacloudHazardRead(db.Model):
    """How far Media Cloud's news archive has been read for one incident hazard across Indonesia
    (its keywords in the headline, Indonesian news), for the hazard page's history
    (services/ra/mediacloud.py). `held_from` is the first day covered, `read_until` the last;
    `stories` were read, `tagged` of them named a city of Indonesia in the headline."""

    __tablename__ = "ra_mediacloud_hazard_reads"

    hazard_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    held_from: Mapped[date | None] = mapped_column(Date)
    read_until: Mapped[date | None] = mapped_column(Date)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    stories: Mapped[int] = mapped_column(Integer, default=0)
    tagged: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class RaMediacloudDaily(db.Model):
    """How many news stories about one incident hazard named one city of Indonesia in the
    headline on one day (Media Cloud). Days without any are not stored."""

    __tablename__ = "ra_mediacloud_daily"

    city_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    hazard_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class RaMediacloudStory(db.Model):
    """One of the latest stories Media Cloud found for one city and one incident hazard (the
    hazard page lists the latest five in the review years). The latest 20 are kept."""

    __tablename__ = "ra_mediacloud_stories"
    __table_args__ = (
        UniqueConstraint(
            "city_key", "hazard_code", "url_hash", name="uq_ra_mediacloud_stories_url"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    city_key: Mapped[str] = mapped_column(String(120))
    hazard_code: Mapped[str] = mapped_column(String(8))
    url: Mapped[str] = mapped_column(String(1000))
    url_hash: Mapped[str] = mapped_column(String(40))
    title: Mapped[str | None] = mapped_column(String(500))
    media_name: Mapped[str | None] = mapped_column(String(255))
    published_on: Mapped[date] = mapped_column(Date, index=True)


class RaGdeltRead(db.Model):
    """When GDELT's DOC 2.0 API was last searched for one city and one hazard (its keywords in
    Indonesian news), for the hazard page's history (services/ra/gdelt.py). `held_from` is the
    first day the kept counts cover."""

    __tablename__ = "ra_gdelt_reads"

    city_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    hazard_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    city: Mapped[str] = mapped_column(String(120))
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    held_from: Mapped[date | None] = mapped_column(Date)


class RaGdeltDaily(db.Model):
    """How many Indonesian news articles GDELT found for one city and one hazard on one day
    (UTC), from the DOC 2.0 API's daily article counts. Days without any are not stored."""

    __tablename__ = "ra_gdelt_daily"

    city_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    hazard_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class RaGdeltArticle(db.Model):
    """One of the latest Indonesian news articles GDELT found for one city and one hazard (the
    hazard page lists the latest five in the review years). The latest 20 per city and hazard
    are kept."""

    __tablename__ = "ra_gdelt_articles"
    __table_args__ = (
        UniqueConstraint("city_key", "hazard_code", "url_hash", name="uq_ra_gdelt_articles_url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    city_key: Mapped[str] = mapped_column(String(120))
    hazard_code: Mapped[str] = mapped_column(String(8))
    url: Mapped[str] = mapped_column(String(1000))
    url_hash: Mapped[str] = mapped_column(String(40))
    title: Mapped[str | None] = mapped_column(String(500))
    domain: Mapped[str | None] = mapped_column(String(255))
    language: Mapped[str | None] = mapped_column(String(64))
    seen_at: Mapped[datetime] = mapped_column(DateTime, index=True)
