"""GDACS disaster alerts: points on the building map, and history for the hazard page.

The Global Disaster Alert and Coordination System (gdacs.org, the UN and the European
Commission) publishes alerts for earthquakes, tropical cyclones, floods, volcanoes, droughts and
forest fires, each rated Green, Orange or Red by its expected humanitarian impact. Its event API
needs no key and answers GeoJSON, 100 events a page.

- **The building map** (live, the last 7 days): `flask ra poll-bmkg` calls `poll_if_due`, which
  reads the alerts of the last week every POLL_EVERY (1 hour) and keeps those over Indonesia
  (ra_gdacs_events, with their latest episode). A building within RaSettings.gdacs_radius_km of
  an alert is listed with it.
- **The hazard page** (history): every alert is kept for good. `flask ra run-reminders` calls
  `backfill_if_due`, which reads the past year once, a month at a time going back
  (HISTORY_BATCH requests per run), down to gdacs_held_from. Each event type counts for one RA
  hazard (gdacs_hazards; earthquake H03, cyclone H05, flood H01, volcano H08, forest fire H09 by
  default; drought none).

Which event types show (gdacs_types, null for all) is set in Sites configuration: every type is
still read and kept, and only the types picked show on the map and the hazard page.
"""

from __future__ import annotations

import json
import re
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
from ...models import RaGdacsEvent, RaLocation, User
from ..admin import audit
from . import admin_config
from .crisis import distance_m, pin, pinned_locations
from .dibi import year_range

SOURCE = "GDACS (Global Disaster Alert and Coordination System)"
SOURCE_URL = "https://www.gdacs.org/"
API_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
USER_AGENT = "BCM-Tools/1.0 (business continuity; disaster alerts)"
TIMEOUT = 60
EVENT_TYPES = {
    "EQ": "Earthquake",
    "TC": "Tropical cyclone",
    "FL": "Flood",
    "VO": "Volcano",
    "DR": "Drought",
    "WF": "Forest fire",
}
DEFAULT_HAZARDS = {"EQ": "H03", "TC": "H05", "FL": "H01", "VO": "H08", "WF": "H09"}
LEVELS = ("Green", "Orange", "Red")
POLL_EVERY = timedelta(hours=1)
LIVE = timedelta(days=7)
HISTORY_DAYS = 365
WINDOW_DAYS = 30
HISTORY_BATCH = 40
PAGE_SIZE = 100
MAX_PAGES = 30
LATEST = 5
MAP_LIMIT = 500
# Indonesia, with a margin: south, west, north, east.
BOUNDS = (-11.2, 94.7, 6.3, 141.1)
TAG = re.compile(r"<[^>]+>")

# URL -> the answer's bytes.
Feeder = Callable[[str], bytes]


@dataclass
class PollResult:
    pages: int = 0
    read: int = 0
    kept: int = 0
    new: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def types_of(settings=None) -> list[str]:
    """The event types shown on the map and the hazard page, in GDACS's order."""
    settings = settings or admin_config.settings()
    picked = settings.gdacs_types
    return [kind for kind in EVENT_TYPES if picked is None or kind in picked]


def hazards_of(settings=None) -> dict[str, str]:
    settings = settings or admin_config.settings()
    return (
        dict(settings.gdacs_hazards)
        if settings.gdacs_hazards is not None
        else dict(DEFAULT_HAZARDS)
    )


# --- reading GDACS -----------------------------------------------------------------------------


def http_feeder(timeout: int | None = None) -> Feeder:
    seconds = timeout or current_app.config.get("GDACS_TIMEOUT_SECONDS", TIMEOUT)

    def read(url: str) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"Not an https:// address: {url}")
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code in (204, 404):
                return b""  # no event in the window
            raise RuntimeError(f"HTTP {error.code} from GDACS.") from None
        except urllib.error.URLError as error:
            raise RuntimeError(f"GDACS could not be reached ({error.reason}).") from None

    return read


def search_url(start: date, end: date, page: int = 1) -> str:
    params = {
        "eventlist": ";".join(EVENT_TYPES),
        "fromdate": start.isoformat(),
        "todate": end.isoformat(),
        # Without it GDACS leaves the Green alerts out.
        "alertlevel": "green;orange;red",
        "pagenumber": str(page),
    }
    base = current_app.config.get("GDACS_API_URL") or API_URL
    return f"{base}?{urllib.parse.urlencode(params, safe=';')}"


def _time(value) -> datetime | None:
    text = str(value or "").strip().rstrip("Z")
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (
        moment.replace(tzinfo=None)
        if moment.tzinfo is None
        else moment.astimezone(UTC).replace(tzinfo=None)
    )


def _number(value) -> Decimal | None:
    try:
        return round(Decimal(str(value)), 2) if value not in (None, "") else None
    except ArithmeticError:
        return None


def _flag(value) -> bool:
    return value is True or str(value).strip().lower() == "true"


def parse_events(raw: bytes) -> tuple[list[dict], int]:
    """The alerts over Indonesia in one page, and how many the page had in all."""
    text = raw.decode("utf-8-sig", "replace").strip()
    if not text:
        return [], 0
    try:
        data = json.loads(text)
    except ValueError:
        raise RuntimeError(f"GDACS: {' '.join(text.split())[:200]}") from None
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        return [], 0
    south, west, north, east = BOUNDS
    found = []
    for feature in features:
        properties = (feature or {}).get("properties") or {}
        coordinates = ((feature or {}).get("geometry") or {}).get("coordinates") or []
        kind = str(properties.get("eventtype") or "").upper()
        try:
            lon, lat = float(coordinates[0]), float(coordinates[1])
            event_id = int(properties.get("eventid"))
        except (IndexError, TypeError, ValueError):
            continue
        start, end = _time(properties.get("fromdate")), _time(properties.get("todate"))
        if (
            kind not in EVENT_TYPES
            or start is None
            or not (south <= lat <= north and west <= lon <= east)
        ):
            continue
        level = str(properties.get("alertlevel") or "Green").capitalize()
        severity = (properties.get("severitydata") or {}).get("severitytext")
        description = properties.get("description") or TAG.sub(
            "", properties.get("htmldescription") or ""
        )
        try:
            episode = int(properties.get("episodeid"))
        except (TypeError, ValueError):
            episode = None
        found.append(
            {
                "event_type": kind,
                "event_id": event_id,
                "episode_id": episode,
                "name": " ".join(
                    str(properties.get("name") or properties.get("eventname") or "").split()
                )[:255]
                or None,
                "description": " ".join(str(description).split())[:500] or None,
                "alert_level": level if level in LEVELS else "Green",
                "alert_score": _number(properties.get("alertscore")),
                "severity": " ".join(str(severity or "").split())[:255] or None,
                "country": " ".join(str(properties.get("country") or "").split())[:255] or None,
                "latitude": round(lat, 6),
                "longitude": round(lon, 6),
                "from_at": start,
                "to_at": end or start,
                "is_current": _flag(properties.get("iscurrent")),
                "report_url": str((properties.get("url") or {}).get("report") or "")[:500] or None,
            }
        )
    return found, len(features)


def read_window(
    feeder: Feeder, start: date, end: date, budget: int = MAX_PAGES
) -> tuple[list[dict], int, bool]:
    """The pages of a window, `budget` (MAX_PAGES) at most: the alerts over Indonesia, the
    requests made and whether the last page was reached."""
    events: list[dict] = []
    pages = 0
    for page in range(1, min(budget, MAX_PAGES) + 1):
        found, listed = parse_events(feeder(search_url(start, end, page)))
        pages += 1
        events.extend(found)
        if listed < PAGE_SIZE:
            return events, pages, True
    return events, pages, False


def keep(events: list[dict], at: datetime) -> tuple[int, int]:
    """Insert new alerts and bring known ones to their latest episode: (kept, new)."""
    new = 0
    kept = 0
    seen: dict[tuple[str, int], dict] = {}
    for event in events:
        key = (event["event_type"], event["event_id"])
        if key not in seen or (event["episode_id"] or 0) >= (seen[key]["episode_id"] or 0):
            seen[key] = event
    for (kind, event_id), event in seen.items():
        row = db.session.scalar(
            db.select(RaGdacsEvent).filter_by(event_type=kind, event_id=event_id)
        )
        if row is None:
            row = RaGdacsEvent(event_type=kind, event_id=event_id, first_seen_at=at)
            db.session.add(row)
            new += 1
        elif (row.episode_id or 0) > (event["episode_id"] or 0):
            continue
        for name, value in event.items():
            if name in ("latitude", "longitude"):
                value = Decimal(str(value))
            setattr(row, name, value)
        row.updated_at = at
        kept += 1
    db.session.commit()
    return kept, new


# --- the building map: the last week, every hour ------------------------------------------------


def poll(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult:
    """Read the alerts of the last week and keep those over Indonesia."""
    at = at or now()
    feeder = feeder or http_feeder()
    settings = admin_config.settings()
    settings.gdacs_tried_at = at
    db.session.commit()
    result = PollResult()
    start = (at - LIVE).date()
    try:
        events, result.pages, _complete = read_window(feeder, start, at.date() + timedelta(days=1))
        result.read = len(events)
        result.kept, result.new = keep(events, at)
    except Exception as error:  # noqa: BLE001 (kept on the settings, shown in configuration)
        db.session.rollback()
        result.errors.append(str(error)[:300])
    settings = admin_config.settings()
    settings.gdacs_tried_at = at
    if not result.errors:
        settings.gdacs_polled_at = at
        if settings.gdacs_held_from is None or settings.gdacs_held_from > start:
            settings.gdacs_held_from = start
    settings.gdacs_poll_error = "\n".join(result.errors) or None
    db.session.commit()
    return result


def poll_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult | None:
    """The scheduled read (GDACS_SCHEDULED, off in tests): every POLL_EVERY while on."""
    at = at or now()
    if feeder is None and not current_app.config.get("GDACS_SCHEDULED", True):
        return None
    settings = admin_config.settings()
    if not settings.gdacs_enabled:
        return None
    tried = settings.gdacs_tried_at or settings.gdacs_polled_at
    if tried is not None and at - tried < POLL_EVERY:
        return None
    return poll(feeder, at)


def _event(row: RaGdacsEvent, hazards: dict[str, str]) -> dict:
    return {
        "id": row.id,
        "event_type": row.event_type,
        "type_label": EVENT_TYPES.get(row.event_type, row.event_type),
        "hazard_code": hazards.get(row.event_type),
        "event_id": row.event_id,
        "name": row.name,
        "description": row.description,
        "alert_level": row.alert_level,
        "severity": row.severity,
        "country": row.country,
        "lat": float(row.latitude),
        "lon": float(row.longitude),
        "from_at": _iso(row.from_at),
        "to_at": _iso(row.to_at),
        "is_current": bool(row.is_current),
        "report_url": row.report_url,
    }


def report(days: int = 7, at: datetime | None = None) -> dict:
    """The alerts of the last `days` days (7 at most), Red first, each with the buildings within
    the radius."""
    at = at or now()
    days = max(1, min(int(days or 7), LIVE.days))
    settings = admin_config.settings()
    radius_m = float(settings.gdacs_radius_km) * 1000
    hazards = hazards_of(settings)
    rows = db.session.scalars(
        db.select(RaGdacsEvent).where(
            RaGdacsEvent.to_at >= at - timedelta(days=days),
            RaGdacsEvent.event_type.in_(types_of(settings)),
        )
    ).all()
    places = pinned_locations(include_inactive=True)
    items = []
    affected: set[int] = set()
    for row in rows:
        near = []
        for place in places:
            where = pin(place)
            distance = (
                distance_m(float(row.latitude), float(row.longitude), *where) if where else None
            )
            if distance is not None and distance <= radius_m:
                near.append((distance, place))
        near.sort(key=lambda pair: (pair[0], pair[1].id))
        affected.update(place.id for _distance, place in near)
        items.append(
            {
                **_event(row, hazards),
                "places": [
                    {
                        "id": place.id,
                        "code": place.code,
                        "kind": place.kind,
                        "name": place.name,
                        "distance_km": round(distance / 1000, 1),
                    }
                    for distance, place in near
                ],
            }
        )
    # Red first; within a level, those near a building; then the latest.
    items.sort(key=lambda item: item["to_at"] or "", reverse=True)
    items.sort(key=lambda item: (-LEVELS.index(item["alert_level"]), not item["places"]))
    return {
        "items": items[:MAP_LIMIT],
        "matching": len(items),
        "affected": len(affected),
        "days": days,
        "radius_km": float(settings.gdacs_radius_km),
        "event_types": EVENT_TYPES,
        **map_status(settings, at),
    }


def map_status(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    polled = settings.gdacs_polled_at
    return {
        "enabled": bool(settings.gdacs_enabled),
        "polled_at": _iso(polled),
        "poll_error": settings.gdacs_poll_error,
        "stale": bool(settings.gdacs_enabled) and (polled is None or at - polled > POLL_EVERY * 3),
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


# --- the hazard page: the past year, read once, then kept --------------------------------------


def history_target(at: datetime) -> date:
    return at.date() - timedelta(days=HISTORY_DAYS)


def backfill(
    feeder: Feeder | None = None, at: datetime | None = None, limit: int | None = None
) -> PollResult:
    """Read a month at a time going back from the earliest day kept, until the past year is
    in, `limit` (GDACS_HISTORY_BATCH) requests at most."""
    at = at or now()
    feeder = feeder or http_feeder()
    budget = limit or current_app.config.get("GDACS_HISTORY_BATCH", HISTORY_BATCH)
    settings = admin_config.settings()
    target = history_target(at)
    held = settings.gdacs_held_from or (at - LIVE).date()
    result = PollResult()
    while result.pages < budget and held > target:
        start = max(target, held - timedelta(days=WINDOW_DAYS))
        try:
            events, pages, complete = read_window(
                feeder, start, held - timedelta(days=1), budget - result.pages
            )
        except Exception as error:  # noqa: BLE001 (kept on the settings, tried at the next run)
            db.session.rollback()
            result.errors.append(f"{start.isoformat()}: {str(error)[:200]}")
            break
        result.pages += pages
        result.read += len(events)
        kept, new = keep(events, at)
        result.kept += kept
        result.new += new
        if not complete and pages < MAX_PAGES:
            break  # out of requests mid-window: the window is read again next time
        held = start
        settings = admin_config.settings()
        settings.gdacs_held_from = held
        db.session.commit()
    settings = admin_config.settings()
    settings.gdacs_history_at = at
    settings.gdacs_history_error = "\n".join(result.errors) or None
    db.session.commit()
    return result


def backfill_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult | None:
    at = at or now()
    if feeder is None and not current_app.config.get("GDACS_SCHEDULED", True):
        return None
    settings = admin_config.settings()
    if not settings.gdacs_enabled:
        return None
    held = settings.gdacs_held_from
    if held is not None and held <= history_target(at):
        return None
    return backfill(feeder, at)


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """Per RA hazard an event type counts for: the alerts within the radius of the building in
    the review years (the last dibi_years years without them), the highest level, the last one
    and the latest five."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    hazards = hazards_of(settings)
    where = pin(location)
    base = {
        "enabled": bool(settings.gdacs_enabled),
        "radius_km": float(settings.gdacs_radius_km),
        "has_coordinates": where is not None,
        "from_year": from_year,
        "to_year": to_year,
        "polled_at": _iso(settings.gdacs_polled_at),
        "held_from": _iso(settings.gdacs_held_from),
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "hazards": {},
    }
    if where is None or settings.gdacs_polled_at is None:
        return base
    radius_m = float(settings.gdacs_radius_km) * 1000
    reach = radius_m / 111_320 * 1.05
    rows = db.session.scalars(
        db.select(RaGdacsEvent)
        .where(
            RaGdacsEvent.from_at <= end,
            RaGdacsEvent.to_at >= start,
            RaGdacsEvent.latitude.between(where[0] - reach, where[0] + reach),
            RaGdacsEvent.event_type.in_(types_of(settings)),
        )
        .order_by(RaGdacsEvent.from_at.desc(), RaGdacsEvent.id.desc())
    ).all()
    found: dict[str, list[RaGdacsEvent]] = {}
    for row in rows:
        code = hazards.get(row.event_type)
        if (
            code
            and distance_m(where[0], where[1], float(row.latitude), float(row.longitude))
            <= radius_m
        ):
            found.setdefault(code, []).append(row)
    result = {}
    shown = types_of(settings)
    for code in sorted({hazard for kind, hazard in hazards.items() if kind in shown}):
        events = found.get(code, [])
        result[code] = {
            "event_types": sorted(
                kind for kind, hazard in hazards.items() if hazard == code and kind in shown
            ),
            "events": len(events),
            "highest": max((row.alert_level for row in events), key=LEVELS.index, default=None),
            "last": _iso(events[0].from_at) if events else None,
            "items": [_event(row, hazards) for row in events[:LATEST]],
        }
    return {**base, "hazards": result}


# --- Sites configuration -----------------------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    events, first = db.session.execute(
        db.select(db.func.count(RaGdacsEvent.id), db.func.min(RaGdacsEvent.from_at))
    ).one()
    held = settings.gdacs_held_from
    return {
        **map_status(settings, at),
        "radius_km": float(settings.gdacs_radius_km),
        "hazards": hazards_of(settings),
        "default_hazards": DEFAULT_HAZARDS,
        "types": types_of(settings),
        "event_types": EVENT_TYPES,
        "events": events,
        "first": _iso(first),
        "history": {
            "held_from": _iso(held),
            "done": held is not None and held <= history_target(at),
            "ran_at": _iso(settings.gdacs_history_at),
            "error": settings.gdacs_history_error,
        },
    }


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """On or off, the radius around an alert, the event types shown (one at least; all of them
    stores null) and the RA hazard each event type counts for (none to leave it out of the
    hazard page)."""
    types = [kind for kind in EVENT_TYPES if kind in data.types]
    unknown = [kind for kind in data.types if kind not in EVENT_TYPES]
    if unknown or not types:
        raise ValidationFailed({"types": f"Pick one or more of: {', '.join(EVENT_TYPES)}."})
    hazards: dict[str, str] = {}
    for kind, code in data.hazards.items():
        if kind not in EVENT_TYPES:
            raise ValidationFailed({f"hazards.{kind}": f"{kind} is not a GDACS event type."})
        if code in (None, ""):
            continue
        if code not in known_codes:
            raise ValidationFailed({f"hazards.{kind}": f"{code} is not an RA hazard."})
        hazards[kind] = code
    row = admin_config.settings()
    before = status_view(row)
    row.gdacs_enabled = data.enabled
    row.gdacs_radius_km = Decimal(str(round(data.radius_km, 1)))
    # Master hazard keeps the links now: a client that sends none leaves them as they are.
    if "hazards" in data.model_fields_set:
        row.gdacs_hazards = None if hazards == DEFAULT_HAZARDS else dict(sorted(hazards.items()))
    row.gdacs_types = None if len(types) == len(EVENT_TYPES) else types
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "radius_km", "types", "hazards")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.gdacs_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after


def read_now() -> dict:
    """Read the map at the next earthquake poll (within 2 minutes)."""
    settings = admin_config.settings()
    settings.gdacs_tried_at = settings.gdacs_polled_at = None
    db.session.commit()
    return status_view(settings)
