"""NASA FIRMS fire hotspots: points on the building map, and each building's history for the
hazard page.

NASA's Fire Information for Resource Management System (firms.modaps.eosdis.nasa.gov) publishes
the active fires (thermal anomalies) the VIIRS and MODIS satellites detect, within about three
hours. Its area API needs a free MAP_KEY (FIRMS_MAP_KEY); without one FIRMS stays off.

- **The building map** (live, the last 7 days): `flask ra poll-bmkg` calls `poll_if_due`, which
  reads Indonesia every POLL_EVERY (1 hour) from each configured near-real-time source (VIIRS on
  S-NPP, NOAA-20 and NOAA-21 by default) and keeps the hotspots of RaSettings.firms_confidence
  or more (ra_firms_hotspots) for KEEP (7 days). A building within firms_radius_km is listed.
- **The hazard page** (history, firms_hazard, H09 by default): `flask ra run-reminders` calls
  `sync_if_due`, which reads the small area around each pinned building, the past year the first
  time and from where it stopped afterwards (every firms_every_days days), and keeps the
  hotspots within the radius per day (ra_firms_daily). One satellite counts (VIIRS on S-NPP: the
  standard archive while it covers the day, near real time after), so a fire seen by several
  satellites counts once a pass. The area API reads 5 days per request, HISTORY_BATCH requests
  per run.
"""

from __future__ import annotations

import csv
import io
import math
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaFirmsDaily, RaFirmsHotspot, RaFirmsRead, RaLocation, User
from ..admin import audit
from . import admin_config
from .crisis import distance_m, pin, pinned_locations
from .dibi import year_range

SOURCE = "NASA FIRMS (Fire Information for Resource Management System)"
SOURCE_URL = "https://firms.modaps.eosdis.nasa.gov/"
KEY_URL = "https://firms.modaps.eosdis.nasa.gov/api/map_key/"
API_URL = "https://firms.modaps.eosdis.nasa.gov/api"
USER_AGENT = "BCM-Tools/1.0 (business continuity; fire hotspots)"
TIMEOUT = 60
# The near-real-time sources the map may read; the default reads the three VIIRS satellites.
SOURCES = ("VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT", "MODIS_NRT")
DEFAULT_SOURCES = ["VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT"]
# The history: the standard archive while it covers the day, then near real time.
HISTORY_ARCHIVE, HISTORY_RECENT = "VIIRS_SNPP_SP", "VIIRS_SNPP_NRT"
CONFIDENCES = ("low", "nominal", "high")
POLL_EVERY = timedelta(hours=1)
KEEP = timedelta(days=7)
MAX_DAYS = 5  # the area API's longest day range
HISTORY_DAYS = 365
HISTORY_BATCH = 150
RETRY_AFTER = timedelta(hours=6)
MAP_LIMIT = 3000
LATEST = 5
# Indonesia, with a margin: south, west, north, east.
BOUNDS = (-11.2, 94.7, 6.3, 141.1)
GRID = 0.1  # degrees: the buckets hotspots are matched to buildings with

# URL -> the answer's bytes.
Feeder = Callable[[str], bytes]


@dataclass
class PollResult:
    sources: int = 0
    read: int = 0
    kept: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class SyncResult:
    buildings: int = 0
    requests: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def map_key() -> str:
    return (current_app.config.get("FIRMS_MAP_KEY") or "").strip()


def configured() -> bool:
    return bool(map_key())


def sources_of(settings=None) -> list[str]:
    settings = settings or admin_config.settings()
    return list(settings.firms_sources) if settings.firms_sources else list(DEFAULT_SOURCES)


def _rank(confidence: str) -> int:
    return CONFIDENCES.index(confidence) if confidence in CONFIDENCES else 1


# --- reading FIRMS -----------------------------------------------------------------------------


def http_feeder(timeout: int | None = None) -> Feeder:
    seconds = timeout or current_app.config.get("FIRMS_TIMEOUT_SECONDS", TIMEOUT)

    def read(url: str) -> bytes:
        if not url.startswith("https://"):
            raise ValueError("FIRMS is read over https only.")
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            url, headers={"User-Agent": USER_AGENT, "Accept": "text/csv"}
        )
        try:
            with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            # The URL carries the MAP_KEY: never repeat it.
            raise RuntimeError(f"HTTP {error.code} from FIRMS.") from None
        except urllib.error.URLError as error:
            raise RuntimeError(f"FIRMS could not be reached ({error.reason}).") from None

    return read


def base_url() -> str:
    return (current_app.config.get("FIRMS_API_URL") or API_URL).rstrip("/")


def area_url(source: str, area: tuple[float, float, float, float], start: date, days: int) -> str:
    """`area` is south, west, north, east; FIRMS wants west,south,east,north."""
    south, west, north, east = area
    box = ",".join(f"{value:.4f}".rstrip("0").rstrip(".") for value in (west, south, east, north))
    days = max(1, min(MAX_DAYS, days))
    return f"{base_url()}/area/csv/{map_key()}/{source}/{box}/{days}/{start.isoformat()}"


def availability_url() -> str:
    return f"{base_url()}/data_availability/csv/{map_key()}/ALL"


def _text(raw: bytes) -> str:
    return raw.decode("utf-8-sig", "replace").strip()


def _confidence(value: str) -> str:
    """VIIRS writes l, n or h; MODIS a percentage."""
    value = (value or "").strip().lower()
    if value in ("l", "low"):
        return "low"
    if value in ("h", "high"):
        return "high"
    if value in ("n", "nominal"):
        return "nominal"
    try:
        number = float(value)
    except ValueError:
        return "nominal"
    return "low" if number < 30 else "high" if number >= 80 else "nominal"


def _decimal(value, places: int) -> Decimal | None:
    try:
        return round(Decimal(str(value)), places) if value not in (None, "") else None
    except ArithmeticError:
        return None


def parse_csv(raw: bytes) -> list[dict]:
    """The hotspots of a FIRMS CSV answer. A line of text instead (a wrong key, too many
    requests) is raised as the error."""
    text = _text(raw)
    if not text:
        return []
    if not text.lower().startswith("latitude"):
        raise RuntimeError(f"FIRMS: {' '.join(text.split())[:200]}")
    found = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            lat, lon = round(float(row["latitude"]), 5), round(float(row["longitude"]), 5)
            day = datetime.strptime(row["acq_date"].strip(), "%Y-%m-%d")
            clock = str(row.get("acq_time") or "0").strip().zfill(4)
            acquired = day.replace(hour=int(clock[:2]) % 24, minute=int(clock[2:4]) % 60)
        except (KeyError, TypeError, ValueError):
            continue
        found.append(
            {
                "lat": lat,
                "lon": lon,
                "acquired_at": acquired,
                "confidence": _confidence(row.get("confidence", "")),
                "frp": _decimal(row.get("frp"), 2),
                "brightness": _decimal(row.get("bright_ti4") or row.get("brightness"), 2),
                "satellite": (row.get("satellite") or "").strip()[:16] or None,
                "daynight": (row.get("daynight") or "").strip()[:1] or None,
            }
        )
    return found


def parse_availability(raw: bytes) -> dict[str, tuple[date, date]]:
    """Each source's first and last day."""
    found = {}
    for row in csv.DictReader(io.StringIO(_text(raw))):
        try:
            found[row["data_id"].strip()] = (
                date.fromisoformat(row["min_date"].strip()),
                date.fromisoformat(row["max_date"].strip()),
            )
        except (KeyError, AttributeError, ValueError):
            continue
    return found


def chunks(start: date, end: date) -> list[tuple[date, int]]:
    """Requests of up to MAX_DAYS days covering start to end, both included."""
    found = []
    day = start
    while day <= end:
        days = min(MAX_DAYS, (end - day).days + 1)
        found.append((day, days))
        day += timedelta(days=days)
    return found


# --- the building map: Indonesia, every hour ---------------------------------------------------


def poll(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult:
    """Read each source over the days since the last read (the last 7 the first time) and keep
    the new hotspots. One source's failure is reported, the others go on."""
    at = at or now()
    feeder = feeder or http_feeder()
    settings = admin_config.settings()
    settings.firms_tried_at = at
    db.session.commit()
    last = settings.firms_polled_at
    first = (at - KEEP).date() + timedelta(days=1)
    start = (
        first if last is None or last < at - KEEP else max(first, (last - timedelta(days=1)).date())
    )
    floor = _rank(settings.firms_confidence)
    result = PollResult()
    for source in sources_of(settings):
        result.sources += 1
        try:
            for day, days in chunks(start, at.date()):
                rows = parse_csv(feeder(area_url(source, BOUNDS, day, days)))
                rows = [row for row in rows if _rank(row["confidence"]) >= floor]
                result.read += len(rows)
                result.kept += _keep(source, rows, at)
        except Exception as error:  # noqa: BLE001 (reported, the other sources go on)
            db.session.rollback()
            result.errors.append(f"{source}: {str(error)[:200]}")
    db.session.execute(db.delete(RaFirmsHotspot).where(RaFirmsHotspot.acquired_at < at - KEEP))
    settings = admin_config.settings()
    settings.firms_tried_at = at
    if len(result.errors) < result.sources or not result.sources:
        settings.firms_polled_at = at
    settings.firms_poll_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def _keep(source: str, rows: list[dict], at: datetime) -> int:
    if not rows:
        return 0
    earliest = min(row["acquired_at"] for row in rows)
    known = {
        (float(lat), float(lon), acquired)
        for lat, lon, acquired in db.session.execute(
            db.select(
                RaFirmsHotspot.latitude, RaFirmsHotspot.longitude, RaFirmsHotspot.acquired_at
            ).where(RaFirmsHotspot.source == source, RaFirmsHotspot.acquired_at >= earliest)
        )
    }
    new = []
    for row in rows:
        key = (row["lat"], row["lon"], row["acquired_at"])
        if key in known or row["acquired_at"] < at - KEEP:
            continue
        known.add(key)
        new.append(
            {
                "source": source,
                "latitude": Decimal(str(row["lat"])),
                "longitude": Decimal(str(row["lon"])),
                "acquired_at": row["acquired_at"],
                "confidence": row["confidence"],
                "frp": row["frp"],
                "brightness": row["brightness"],
                "satellite": row["satellite"],
                "daynight": row["daynight"],
                "first_seen_at": at,
            }
        )
    if new:
        db.session.execute(db.insert(RaFirmsHotspot), new)
    db.session.commit()
    return len(new)


def poll_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult | None:
    """The scheduled read (FIRMS_SCHEDULED, off in tests): every POLL_EVERY while on and a
    MAP_KEY is set."""
    at = at or now()
    if feeder is None and not current_app.config.get("FIRMS_SCHEDULED", True):
        return None
    settings = admin_config.settings()
    if not settings.firms_enabled or not configured():
        return None
    tried = settings.firms_tried_at or settings.firms_polled_at
    if tried is not None and at - tried < POLL_EVERY:
        return None
    return poll(feeder, at)


def _cell(lat: float, lon: float) -> tuple[int, int]:
    return math.floor(lat / GRID), math.floor(lon / GRID)


def _near(places: list[RaLocation], points: list[tuple], radius_m: float) -> dict[int, list]:
    """For each place, the points within the radius as (distance, point), bucketed by grid cell
    so each place only looks at the cells around it. A point is (lat, lon, ...)."""
    grid: dict[tuple[int, int], list] = {}
    for point in points:
        grid.setdefault(_cell(point[0], point[1]), []).append(point)
    found: dict[int, list] = {}
    reach = radius_m / 111_320
    for place in places:
        where = pin(place)
        if where is None:
            continue
        lat, lon = where
        spread = reach / max(0.2, math.cos(math.radians(lat)))
        (south, west), (north, east) = (
            _cell(lat - reach, lon - spread),
            _cell(lat + reach, lon + spread),
        )
        for row in range(south, north + 1):
            for column in range(west, east + 1):
                for point in grid.get((row, column), ()):
                    distance = distance_m(lat, lon, point[0], point[1])
                    if distance <= radius_m:
                        found.setdefault(place.id, []).append((distance, point))
    return found


def report(days: int = 7, at: datetime | None = None) -> dict:
    """The hotspots of the last `days` days (7 at most): those near a building first, then the
    newest, MAP_LIMIT at most, and the buildings with a hotspot within the radius (the most
    first)."""
    at = at or now()
    days = max(1, min(int(days or 7), KEEP.days))
    settings = admin_config.settings()
    radius_m = float(settings.firms_radius_km) * 1000
    rows = db.session.scalars(
        db.select(RaFirmsHotspot)
        .where(RaFirmsHotspot.acquired_at >= at - timedelta(days=days))
        .order_by(RaFirmsHotspot.acquired_at.desc(), RaFirmsHotspot.id.desc())
    ).all()
    points = [(float(row.latitude), float(row.longitude), row) for row in rows]
    places = pinned_locations(include_inactive=True)
    near = _near(places, points, radius_m)
    close_ids = {point[2].id for found in near.values() for _distance, point in found}
    by_id = {place.id: place for place in places}
    buildings = []
    for place_id, found in near.items():
        place = by_id[place_id]
        hotspots = [point[2] for _distance, point in found]
        frps = [row.frp for row in hotspots if row.frp is not None]
        buildings.append(
            {
                "id": place.id,
                "code": place.code,
                "kind": place.kind,
                "name": place.name,
                "count": len(hotspots),
                "nearest_km": round(min(distance for distance, _point in found) / 1000, 1),
                "last": _iso(max(row.acquired_at for row in hotspots)),
                "max_frp": float(max(frps)) if frps else None,
            }
        )
    buildings.sort(key=lambda item: (-item["count"], item["nearest_km"], item["name"]))
    ordered = sorted(rows, key=lambda row: row.id not in close_ids)  # stable: newest first
    return {
        "items": [
            {
                "id": row.id,
                "lat": float(row.latitude),
                "lon": float(row.longitude),
                "acquired_at": _iso(row.acquired_at),
                "confidence": row.confidence,
                "frp": float(row.frp) if row.frp is not None else None,
                "source": row.source,
                "satellite": row.satellite,
                "daynight": row.daynight,
                "near": row.id in close_ids,
            }
            for row in ordered[:MAP_LIMIT]
        ],
        "matching": len(rows),
        "affected": len(buildings),
        "buildings": buildings,
        "days": days,
        "radius_km": float(settings.firms_radius_km),
        **map_status(settings, at),
    }


def map_status(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    polled = settings.firms_polled_at
    on = bool(settings.firms_enabled) and configured()
    return {
        "enabled": on,
        "configured": configured(),
        "polled_at": _iso(polled),
        "poll_error": settings.firms_poll_error,
        "stale": on and (polled is None or at - polled > POLL_EVERY * 3),
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


# --- the hazard page: each building's history --------------------------------------------------


def _places() -> list[RaLocation]:
    return pinned_locations(include_inactive=True)


def due_places(at: datetime, settings=None) -> list[tuple[RaLocation, RaFirmsRead | None]]:
    """The pinned buildings to read: never read first, then those read least far."""
    settings = settings or admin_config.settings()
    reads = {row.location_id: row for row in db.session.scalars(db.select(RaFirmsRead))}
    yesterday = at.date() - timedelta(days=1)
    due = []
    for place in _places():
        row = reads.get(place.id)
        if row is not None and row.error and row.tried_at and at - row.tried_at < RETRY_AFTER:
            continue
        if row is None or row.read_until is None:
            due.append((date.min, place, row))
        elif (yesterday - row.read_until).days >= settings.firms_every_days:
            due.append((row.read_until, place, row))
    due.sort(key=lambda item: (item[0], item[1].id))
    return [(place, row) for _until, place, row in due]


def _area(place: RaLocation, radius_m: float) -> tuple[float, float, float, float]:
    lat, lon = pin(place)  # type: ignore[misc]
    reach = radius_m / 111_320 * 1.05
    spread = reach / max(0.2, math.cos(math.radians(lat)))
    return lat - reach, lon - spread, lat + reach, lon + spread


def _history_source(day: date, archive_until: date | None) -> str:
    return HISTORY_ARCHIVE if archive_until is not None and day <= archive_until else HISTORY_RECENT


def _history_requests(start: date, end: date, archive_until: date | None) -> list[tuple]:
    """(source, first day, days): the archive up to its last day, near real time after."""
    if archive_until is not None and start <= archive_until < end:
        parts = [(start, archive_until), (archive_until + timedelta(days=1), end)]
    else:
        parts = [(start, end)]
    requests = []
    for first, last in parts:
        for day, days in chunks(first, last):
            requests.append((_history_source(day, archive_until), day, days))
    return requests


def read_place(
    place: RaLocation,
    row: RaFirmsRead | None,
    feeder: Feeder,
    at: datetime,
    budget: int,
    archive_until: date | None,
) -> int:
    """Read one building from where it stopped (the past year the first time) up to
    yesterday, `budget` requests at most; each request's days are kept as it goes. Returns the
    requests made."""
    settings = admin_config.settings()
    radius_m = float(settings.firms_radius_km) * 1000
    floor = _rank(settings.firms_confidence)
    if row is None:
        row = RaFirmsRead(location_id=place.id)
        db.session.add(row)
    row.tried_at = at
    yesterday = at.date() - timedelta(days=1)
    # The last day read is read once more: near-real-time passes come in late.
    start = (
        row.read_until
        if row.read_until is not None
        else yesterday - timedelta(days=HISTORY_DAYS - 1)
    )
    area = _area(place, radius_m)
    lat, lon = pin(place)  # type: ignore[misc]
    made = 0
    for source, day, days in _history_requests(start, yesterday, archive_until):
        if made >= budget:
            break
        try:
            hotspots = parse_csv(feeder(area_url(source, area, day, days)))
        except Exception as error:
            row.error = str(error)[:500]
            db.session.commit()
            raise
        made += 1
        last = day + timedelta(days=days - 1)
        counts: dict[date, list] = {}
        for hotspot in hotspots:
            if _rank(hotspot["confidence"]) < floor:
                continue
            if distance_m(lat, lon, hotspot["lat"], hotspot["lon"]) > radius_m:
                continue
            counts.setdefault(hotspot["acquired_at"].date(), []).append(hotspot["frp"])
        db.session.execute(
            db.delete(RaFirmsDaily).where(
                RaFirmsDaily.location_id == place.id,
                RaFirmsDaily.day >= day,
                RaFirmsDaily.day <= last,
            )
        )
        for when, frps in counts.items():
            if day <= when <= last:
                known = [value for value in frps if value is not None]
                db.session.add(
                    RaFirmsDaily(
                        location_id=place.id,
                        day=when,
                        count=len(frps),
                        max_frp=max(known) if known else None,
                    )
                )
        row.held_from = min(row.held_from or day, day)
        row.read_until = max(row.read_until or last, last)
        row.read_at, row.error = at, None
        db.session.commit()
    return made


def sync(
    feeder: Feeder | None = None, at: datetime | None = None, limit: int | None = None
) -> SyncResult:
    """Read the buildings due, `limit` (FIRMS_HISTORY_BATCH) requests at most in all. The
    archive's last day comes from FIRMS's data availability (near real time only without
    it)."""
    at = at or now()
    feeder = feeder or http_feeder()
    budget = limit or current_app.config.get("FIRMS_HISTORY_BATCH", HISTORY_BATCH)
    result = SyncResult()
    archive_until = None
    try:
        archive_until = parse_availability(feeder(availability_url())).get(
            HISTORY_ARCHIVE, (None, None)
        )[1]
        result.requests += 1
    except Exception as error:  # noqa: BLE001 (near real time is read instead)
        result.errors.append(f"Data availability: {str(error)[:200]}")
    for place, row in due_places(at):
        if result.requests >= budget:
            break
        try:
            made = read_place(place, row, feeder, at, budget - result.requests, archive_until)
            result.requests += made
            result.buildings += 1
        except Exception as error:  # noqa: BLE001 (kept on the building, shown in configuration)
            db.session.rollback()
            result.requests += 1
            result.errors.append(f"{place.name}: {str(error)[:200]}")
    settings = admin_config.settings()
    settings.firms_history_at = at
    settings.firms_history_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def sync_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> SyncResult | None:
    """The scheduled read (FIRMS_SCHEDULED, off in tests), while FIRMS is on with a MAP_KEY and
    buildings are due."""
    at = at or now()
    if feeder is None and not current_app.config.get("FIRMS_SCHEDULED", True):
        return None
    if not admin_config.settings().firms_enabled or not configured() or not due_places(at):
        return None
    return sync(feeder, at)


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """The hotspots within the radius of the building in the review years (the last
    dibi_years years without them): how many, on how many days, the last day, the strongest
    and the latest five days with one."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    read = db.session.get(RaFirmsRead, location.id)
    base = {
        "enabled": bool(settings.firms_enabled) and configured(),
        "hazard_code": settings.firms_hazard,
        "radius_km": float(settings.firms_radius_km),
        "has_coordinates": pin(location) is not None,
        "from_year": from_year,
        "to_year": to_year,
        "read_at": _iso(read.read_at) if read else None,
        "held_from": _iso(read.held_from) if read else None,
        "read_until": _iso(read.read_until) if read else None,
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }
    window = (
        RaFirmsDaily.location_id == location.id,
        RaFirmsDaily.day >= start.date(),
        RaFirmsDaily.day <= end.date(),
    )
    hotspots, days, last, strongest = db.session.execute(
        db.select(
            db.func.sum(RaFirmsDaily.count),
            db.func.count(RaFirmsDaily.day),
            db.func.max(RaFirmsDaily.day),
            db.func.max(RaFirmsDaily.max_frp),
        ).where(*window)
    ).one()
    latest = db.session.scalars(
        db.select(RaFirmsDaily).where(*window).order_by(RaFirmsDaily.day.desc()).limit(LATEST)
    ).all()
    return {
        **base,
        "hotspots": int(hotspots or 0),
        "days": int(days or 0),
        "last": _iso(last),
        "max_frp": float(strongest) if strongest is not None else None,
        "items": [
            {
                "day": _iso(row.day),
                "count": row.count,
                "max_frp": float(row.max_frp) if row.max_frp is not None else None,
            }
            for row in latest
        ],
    }


# --- Sites configuration -----------------------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    hotspots = db.session.scalar(db.select(db.func.count(RaFirmsHotspot.id)))
    read, first = db.session.execute(
        db.select(db.func.count(RaFirmsRead.read_until), db.func.min(RaFirmsRead.held_from))
    ).one()
    failing = db.session.scalar(
        db.select(db.func.count()).select_from(RaFirmsRead).where(RaFirmsRead.error.is_not(None))
    )
    return {
        **map_status(settings, at),
        "switched_on": bool(settings.firms_enabled),
        "key_url": KEY_URL,
        "radius_km": float(settings.firms_radius_km),
        "hazard_code": settings.firms_hazard,
        "sources": sources_of(settings),
        "default_sources": DEFAULT_SOURCES,
        "all_sources": list(SOURCES),
        "confidence": settings.firms_confidence,
        "every_days": settings.firms_every_days,
        "hotspots": hotspots,
        "history": {
            "buildings": len(_places()),
            "read": read,
            "due": len(due_places(at, settings)),
            "failing": failing,
            "held_from": _iso(first),
            "ran_at": _iso(settings.firms_history_at),
            "error": settings.firms_history_error,
        },
    }


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """On or off, the radius, the hazard the history counts for, the map's sources, the lowest
    confidence kept and how often each building is read again. A new radius or confidence
    drops the history (read again); new sources or confidence drop the map's hotspots (read at
    the next run)."""
    if "hazard_code" in data.model_fields_set and data.hazard_code not in known_codes:
        raise ValidationFailed({"hazard_code": f"{data.hazard_code} is not an RA hazard."})
    unknown = [source for source in data.sources if source not in SOURCES]
    if unknown or not data.sources:
        raise ValidationFailed({"sources": f"Pick one or more of: {', '.join(SOURCES)}."})
    if data.confidence not in CONFIDENCES:
        raise ValidationFailed({"confidence": "Use low, nominal or high."})
    row = admin_config.settings()
    before = status_view(row)
    sources = [source for source in SOURCES if source in data.sources]
    radius = Decimal(str(round(data.radius_km, 1)))
    history_changed = radius != row.firms_radius_km or data.confidence != row.firms_confidence
    map_changed = sources != sources_of(row) or data.confidence != row.firms_confidence
    row.firms_enabled = data.enabled
    row.firms_radius_km = radius
    # Master hazard keeps the link now: a client that sends none leaves it as it is.
    if "hazard_code" in data.model_fields_set:
        row.firms_hazard = data.hazard_code
    row.firms_sources = None if sources == DEFAULT_SOURCES else sources
    row.firms_confidence = data.confidence
    row.firms_every_days = data.every_days
    row.updated_by = actor
    if history_changed:
        db.session.execute(db.delete(RaFirmsDaily))
        db.session.execute(db.delete(RaFirmsRead))
    if map_changed:
        db.session.execute(db.delete(RaFirmsHotspot))
        row.firms_polled_at = row.firms_tried_at = None
    db.session.flush()
    after = status_view(row)
    keys = ("switched_on", "radius_km", "hazard_code", "sources", "confidence", "every_days")
    changed = {
        key: {"from": before[key], "to": after[key]} for key in keys if before[key] != after[key]
    }
    if changed:
        audit.record("ra.firms_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after


def read_now() -> dict:
    """Read the map at the next earthquake poll (within 2 minutes), and try the buildings that
    failed again at the next history run."""
    settings = admin_config.settings()
    settings.firms_tried_at = settings.firms_polled_at = None
    db.session.execute(db.update(RaFirmsRead).values(tried_at=None, error=None))
    db.session.commit()
    return status_view(settings)
