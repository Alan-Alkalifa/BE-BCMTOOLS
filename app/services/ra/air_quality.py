"""PM2.5 near each building from OpenAQ (api.openaq.org, v3), to suggest the air quality
hazard's Historical of occurrence rating (H10 by default, RaSettings.openaq_hazard).

OpenAQ needs a free API key (OPENAQ_API_KEY, sent as X-API-Key) and allows 60 requests a
minute. For a building with coordinates this
- finds the nearest station within 25 km with a PM2.5 sensor that reported in the past year
  (GET /v3/locations?coordinates=...&radius=25000&parameters_id=2),
- reads that sensor's daily averages over the window, the last RaSettings.dibi_years years
  (GET /v3/sensors/{id}/days), leaving out days with less than MIN_COVERAGE % of their hours,
- counts the days above RaSettings.openaq_threshold (55.4 µg/m³, where Indonesia's ISPU turns
  "Tidak sehat") and keeps the count, the worst and the latest day (ra_air_quality).
Each unhealthy day counts as one occurrence on the workbook's Historical of occurrence scale.

`flask ra run-reminders` (every 30 minutes) reads up to PER_RUN buildings whose read is older
than RaSettings.openaq_every_days days (`sync_if_due`). `flask ra sync-air-quality` reads now.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAirDaily, RaAirQuality, RaLocation, User
from ..admin import audit
from . import admin_config
from .dibi import historical_rating, year_range

DEFAULT_BASE_URL = "https://api.openaq.org"
PM25 = 2  # OpenAQ's parameter id for PM2.5
RADIUS_M = 25000  # the most OpenAQ allows
RECENT = timedelta(days=365)
MIN_COVERAGE = 75
PAGE = 1000
PER_RUN = 10
PAUSE_SECONDS = 1.0  # 60 requests a minute
RETRY_AFTER = timedelta(hours=1)
TIMEOUT = 60
USER_AGENT = "BCM Tools (RA air quality)"
SOURCE = "OpenAQ"
SOURCE_URL = "https://explore.openaq.org"
# Indonesia's ISPU bands for a day's PM2.5 average in µg/m³ (PermenLHK 14/2020), up to and
# including the bound.
ISPU = (
    (15.5, "baik"),
    (55.4, "sedang"),
    (150.4, "tidak_sehat"),
    (250.4, "sangat_tidak_sehat"),
)

# GET path with query params -> OpenAQ's JSON answer.
Client = Callable[[str, dict], dict]


class StopReading(RuntimeError):
    """OpenAQ refuses (no or wrong key, too many requests): stop this run."""


@dataclass
class SyncResult:
    read: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def configured() -> bool:
    return bool(current_app.config.get("OPENAQ_API_KEY"))


# --- reading OpenAQ ----------------------------------------------------------------------------


def http_client(api_key: str | None = None, base_url: str | None = None) -> Client:
    key = api_key or current_app.config.get("OPENAQ_API_KEY") or ""
    base = (base_url or current_app.config.get("OPENAQ_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if not key:
        raise StopReading("No OpenAQ API key. Set OPENAQ_API_KEY in the backend's .env.")
    if not base.startswith("https://"):
        raise ValueError("OPENAQ_BASE_URL must be an https:// address.")
    state = {"last": 0.0}

    def get(path: str, params: dict) -> dict:
        wait = PAUSE_SECONDS - (time.monotonic() - state["last"])
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            f"{base}{path}?{urllib.parse.urlencode(params)}",
            headers={"X-API-Key": key, "User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:200]
            if error.code in (401, 403):
                raise StopReading(f"OpenAQ refused the API key (HTTP {error.code}).") from None
            if error.code == 429:
                raise StopReading(
                    "OpenAQ's rate limit was reached. The next run goes on."
                ) from None
            raise RuntimeError(f"HTTP {error.code} from OpenAQ on {path}. {detail}") from None
        finally:
            state["last"] = time.monotonic()

    return get


def _moment(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    rad = math.radians
    a = (
        math.sin(rad(lat2 - lat1) / 2) ** 2
        + math.cos(rad(lat1)) * math.cos(rad(lat2)) * math.sin(rad(lon2 - lon1) / 2) ** 2
    )
    return 6371000 * 2 * math.asin(math.sqrt(a))


def nearest_station(client: Client, lat: float, lon: float, at: datetime) -> dict | None:
    """The nearest station with a PM2.5 sensor that reported in the past year, as
    {station_id, station_name, sensor_id, distance_m}, or None."""
    answer = client(
        "/v3/locations",
        {
            "coordinates": f"{lat:.4f},{lon:.4f}",
            "radius": RADIUS_M,
            "parameters_id": PM25,
            "limit": 100,
        },
    )
    found = []
    for station in answer.get("results") or []:
        sensor = next(
            (
                item
                for item in station.get("sensors") or []
                if (item.get("parameter") or {}).get("id") == PM25
                or (item.get("parameter") or {}).get("name") == "pm25"
            ),
            None,
        )
        last = _moment((station.get("datetimeLast") or {}).get("utc"))
        if sensor is None or last is None or at - last > RECENT:
            continue
        distance = station.get("distance")
        if distance is None:
            point = station.get("coordinates") or {}
            if point.get("latitude") is None or point.get("longitude") is None:
                continue
            distance = _distance_m(lat, lon, point["latitude"], point["longitude"])
        found.append(
            {
                "station_id": station["id"],
                "station_name": (station.get("name") or station.get("locality") or "")[:255]
                or None,
                "sensor_id": sensor["id"],
                "distance_m": round(distance),
            }
        )
    return min(found, key=lambda item: item["distance_m"]) if found else None


def daily_values(
    client: Client, sensor_id: int, start: date, end: date
) -> list[tuple[date, float]]:
    """The sensor's daily PM2.5 averages (local days), leaving out thinly covered days."""
    days: dict[date, float] = {}
    for page in range(1, 12):
        answer = client(
            f"/v3/sensors/{sensor_id}/days",
            {
                "date_from": start.isoformat(),
                "date_to": end.isoformat(),
                "limit": PAGE,
                "page": page,
            },
        )
        results = answer.get("results") or []
        for item in results:
            value = item.get("value")
            coverage = (item.get("coverage") or {}).get("percentCoverage")
            if value is None or (coverage is not None and coverage < MIN_COVERAGE):
                continue
            moment = (item.get("period") or {}).get("datetimeFrom") or {}
            text = str(moment.get("local") or moment.get("utc") or "")[:10]
            try:
                day = date.fromisoformat(text)
            except ValueError:
                continue
            days[day] = float(value)
        if len(results) < PAGE:
            break
    return sorted(days.items())


def keep_days(sensor_id: int, values: list[tuple[date, float]], start: date, end: date) -> None:
    """The sensor's days read replace those kept between `start` and `end`."""
    db.session.execute(
        db.delete(RaAirDaily).where(
            RaAirDaily.sensor_id == sensor_id, RaAirDaily.day >= start, RaAirDaily.day <= end
        )
    )
    db.session.add_all(
        RaAirDaily(sensor_id=sensor_id, day=day, value=round(Decimal(str(value)), 1))
        for day, value in values
    )


def read_location(
    client: Client, location: RaLocation, at: datetime, read: dict | None = None
) -> RaAirQuality:
    """Read one building and keep the result (its row is replaced) and its station's days
    (ra_air_daily). `read`: the sensors' days read in this run, so a station near several
    buildings is read once."""
    settings = admin_config.settings()
    threshold = Decimal(settings.openaq_threshold)
    row = db.session.get(RaAirQuality, location.id) or RaAirQuality(location_id=location.id)
    db.session.add(row)
    for name in (
        "station_id",
        "station_name",
        "sensor_id",
        "distance_m",
        "first_on",
        "last_on",
        "worst_value",
        "worst_on",
        "latest_value",
        "error",
    ):
        setattr(row, name, None)
    row.days = row.unhealthy_days = 0
    row.threshold = threshold
    row.read_at = at
    station = nearest_station(client, float(location.latitude), float(location.longitude), at)
    if station is None:
        row.error = "No PM2.5 station that reported in the past year within 25 km."
        return row
    for name, value in station.items():
        setattr(row, name, value)
    start = (at - timedelta(days=round(365.25 * settings.dibi_years))).date()
    sensor = station["sensor_id"]
    if read is not None and sensor in read:
        values = read[sensor]
    else:
        values = daily_values(client, sensor, start, at.date())
        keep_days(sensor, values, start, at.date())
        if read is not None:
            read[sensor] = values
    if not values:
        row.error = "The station has no daily PM2.5 average in the window."
        return row
    worst_day, worst = max(values, key=lambda item: item[1])
    row.days = len(values)
    row.unhealthy_days = sum(1 for _day, value in values if value > float(threshold))
    row.first_on, row.last_on = values[0][0], values[-1][0]
    row.worst_value, row.worst_on = round(Decimal(str(worst)), 1), worst_day
    row.latest_value = round(Decimal(str(values[-1][1])), 1)
    return row


# --- sync ------------------------------------------------------------------------------------


def _with_coordinates():
    return (
        db.select(RaLocation)
        .where(
            RaLocation.deleted_at.is_(None),
            RaLocation.is_active.is_(True),
            RaLocation.latitude.is_not(None),
            RaLocation.longitude.is_not(None),
        )
        .order_by(RaLocation.id)
    )


def due_locations(at: datetime, limit: int) -> list[RaLocation]:
    """Buildings with coordinates never read, read more than openaq_every_days days ago or
    with another threshold, the oldest first."""
    settings = admin_config.settings()
    every = timedelta(days=settings.openaq_every_days)
    statement = (
        _with_coordinates()
        .outerjoin(RaAirQuality, RaAirQuality.location_id == RaLocation.id)
        .where(
            db.or_(
                RaAirQuality.read_at.is_(None),
                RaAirQuality.read_at <= at - every,
                RaAirQuality.threshold != settings.openaq_threshold,
            )
        )
        .order_by(None)
        .order_by(RaAirQuality.read_at.is_not(None), RaAirQuality.read_at, RaLocation.id)
        .limit(limit)
    )
    return list(db.session.scalars(statement))


def sync(
    client: Client | None = None,
    at: datetime | None = None,
    limit: int = PER_RUN,
    locations: list[RaLocation] | None = None,
) -> SyncResult:
    """Read the buildings due (or `locations`). A refusal from OpenAQ stops the run."""
    at = at or now()
    result = SyncResult()
    error = None
    read: dict[int, list] = {}
    try:
        client = client or http_client()
        for location in locations if locations is not None else due_locations(at, limit):
            try:
                read_location(client, location, at, read)
                db.session.commit()
                result.read += 1
            except StopReading:
                db.session.rollback()
                raise
            except Exception as failure:  # noqa: BLE001 (one building's failure, the others go on)
                db.session.rollback()
                result.errors.append(f"{location.name}: {str(failure)[:200]}")
    except StopReading as stop:
        error = str(stop)
    settings = admin_config.settings()
    settings.openaq_tried_at = at
    settings.openaq_error = error or ("\n".join(result.errors[:5]) or None)
    db.session.commit()
    return result


def is_due(settings, at: datetime) -> bool:
    if not settings.openaq_enabled or not configured():
        return False
    tried = settings.openaq_tried_at
    return not (settings.openaq_error and tried and at - tried < RETRY_AFTER)


def sync_if_due(client: Client | None = None, at: datetime | None = None) -> SyncResult | None:
    """The scheduled read (OPENAQ_SCHEDULED, off in tests): up to PER_RUN buildings due."""
    at = at or now()
    if client is None and not current_app.config.get("OPENAQ_SCHEDULED", True):
        return None
    if not is_due(admin_config.settings(), at):
        return None
    if not due_locations(at, 1):
        return None
    return sync(client, at)


# --- the hazard page's suggestion --------------------------------------------------------------


def view(location: RaLocation, from_year: int | None = None, to_year: int | None = None) -> dict:
    """The building's station and its days above the threshold over the review years (the last
    dibi_years years without them), counted from the days kept."""
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year)
    row = db.session.get(RaAirQuality, location.id)
    has_point = location.latitude is not None and location.longitude is not None
    base = {
        "hazard_code": settings.openaq_hazard,
        "enabled": bool(settings.openaq_enabled),
        "configured": configured(),
        "has_coordinates": has_point,
        "read_at": None,
        "station": None,
        "distance_km": None,
        "threshold": float(settings.openaq_threshold),
        "from_year": from_year,
        "to_year": to_year,
        "days": 0,
        "unhealthy_days": 0,
        "rating": None,
        "from": None,
        "to": None,
        "held_from": None,
        "worst": None,
        "latest": None,
        "error": None,
    }
    if row is None or row.threshold is None:
        return base
    threshold = float(row.threshold)
    view = {
        **base,
        "read_at": _iso(row.read_at),
        "station": row.station_name,
        "distance_km": round(row.distance_m / 1000, 1) if row.distance_m is not None else None,
        "threshold": threshold,
        "latest": {"value": float(row.latest_value), "on": _iso(row.last_on)}
        if row.latest_value is not None
        else None,
        "error": row.error,
    }
    if row.sensor_id is None:
        return view
    days = db.session.execute(
        db.select(RaAirDaily.day, RaAirDaily.value)
        .where(
            RaAirDaily.sensor_id == row.sensor_id,
            RaAirDaily.day >= start.date(),
            RaAirDaily.day <= end.date(),
        )
        .order_by(RaAirDaily.day)
    ).all()
    held = db.session.scalar(
        db.select(db.func.min(RaAirDaily.day)).where(RaAirDaily.sensor_id == row.sensor_id)
    )
    unhealthy = sum(1 for _day, value in days if float(value) > threshold)
    worst = max(days, key=lambda item: item[1]) if days else None
    return {
        **view,
        "days": len(days),
        "unhealthy_days": unhealthy,
        "rating": historical_rating(unhealthy),
        "from": _iso(days[0][0]) if days else None,
        "to": _iso(days[-1][0]) if days else None,
        "held_from": _iso(held),
        "worst": {"value": float(worst[1]), "on": _iso(worst[0])} if worst else None,
    }


def trend(location: RaLocation, from_year: int | None = None, to_year: int | None = None) -> dict:
    """The daily PM2.5 averages at the building's station over the years asked for (the last
    dibi_years years without them), for the building map's chart."""
    from_year, to_year, start, end = year_range(from_year, to_year)
    row = db.session.get(RaAirQuality, location.id)
    settings = admin_config.settings()
    days = []
    if row is not None and row.sensor_id is not None:
        days = db.session.execute(
            db.select(RaAirDaily.day, RaAirDaily.value)
            .where(
                RaAirDaily.sensor_id == row.sensor_id,
                RaAirDaily.day >= start.date(),
                RaAirDaily.day <= end.date(),
            )
            .order_by(RaAirDaily.day)
        ).all()
    return {
        "location_id": location.id,
        "station": row.station_name if row else None,
        "distance_km": round(row.distance_m / 1000, 1) if row and row.distance_m else None,
        "threshold": float(row.threshold if row and row.threshold else settings.openaq_threshold),
        "from_year": from_year,
        "to_year": to_year,
        "items": [{"day": _iso(day), "value": float(value)} for day, value in days],
    }


# --- the building map's report ------------------------------------------------------------------


def ispu(value: float | None) -> str | None:
    """The ISPU band of a day's PM2.5 average: baik, sedang, tidak_sehat, sangat_tidak_sehat or
    berbahaya."""
    if value is None:
        return None
    return next((band for bound, band in ISPU if value <= bound), "berbahaya")


def report(places: list[RaLocation]) -> dict:
    """Each place's latest PM2.5 at its nearest station, the worst first, for the building
    map's OpenAQ tab. Places not read yet are counted, not listed."""
    settings = admin_config.settings()
    by_id = {place.id: place for place in places}
    rows = (
        db.session.scalars(
            db.select(RaAirQuality).where(
                RaAirQuality.location_id.in_(by_id), RaAirQuality.threshold.is_not(None)
            )
        ).all()
        if by_id
        else []
    )
    items = []
    for row in rows:
        latest = float(row.latest_value) if row.latest_value is not None else None
        items.append(
            {
                "location_id": row.location_id,
                "station": row.station_name,
                "distance_km": round(row.distance_m / 1000, 1)
                if row.distance_m is not None
                else None,
                "latest": {"value": latest, "on": _iso(row.last_on), "band": ispu(latest)}
                if latest is not None
                else None,
                "worst": {"value": float(row.worst_value), "on": _iso(row.worst_on)}
                if row.worst_value is not None
                else None,
                "threshold": float(row.threshold),
                "days": row.days,
                "unhealthy_days": row.unhealthy_days,
                "rating": historical_rating(row.unhealthy_days),
                "from": _iso(row.first_on),
                "read_at": _iso(row.read_at),
                "error": row.error,
            }
        )
    items.sort(
        key=lambda item: (
            item["latest"] is None,
            -(item["latest"]["value"] if item["latest"] else 0),
            by_id[item["location_id"]].name,
        )
    )
    return {
        "enabled": bool(settings.openaq_enabled),
        "configured": configured(),
        "threshold": float(settings.openaq_threshold),
        "hazard_code": settings.openaq_hazard,
        "places": len(places),
        "tried_at": _iso(settings.openaq_tried_at),
        "error": settings.openaq_error,
        "items": items,
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


# --- RA configuration > API settings --------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    every = timedelta(days=settings.openaq_every_days)
    places = _with_coordinates().subquery()
    total = db.session.scalar(db.select(db.func.count()).select_from(places))
    read, stations, last = db.session.execute(
        db.select(
            db.func.count(RaAirQuality.location_id),
            db.func.count(RaAirQuality.station_id),
            db.func.max(RaAirQuality.read_at),
        )
        .join(places, places.c.id == RaAirQuality.location_id)
        .where(
            RaAirQuality.read_at > at - every,
            RaAirQuality.threshold == settings.openaq_threshold,
        )
    ).one()
    return {
        "enabled": bool(settings.openaq_enabled),
        "configured": configured(),
        "hazard_code": settings.openaq_hazard,
        "threshold": float(settings.openaq_threshold),
        "every_days": settings.openaq_every_days,
        "tried_at": _iso(settings.openaq_tried_at),
        "error": settings.openaq_error,
        "locations": total,
        "read": read,
        "with_station": stations,
        "last_read_at": _iso(last),
        "per_run": PER_RUN,
        "source": current_app.config.get("OPENAQ_BASE_URL") or DEFAULT_BASE_URL,
    }


def read_again() -> dict:
    """Every building is read again over the next runs."""
    db.session.execute(db.update(RaAirQuality).values(read_at=None))
    settings = admin_config.settings()
    settings.openaq_tried_at = settings.openaq_error = None
    db.session.commit()
    return status_view(settings)


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """On or off, the hazard, the threshold and how often a building is read again. With a new
    threshold every building is read again (due_locations)."""
    errors = {}
    if "hazard_code" in data.model_fields_set and data.hazard_code not in known_codes:
        errors["hazard_code"] = f"{data.hazard_code} is not an RA hazard."
    if not 1 <= data.threshold <= 500:
        errors["threshold"] = "Use 1 to 500 µg/m³."
    if not 1 <= data.every_days <= 90:
        errors["every_days"] = "Use 1 to 90 days."
    if errors:
        raise ValidationFailed(errors)
    row = admin_config.settings()
    before = status_view(row)
    row.openaq_enabled = data.enabled
    # Master hazard keeps the link now: a client that sends none leaves it as it is.
    if "hazard_code" in data.model_fields_set:
        row.openaq_hazard = data.hazard_code
    row.openaq_threshold = Decimal(str(round(data.threshold, 1)))
    row.openaq_every_days = data.every_days
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "hazard_code", "threshold", "every_days")
        if before[key] != after[key]
    }
    if changed:
        audit.record(
            "ra.air_quality_settings_updated", actor, target=row, detail={"changed": changed}
        )
    db.session.commit()
    return after
