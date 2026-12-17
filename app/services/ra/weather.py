"""BMKG's weather early warnings (peringatan dini cuaca, the nowcast) on the building map, and kept
as history for the weather hazard (H06, Cuaca ekstrem, by default: RaSettings.weather_hazard).

BMKG publishes the active warnings as an RSS feed, read in English (https://cuaca.bmkg.go.id/data/
public/cap/feed/en/rss.xml). Each item links to a CAP 1.2 alert (…/CJI20261123001_alert.xml) with
the event ("Thunderstorm"), its severity, urgency and certainty, when it starts and ends
(`effective`, `expires`, with their offset), the headline and description, and one or more polygons
("-7.920,110.314 -7.923,110.304 …") of the area. It is registered as BMKG's CAP feed with the
WMO's alerting authorities.

- `flask ra poll-bmkg` (every 2 minutes, with the earthquakes) calls `poll_if_due`, which reads
  the feed every POLL_EVERY (10 minutes) while it is switched on, and each alert not kept yet.
  A run that fails is retried at the next poll and the error shown in Sites configuration.
- Each alert is kept by its CAP identifier (ra_weather_warnings) with its polygons, their
  bounding box and the pinned places inside when read. BMKG sometimes publishes the same
  warning (same event, headline, start and end) under another identifier: that one is merged
  into the row already kept (its polygons added, its identifier kept in `aliases`), so the
  warning shows and counts once. A warning over no place is dropped after
  KEEP_UNMATCHED, those over a place are kept.
- The building map shows the active warnings with the places inside, and the history. The
  hazard page counts the warnings over a building, and the days with one, in its review years.
"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from flask import current_app
from lxml import etree

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation, RaWeatherWarning, User
from ..admin import audit
from ..scca.workdays import LOCAL_OFFSET
from . import admin_config
from .dibi import year_range

# BMKG's CAP feed in English (registered with the WMO). The Indonesian one is the same path with
# /id/ in place of /en/: the same alerts, with the same identifiers.
DEFAULT_FEED = "https://cuaca.bmkg.go.id/data/public/cap/feed/en/rss.xml"
SOURCE = "BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
SOURCE_URL = "https://www.bmkg.go.id/peringatan-dini"
USER_AGENT = "BCM-Tools/1.0 (business continuity; weather warnings)"
CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"
POLL_EVERY = timedelta(minutes=10)
KEEP_UNMATCHED = timedelta(days=730)
PAUSE_SECONDS = 0.2
TIMEOUT = 20
HISTORY_LIMIT = 200
LATEST = 5
# The rows carry their polygons (large JSON), so the database never sorts whole rows: MySQL ran
# out of sort memory ("Out of sort memory", 1038) with many warnings. It sorts ids and times,
# or Python sorts the rows.
CODE_PATTERN = re.compile(r"/([A-Z]{2,4}\d{8,})_alert\.xml$")

# URL -> the document's bytes.
Feeder = Callable[[str], bytes]
# Never resolve entities or fetch anything a document points to.
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


@dataclass
class PollResult:
    listed: int = 0
    new: int = 0
    # Copies of a warning already kept, under another identifier, folded into it.
    merged: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


# --- reading BMKG ------------------------------------------------------------------------------


def feed_url() -> str:
    return current_app.config.get("BMKG_NOWCAST_URL") or DEFAULT_FEED


def http_feeder(timeout: int = TIMEOUT) -> Feeder:
    state = {"last": 0.0}

    def read(url: str) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"Not an https:// address: {url}")
        wait = PAUSE_SECONDS - (time.monotonic() - state["last"])
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/xml"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"HTTP {error.code} from BMKG on {url}.") from None
        finally:
            state["last"] = time.monotonic()

    return read


def folder_feeder(folder: str | Path) -> Feeder:
    """Reads saved documents from a folder by the URL's file name (rss.xml, CYG…_alert.xml):
    for tests and offline runs."""
    root = Path(folder)
    return lambda url: (root / url.rsplit("/", 1)[-1]).read_bytes()


def _xml(content: bytes):
    return etree.fromstring(content, parser=PARSER)  # noqa: S320 (no entities, no network)


def parse_feed(content: bytes) -> list[dict]:
    """The feed's items: {guid, link}."""
    root = _xml(content)
    items = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or "").strip()
        if link:
            items.append({"guid": guid or None, "link": link})
    return items


def _moment(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment - LOCAL_OFFSET


def _polygon(text: str) -> list[list[float]]:
    points = []
    for pair in text.split():
        lat, _, lon = pair.partition(",")
        try:
            points.append([round(float(lat), 5), round(float(lon), 5)])
        except ValueError:
            continue
    return points if len(points) >= 3 else []


def parse_cap(content: bytes, link: str | None = None) -> dict:
    """A CAP 1.2 alert as the fields kept. Raises ValueError when it has no time or area."""
    root = _xml(content)

    def text(node, name):
        value = node.findtext(f"{CAP}{name}") if node is not None else None
        return value.strip() if value else None

    info = root.find(f"{CAP}info")
    if info is None:
        raise ValueError("The alert has no info.")
    polygons, provinces = [], []
    for area in info.findall(f"{CAP}area"):
        if text(area, "areaDesc"):
            provinces.append(text(area, "areaDesc"))
        for node in area.findall(f"{CAP}polygon"):
            polygon = _polygon(node.text or "")
            if polygon:
                polygons.append(polygon)
    effective = _moment(text(info, "effective")) or _moment(text(root, "sent"))
    expires = _moment(text(info, "expires"))
    identifier = text(root, "identifier")
    if not identifier or effective is None or expires is None or not polygons:
        raise ValueError("The alert has no identifier, time or polygon.")
    found = CODE_PATTERN.search(link or "")
    return {
        "id": identifier[:64],
        "code": found.group(1) if found else None,
        "event": (text(info, "event") or "")[:255] or None,
        "headline": (text(info, "headline") or "")[:500] or None,
        "description": text(info, "description"),
        "province": ", ".join(provinces)[:255] or None,
        "severity": (text(info, "severity") or "")[:16] or None,
        "urgency": (text(info, "urgency") or "")[:16] or None,
        "certainty": (text(info, "certainty") or "")[:16] or None,
        "sent_at": _moment(text(root, "sent")),
        "effective_at": effective,
        "expires_at": expires,
        "polygons": polygons,
        "infographic_url": (text(info, "web") or "")[:500] or None,
    }


# --- where it applies --------------------------------------------------------------------------


def inside(lat: float, lon: float, polygon: list[list[float]]) -> bool:
    """Ray casting: whether the point is inside the polygon ([[lat, lon], ...])."""
    hit = False
    count = len(polygon)
    for index in range(count):
        lat1, lon1 = polygon[index]
        lat2, lon2 = polygon[index - 1]
        if (lat1 > lat) != (lat2 > lat):
            cross = lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1)
            if lon < cross:
                hit = not hit
    return hit


def covers(warning: RaWeatherWarning | dict, lat: float, lon: float) -> bool:
    polygons = warning["polygons"] if isinstance(warning, dict) else warning.polygons
    return any(inside(lat, lon, polygon) for polygon in polygons or [])


def pinned() -> list[RaLocation]:
    """Every pinned place not deleted, in service or not (a place may come back in service)."""
    return list(
        db.session.scalars(
            db.select(RaLocation).where(
                RaLocation.deleted_at.is_(None),
                RaLocation.latitude.is_not(None),
                RaLocation.longitude.is_not(None),
            )
        )
    )


def places_inside(warning, places: list[RaLocation]) -> list[RaLocation]:
    return [
        place for place in places if covers(warning, float(place.latitude), float(place.longitude))
    ]


def _twin(data: dict) -> RaWeatherWarning | None:
    """The warning already kept with the same event, headline, start and end."""

    def same(column, value):
        return column.is_(None) if value is None else column == value

    first = db.session.scalars(
        db.select(RaWeatherWarning.id)
        .where(
            same(RaWeatherWarning.event, data["event"]),
            same(RaWeatherWarning.headline, data["headline"]),
            RaWeatherWarning.effective_at == data["effective_at"],
            RaWeatherWarning.expires_at == data["expires_at"],
        )
        .order_by(RaWeatherWarning.first_seen_at, RaWeatherWarning.id)
        .limit(1)
    ).first()
    return db.session.get(RaWeatherWarning, first) if first else None


def merge(row: RaWeatherWarning, data: dict, places: list[RaLocation]) -> None:
    """Fold a copy of the warning published under another identifier into the row kept: its
    polygons (those not there yet), the longer description, its identifier as an alias, and
    the places inside the whole area."""
    polygons = list(row.polygons or [])
    for polygon in data["polygons"]:
        if polygon not in polygons:
            polygons.append(polygon)
    row.polygons = polygons
    for key, value in _box(polygons).items():
        setattr(row, key, value)
    if len(data.get("description") or "") > len(row.description or ""):
        row.description = data["description"]
    row.aliases = sorted({*(row.aliases or []), data["id"]})
    hits = places_inside(row, places)
    row.location_ids = [place.id for place in hits]
    row.affects_places = bool(hits)


def _box(polygons: list[list[list[float]]]) -> dict:
    lats = [point[0] for polygon in polygons for point in polygon]
    lons = [point[1] for polygon in polygons for point in polygon]
    return {
        "min_lat": Decimal(str(min(lats))),
        "max_lat": Decimal(str(max(lats))),
        "min_lon": Decimal(str(min(lons))),
        "max_lon": Decimal(str(max(lons))),
    }


# --- polling -----------------------------------------------------------------------------------


def poll(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult:
    """Read the feed and keep each alert not kept yet. A feed that fails is reported, an alert
    that fails is skipped (and tried again at the next poll)."""
    at = at or now()
    feeder = feeder or http_feeder()
    result = PollResult()
    settings = admin_config.settings()
    settings.weather_tried_at = at
    try:
        items = parse_feed(feeder(feed_url()))
    except Exception as error:  # noqa: BLE001 (the feed's failure is reported)
        settings.weather_poll_error = f"The feed: {str(error)[:300]}"
        db.session.commit()
        result.errors.append(settings.weather_poll_error)
        return result
    result.listed = len(items)
    known = set(
        db.session.scalars(
            db.select(RaWeatherWarning.id).where(
                RaWeatherWarning.id.in_([item["guid"] for item in items if item["guid"]])
            )
        )
    )
    # Identifiers already merged into another row, among the warnings still in the feed.
    for aliases in db.session.scalars(
        db.select(RaWeatherWarning.aliases).where(
            RaWeatherWarning.aliases.is_not(None), RaWeatherWarning.expires_at >= at - POLL_EVERY
        )
    ):
        known.update(aliases or [])
    places = pinned()
    for item in items:
        if item["guid"] in known:
            continue
        try:
            data = parse_cap(feeder(item["link"]), item["link"])
            if data["id"] in known or db.session.get(RaWeatherWarning, data["id"]):
                continue
            twin = _twin(data)
            if twin is not None:
                merge(twin, data, places)
                db.session.commit()
                known.add(data["id"])
                result.merged += 1
                continue
            hits = places_inside(data, places)
            db.session.add(
                RaWeatherWarning(
                    **data,
                    **_box(data["polygons"]),
                    location_ids=[place.id for place in hits],
                    affects_places=bool(hits),
                    first_seen_at=at,
                )
            )
            db.session.commit()
            known.add(data["id"])
            result.new += 1
        except Exception as error:  # noqa: BLE001 (one alert's failure, the others go on)
            db.session.rollback()
            result.errors.append(f"{item['link'].rsplit('/', 1)[-1]}: {str(error)[:200]}")
    db.session.execute(
        db.delete(RaWeatherWarning).where(
            RaWeatherWarning.affects_places.is_(False),
            RaWeatherWarning.expires_at < at - KEEP_UNMATCHED,
        )
    )
    settings = admin_config.settings()
    settings.weather_polled_at = at
    settings.weather_tried_at = at
    settings.weather_poll_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def is_due(settings, at: datetime) -> bool:
    if not settings.weather_enabled:
        return False
    tried = settings.weather_tried_at or settings.weather_polled_at
    return tried is None or at - tried >= POLL_EVERY


def poll_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult | None:
    """The scheduled read (WEATHER_SCHEDULED, off in tests): every POLL_EVERY while on."""
    at = at or now()
    if feeder is None and not current_app.config.get("WEATHER_SCHEDULED", True):
        return None
    if not is_due(admin_config.settings(), at):
        return None
    return poll(feeder, at)


# --- the building map --------------------------------------------------------------------------


def _place(place: RaLocation) -> dict:
    return {"id": place.id, "code": place.code, "kind": place.kind, "name": place.name}


def serialize(row: RaWeatherWarning, places: list[RaLocation], at: datetime) -> dict:
    return {
        "id": row.id,
        "code": row.code,
        "event": row.event,
        "headline": row.headline,
        "description": row.description,
        "province": row.province,
        "severity": row.severity,
        "urgency": row.urgency,
        "certainty": row.certainty,
        "sent_at": _iso(row.sent_at),
        "effective_at": _iso(row.effective_at),
        "expires_at": _iso(row.expires_at),
        "active": row.expires_at >= at,
        "polygons": row.polygons,
        "infographic_url": row.infographic_url,
        "places": [_place(place) for place in places],
    }


def report(
    status: str = "active",
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """`active`: the active warnings (not expired), with the pinned places inside now.
    `history`: the warnings over a place in the years asked for (the last dibi_years years
    without them), newest first, at most HISTORY_LIMIT."""
    at = at or now()
    settings = admin_config.settings()
    places = pinned()
    by_id = {place.id: place for place in places}
    if status == "active":
        rows = db.session.scalars(
            db.select(RaWeatherWarning).where(RaWeatherWarning.expires_at >= at)
        ).all()
        items = [serialize(row, places_inside(row, places), at) for row in rows]
        items.sort(key=lambda item: (not item["places"], item["effective_at"] or "", item["id"]))
        matching = len(items)
        from_year = to_year = None
    else:
        from_year, to_year, start, end = year_range(from_year, to_year, at)
        statement = db.select(RaWeatherWarning).where(
            RaWeatherWarning.affects_places.is_(True),
            RaWeatherWarning.effective_at >= start,
            RaWeatherWarning.effective_at <= end,
        )
        matching = db.session.scalar(db.select(db.func.count()).select_from(statement.subquery()))
        # The newest ids first, then their rows.
        ids = db.session.scalars(
            statement.with_only_columns(RaWeatherWarning.id)
            .order_by(RaWeatherWarning.effective_at.desc(), RaWeatherWarning.id)
            .limit(HISTORY_LIMIT)
        ).all()
        found = {
            row.id: row
            for row in db.session.scalars(
                db.select(RaWeatherWarning).where(RaWeatherWarning.id.in_(ids))
            )
        }
        rows = [found[i] for i in ids if i in found]
        items = [
            serialize(row, [by_id[i] for i in row.location_ids or [] if i in by_id], at)
            for row in rows
        ]
    first = db.session.scalar(db.select(db.func.min(RaWeatherWarning.effective_at)))
    return {
        "status": status,
        "items": items,
        "matching": matching,
        "from_year": from_year,
        "to_year": to_year,
        "first_year": first.year if first else None,
        **status_view(settings, at),
    }


# --- the hazard page ---------------------------------------------------------------------------


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """The warnings over the building in the review years (the last dibi_years years without
    them): how many, on how many days (WIB), the latest five."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    has_point = location.latitude is not None and location.longitude is not None
    first = db.session.scalar(db.select(db.func.min(RaWeatherWarning.effective_at)))
    base = {
        "hazard_code": settings.weather_hazard,
        "enabled": bool(settings.weather_enabled),
        "polled_at": _iso(settings.weather_polled_at),
        "has_coordinates": has_point,
        "from_year": from_year,
        "to_year": to_year,
        "held_from": _iso(first),
        "events": 0,
        "days": 0,
        "last": None,
        "items": [],
    }
    if not has_point:
        return base
    lat, lon = float(location.latitude), float(location.longitude)
    point = Decimal(str(lat)), Decimal(str(lon))
    rows = db.session.scalars(
        db.select(RaWeatherWarning).where(
            RaWeatherWarning.min_lat <= point[0],
            RaWeatherWarning.max_lat >= point[0],
            RaWeatherWarning.min_lon <= point[1],
            RaWeatherWarning.max_lon >= point[1],
            RaWeatherWarning.effective_at >= start,
            RaWeatherWarning.effective_at <= end,
        )
    ).all()
    hits = sorted(
        (row for row in rows if covers(row, lat, lon)),
        key=lambda row: (row.effective_at, row.id),
        reverse=True,
    )
    days = {(row.effective_at + LOCAL_OFFSET).date() for row in hits}
    return {
        **base,
        "events": len(hits),
        "days": len(days),
        "last": _iso(hits[0].effective_at) if hits else None,
        "items": [
            {
                "event": row.event,
                "headline": row.headline,
                "effective_at": _iso(row.effective_at),
                "expires_at": _iso(row.expires_at),
            }
            for row in hits[:LATEST]
        ],
    }


# --- Sites configuration --------------------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    count = db.session.scalar(db.select(db.func.count(RaWeatherWarning.id)))
    matched = db.session.scalar(
        db.select(db.func.count(RaWeatherWarning.id)).where(
            RaWeatherWarning.affects_places.is_(True)
        )
    )
    active = db.session.scalar(
        db.select(db.func.count(RaWeatherWarning.id)).where(RaWeatherWarning.expires_at >= at)
    )
    polled = settings.weather_polled_at
    return {
        "enabled": bool(settings.weather_enabled),
        "hazard_code": settings.weather_hazard,
        "polled_at": _iso(polled),
        "poll_error": settings.weather_poll_error,
        "stale": bool(settings.weather_enabled)
        and (polled is None or at - polled > POLL_EVERY * 3),
        "rows": count,
        "over_places": matched,
        "active": active,
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


def read_now() -> dict:
    """Read at the next earthquake poll (within 2 minutes), whatever the interval."""
    settings = admin_config.settings()
    settings.weather_tried_at = settings.weather_polled_at = None
    db.session.commit()
    return status_view(settings)


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """Switch the read on or off, and the hazard its history counts for."""
    sent = "hazard_code" in data.model_fields_set
    if sent and data.hazard_code not in known_codes:
        raise ValidationFailed({"hazard_code": f"{data.hazard_code} is not an RA hazard."})
    row = admin_config.settings()
    before = status_view(row)
    row.weather_enabled = data.enabled
    # Master hazard keeps the link now: a client that sends none leaves it as it is.
    if sent:
        row.weather_hazard = data.hazard_code
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "hazard_code")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.weather_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after
