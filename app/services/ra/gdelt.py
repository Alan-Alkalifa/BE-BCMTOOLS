"""GDELT's disaster news: points on the building map, and history for the hazard page.

The GDELT Project (gdeltproject.org) monitors news worldwide and is free to use with credit. Two of
its APIs are read, both without a key:

- **The building map** reads the GKG GeoJSON API (v1, `api/v1/gkg_geojson`): the places news
  articles mention, with the article, for GDELT's themes (e.g. NATURAL_DISASTER_FLOODS). GDELT's
  GEO 2.0 API, which took free keywords, answers 404 since September 2026, and GKG GeoJSON only
  looks back 24 hours. So `flask ra poll-bmkg` (every 2 minutes) calls `poll_if_due`, which
  reads each hazard's themes every POLL_EVERY (1 hour), limited to places in Indonesia, and
  keeps each article's city-level places (ra_gdelt_points) for KEEP (7 days). A building within
  RaSettings.gdelt_radius_km of a news place is listed with it.
- **The hazard page** reads the DOC 2.0 API (`api/v2/doc/doc`): Indonesian news (sourcecountry
  ID) with a hazard's keywords and the building's city, as daily article counts
  (`timelinevolraw`) and the latest articles (`artlist`). DOC searches the past year at most, so
  the counts are kept (ra_gdelt_daily) and build up from the first read, which takes the past
  year. `flask ra run-reminders` (every 30 minutes) calls `sync_if_due`, which reads the city
  and hazard pairs read longest ago (DOC_BATCH per run, 5 seconds apart as GDELT asks), each
  again after gdelt_every_days days.

Themes and keywords per hazard are set in Sites configuration > Past disasters (null: the
defaults below). Changing a hazard's keywords drops its kept counts, which are read again.
"""

from __future__ import annotations

import hashlib
import json
import re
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
from ...models import RaGdeltArticle, RaGdeltDaily, RaGdeltPoint, RaGdeltRead, RaLocation, User
from ..admin import audit
from . import admin_config
from .crisis import distance_m, pin, pinned_locations
from .dibi import year_range

SOURCE = "The GDELT Project"
SOURCE_URL = "https://www.gdeltproject.org/"
THEMES_URL = "http://data.gdeltproject.org/api/v2/guides/LOOKUP-GKGTHEMES.TXT"
GKG_URL = "https://api.gdeltproject.org/api/v1/gkg_geojson"
DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
USER_AGENT = "BCM-Tools/1.0 (business continuity; disaster news)"
TIMEOUT = 30
POLL_EVERY = timedelta(hours=1)
KEEP = timedelta(days=7)
# GDELT asks for one DOC request every 5 seconds, counted from any request to it (a map read
# just before counts too). A 429 is tried once more after BUSY_WAIT_SECONDS.
DOC_PAUSE_SECONDS = 5.5
BUSY_WAIT_SECONDS = 15
GKG_PAUSE_SECONDS = 1.0
DOC_BATCH = 10
RETRY_AFTER = timedelta(hours=6)
MAX_ROWS = 5000
ARTICLES_PER_READ = 10
ARTICLES_KEPT = 20
LATEST = 5
MAP_ARTICLES = 10
MAP_LIMIT = 500
# Indonesia, with a margin: south, west, north, east.
BOUNDS = (-11.2, 94.7, 6.3, 141.1)
# GKG's geographic resolution: 1 country, 2 province (ADM1), 3 city or landmark. Only city-level
# places are kept: a country's or a province's centre would put news far from where it happened.
CITY_LEVEL = 3
MAX_TERMS = 10
TERM = re.compile(r"^[\w][\w .'/-]{1,58}[\w.]$", re.UNICODE)
THEME = re.compile(r"^[A-Z][A-Z0-9_]{2,119}$")

# GDELT's GKG themes for the map, per hazard (LOOKUP-GKGTHEMES.TXT lists them all).
DEFAULT_THEMES = {
    "H01": ["NATURAL_DISASTER_FLOODS"],
    "H02": ["NATURAL_DISASTER_LANDSLIDES"],
    "H03": ["NATURAL_DISASTER_EARTHQUAKE"],
    "H04": ["NATURAL_DISASTER_TSUNAMI"],
    "H05": ["NATURAL_DISASTER_TORNADO", "NATURAL_DISASTER_HURRICANE"],
    "H08": ["NATURAL_DISASTER_VOLCANO"],
    "H09": ["NATURAL_DISASTER_WILDFIRE"],
    "H21": ["TERROR"],
}
# Words in Indonesian news, per hazard, for the hazard page (DOC 2.0, any of them).
DEFAULT_KEYWORDS = {
    "H01": ["banjir", "banjir bandang", "flood"],
    "H02": ["tanah longsor", "longsor", "landslide"],
    "H03": ["gempa", "gempa bumi", "earthquake"],
    "H04": ["tsunami"],
    "H05": ["puting beliung", "angin kencang", "badai"],
    "H08": ["erupsi", "gunung meletus", "eruption"],
    "H09": ["kebakaran hutan", "karhutla", "wildfire"],
    "H14": ["kebakaran gedung", "kebakaran"],
    "H15": ["ledakan", "explosion"],
    "H19": ["kerusuhan", "riot"],
    "H21": ["terorisme", "teroris", "terrorism"],
    "H22": ["pemadaman listrik", "listrik padam", "blackout"],
}

# URL -> the answer's bytes.
Feeder = Callable[[str], bytes]


class GdeltBusy(RuntimeError):
    """GDELT asked to slow down: the run stops and the rest waits for the next one."""


@dataclass
class PollResult:
    themes: int = 0
    read: int = 0
    kept: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class SyncResult:
    pairs: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def _hash(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest()


# --- settings ----------------------------------------------------------------------------------


def themes_of(settings=None) -> dict[str, list[str]]:
    settings = settings or admin_config.settings()
    return settings.gdelt_themes if settings.gdelt_themes is not None else DEFAULT_THEMES


def keywords_of(settings=None) -> dict[str, list[str]]:
    settings = settings or admin_config.settings()
    return settings.gdelt_keywords if settings.gdelt_keywords is not None else DEFAULT_KEYWORDS


def city_name(city: str | None) -> str | None:
    """The city as news writes it: "Kota Adm. Jakarta Selatan" is "Jakarta Selatan", "Kabupaten
    Bogor" is "Bogor"."""
    text = " ".join((city or "").replace(".", ". ").split())
    text = re.sub(
        r"^(kota\s+administrasi|kota\s+adm\.?|kabupaten|kab\.?|kota)\s+", "", text, flags=re.I
    )
    text = " ".join(text.split()).strip(" .,")
    return text or None


def city_key(city: str | None) -> str | None:
    name = city_name(city)
    return name.lower()[:120] if name else None


# --- reading GDELT -----------------------------------------------------------------------------


# When this process last asked GDELT anything, shared by every reader: GDELT counts its
# requests per address, whichever API they go to.
_LAST_REQUEST = {"at": 0.0}


def http_feeder(pause: float = 0.0, timeout: int | None = None) -> Feeder:
    seconds = timeout or current_app.config.get("GDELT_TIMEOUT_SECONDS", TIMEOUT)

    def get(url: str) -> bytes:
        wait = pause - (time.monotonic() - _LAST_REQUEST["at"])
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(  # noqa: S310 (https only, checked in read)
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 429:
                raise GdeltBusy("GDELT asked to slow down (HTTP 429).") from None
            raise RuntimeError(f"HTTP {error.code} from GDELT.") from None
        finally:
            _LAST_REQUEST["at"] = time.monotonic()

    def read(url: str) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"Not an https:// address: {url}")
        try:
            return get(url)
        except GdeltBusy:
            # Once more after a longer wait; a second 429 stops the run.
            time.sleep(BUSY_WAIT_SECONDS)
            return get(url)

    return read


def _json(raw: bytes) -> dict:
    """GDELT answers a bad or too frequent request with a line of text, not JSON."""
    text = raw.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        message = " ".join(text.split())[:200]
        if "limit requests" in message.lower():
            raise GdeltBusy(f"GDELT: {message}") from None
        raise RuntimeError(f"GDELT: {message}") from None
    if not isinstance(data, dict):
        raise RuntimeError("GDELT's answer isn't a JSON object.")
    return data


def _time(value) -> datetime | None:
    """GDELT writes times as 20261123T031500Z, 20261123031500 or 2026-11-23T03:15:00Z (UTC)."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime((digits + "000000")[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None


def gkg_url(theme: str, minutes: int) -> str:
    query = theme
    country = current_app.config.get("GDELT_GKG_GEONAME", "Indonesia")
    if country:
        query = f"{theme},geoname:{country}"
    params = {
        "QUERY": query,
        "TIMESPAN": str(max(15, min(1440, minutes))),
        "OUTPUTTYPE": "1",
        "OUTPUTFIELDS": "name,geores,url,domain,lang,tone",
        "MAXROWS": str(MAX_ROWS),
    }
    base = current_app.config.get("GDELT_GKG_URL") or GKG_URL
    return f"{base}?{urllib.parse.urlencode(params)}"


def parse_gkg(raw: bytes) -> list[dict]:
    """The city-level places in Indonesia, each with its article: name, lat, lon, url, domain,
    language, tone and when it was published."""
    data = _json(raw)
    found = []
    for feature in data.get("features") or []:
        properties = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        url = str(properties.get("url") or properties.get("oneurl") or "").strip()
        if len(coordinates) < 2 or not url.startswith(("http://", "https://")):
            continue
        try:
            lon, lat = float(coordinates[0]), float(coordinates[1])
            geores = int(properties.get("geores") or 0)
        except (TypeError, ValueError):
            continue
        south, west, north, east = BOUNDS
        if geores != CITY_LEVEL or not (south <= lat <= north and west <= lon <= east):
            continue
        tone = properties.get("urltone", properties.get("tone"))
        try:
            tone = round(float(tone), 2) if tone not in (None, "") else None
        except (TypeError, ValueError):
            tone = None
        found.append(
            {
                "name": str(properties.get("name") or "")[:255] or None,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "url": url[:1000],
                "domain": str(properties.get("domain") or "")[:255] or None,
                "language": str(properties.get("urllangcode") or properties.get("lang") or "")[:16]
                or None,
                "tone": tone,
                "published_at": _time(
                    properties.get("urlpubtimedate") or properties.get("pubtimedate")
                ),
            }
        )
    return found


def _query(keywords: list[str], city: str) -> str:
    terms = [f'"{word}"' if " " in word else word for word in keywords]
    words = terms[0] if len(terms) == 1 else f"({' OR '.join(terms)})"
    return f'{words} "{city}" sourcecountry:ID'


def doc_url(mode: str, keywords: list[str], city: str, timespan: str) -> str:
    params = {"query": _query(keywords, city), "mode": mode, "format": "json", "timespan": timespan}
    if mode == "artlist":
        params.update({"maxrecords": str(ARTICLES_PER_READ), "sort": "datedesc"})
    base = current_app.config.get("GDELT_DOC_URL") or DOC_URL
    return f"{base}?{urllib.parse.urlencode(params)}"


def parse_timeline(raw: bytes) -> dict[date, int]:
    """Articles per day (UTC) from `timelinevolraw`, whatever its step."""
    counts: dict[date, int] = {}
    for series in _json(raw).get("timeline") or []:
        for point in series.get("data") or []:
            moment = _time(point.get("date"))
            try:
                value = int(float(point.get("value") or 0))
            except (TypeError, ValueError):
                continue
            if moment is not None:
                counts[moment.date()] = counts.get(moment.date(), 0) + max(value, 0)
        break  # one series: the article count
    return counts


def parse_articles(raw: bytes) -> list[dict]:
    found = []
    for item in _json(raw).get("articles") or []:
        url = str(item.get("url") or "").strip()
        seen = _time(item.get("seendate"))
        if not url.startswith(("http://", "https://")) or seen is None:
            continue
        found.append(
            {
                "url": url[:1000],
                "title": " ".join(str(item.get("title") or "").split())[:500] or None,
                "domain": str(item.get("domain") or "")[:255] or None,
                "language": str(item.get("language") or "")[:64] or None,
                "seen_at": seen,
            }
        )
    return found


# --- the building map: GKG GeoJSON, every hour -------------------------------------------------


def poll(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult:
    """Read each hazard's themes over the time since the last read (24 hours at most) and keep
    the new places. One theme's failure is reported, the others go on."""
    at = at or now()
    feeder = feeder or http_feeder(GKG_PAUSE_SECONDS)
    settings = admin_config.settings()
    last = settings.gdelt_polled_at
    minutes = 1440 if last is None else int((at - last).total_seconds() // 60) + 30
    settings.gdelt_tried_at = at
    db.session.commit()
    result = PollResult()
    for code, themes in sorted(themes_of(settings).items()):
        for theme in themes:
            result.themes += 1
            try:
                rows = parse_gkg(feeder(gkg_url(theme, minutes)))
            except Exception as error:  # noqa: BLE001 (reported, the other themes go on)
                result.errors.append(f"{theme}: {str(error)[:200]}")
                if isinstance(error, GdeltBusy):
                    break
                continue
            result.read += len(rows)
            result.kept += _keep_points(code, theme, rows, at)
    db.session.execute(db.delete(RaGdeltPoint).where(RaGdeltPoint.published_at < at - KEEP))
    settings = admin_config.settings()
    settings.gdelt_tried_at = at
    if len(result.errors) < result.themes or not result.themes:
        settings.gdelt_polled_at = at
    settings.gdelt_poll_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def _keep_points(code: str, theme: str, rows: list[dict], at: datetime) -> int:
    hashes = {_hash(row["url"]) for row in rows}
    known = set()
    for start in range(0, len(hashes), 500):
        chunk = list(hashes)[start : start + 500]
        known.update(
            (url_hash, float(lat), float(lon))
            for url_hash, lat, lon in db.session.execute(
                db.select(
                    RaGdeltPoint.url_hash, RaGdeltPoint.latitude, RaGdeltPoint.longitude
                ).where(RaGdeltPoint.hazard_code == code, RaGdeltPoint.url_hash.in_(chunk))
            )
        )
    kept = 0
    for row in rows:
        key = (_hash(row["url"]), row["lat"], row["lon"])
        if key in known:
            continue
        known.add(key)
        db.session.add(
            RaGdeltPoint(
                url=row["url"],
                url_hash=key[0],
                hazard_code=code,
                theme=theme[:120],
                name=row["name"],
                latitude=Decimal(str(row["lat"])),
                longitude=Decimal(str(row["lon"])),
                domain=row["domain"],
                language=row["language"],
                tone=Decimal(str(row["tone"])) if row["tone"] is not None else None,
                published_at=row["published_at"] or at,
                first_seen_at=at,
            )
        )
        kept += 1
    db.session.commit()
    return kept


def poll_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult | None:
    """The scheduled read (GDELT_SCHEDULED, off in tests): every POLL_EVERY while on."""
    at = at or now()
    if feeder is None and not current_app.config.get("GDELT_SCHEDULED", True):
        return None
    settings = admin_config.settings()
    if not settings.gdelt_enabled:
        return None
    tried = settings.gdelt_tried_at or settings.gdelt_polled_at
    if tried is not None and at - tried < POLL_EVERY:
        return None
    return poll(feeder, at)


def report(hazard: str | None = None, days: int = 7, at: datetime | None = None) -> dict:
    """The news places of the last `days` days (7 at most), one per place, with the hazards,
    the number of articles, the latest ones and the buildings within the radius. Places with a
    building first, then the most reported."""
    at = at or now()
    days = max(1, min(int(days or 7), KEEP.days))
    settings = admin_config.settings()
    radius_m = float(settings.gdelt_radius_km) * 1000
    statement = db.select(RaGdeltPoint).where(RaGdeltPoint.published_at >= at - timedelta(days))
    if hazard:
        statement = statement.where(RaGdeltPoint.hazard_code == hazard)
    groups: dict[tuple, dict] = {}
    for row in db.session.scalars(statement):
        key = (float(row.latitude), float(row.longitude))
        group = groups.setdefault(key, {"name": row.name, "lat": key[0], "lon": key[1], "rows": []})
        group["rows"].append(row)
    places = pinned_locations(include_inactive=True)
    items = []
    affected: set[int] = set()
    for group in groups.values():
        rows = sorted(group["rows"], key=lambda row: (row.published_at, row.id), reverse=True)
        near = []
        for place in places:
            point = pin(place)
            distance = distance_m(group["lat"], group["lon"], *point) if point else None
            if distance is not None and distance <= radius_m:
                near.append((distance, place))
        near.sort(key=lambda pair: (pair[0], pair[1].id))
        affected.update(place.id for _distance, place in near)
        seen_urls: set[str] = set()
        articles = []
        for row in rows:
            if row.url_hash in seen_urls:
                continue
            seen_urls.add(row.url_hash)
            if len(articles) < MAP_ARTICLES:
                articles.append(
                    {
                        "url": row.url,
                        "domain": row.domain,
                        "language": row.language,
                        "hazard_code": row.hazard_code,
                        "tone": float(row.tone) if row.tone is not None else None,
                        "published_at": _iso(row.published_at),
                    }
                )
        items.append(
            {
                "key": f"{group['lat']:.4f},{group['lon']:.4f}",
                "name": group["name"],
                "lat": group["lat"],
                "lon": group["lon"],
                "hazards": sorted({row.hazard_code for row in rows}),
                "articles_count": len(seen_urls),
                "last": _iso(rows[0].published_at),
                "articles": articles,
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
    items.sort(key=lambda item: (not item["places"], -item["articles_count"], item["key"]))
    return {
        "items": items[:MAP_LIMIT],
        "matching": len(items),
        "affected": len(affected),
        "hazard": hazard,
        "days": days,
        "radius_km": float(settings.gdelt_radius_km),
        "hazards": sorted(themes_of(settings)),
        **map_status(settings, at),
    }


def map_status(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    polled = settings.gdelt_polled_at
    return {
        "enabled": bool(settings.gdelt_enabled),
        "polled_at": _iso(polled),
        "poll_error": settings.gdelt_poll_error,
        "stale": bool(settings.gdelt_enabled) and (polled is None or at - polled > POLL_EVERY * 3),
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


# --- the hazard page: DOC 2.0, per city and hazard ---------------------------------------------


def cities() -> dict[str, str]:
    """The cities of the buildings not deleted, by key."""
    found: dict[str, str] = {}
    for city in db.session.scalars(
        db.select(RaLocation.city).where(RaLocation.deleted_at.is_(None)).distinct()
    ):
        key, name = city_key(city), city_name(city)
        if key and name:
            found.setdefault(key, name[:120])
    return found


def due_pairs(at: datetime, settings=None) -> list[tuple[str, str, str]]:
    """(city key, city, hazard) to read, never read first, then those read longest ago."""
    settings = settings or admin_config.settings()
    codes = [code for code, words in sorted(keywords_of(settings).items()) if words]
    reads = {
        (row.city_key, row.hazard_code): row for row in db.session.scalars(db.select(RaGdeltRead))
    }
    every = timedelta(days=settings.gdelt_every_days)
    due = []
    for key, name in sorted(cities().items()):
        for code in codes:
            row = reads.get((key, code))
            if row is None:
                due.append((datetime.min, key, name, code))
                continue
            if row.tried_at and row.error and at - row.tried_at < RETRY_AFTER:
                continue
            if row.read_at is None or at - row.read_at >= every:
                due.append((row.read_at or datetime.min, key, name, code))
    due.sort()
    return [(key, name, code) for _when, key, name, code in due]


def read_pair(key: str, name: str, code: str, feeder: Feeder, at: datetime) -> None:
    """Search one city and hazard: the daily counts since the last read (the past year the
    first time) and the latest articles."""
    words = keywords_of().get(code) or []
    row = db.session.get(RaGdeltRead, (key, code))
    if row is None:
        row = RaGdeltRead(city_key=key, hazard_code=code, city=name)
        db.session.add(row)
    row.city, row.tried_at = name, at
    first = row.read_at is None or at - row.read_at > timedelta(days=300)
    # Daily steps need a span of more than a week.
    timespan = "1y" if first else f"{max(8, (at - row.read_at).days + 2)}d"
    try:
        counts = parse_timeline(feeder(doc_url("timelinevolraw", words, name, timespan)))
        articles = parse_articles(feeder(doc_url("artlist", words, name, timespan)))
    except Exception as error:
        row.error = str(error)[:500]
        db.session.commit()
        raise
    start = (at - (timedelta(days=365) if first else timedelta(days=int(timespan[:-1])))).date()
    db.session.execute(
        db.delete(RaGdeltDaily).where(
            RaGdeltDaily.city_key == key,
            RaGdeltDaily.hazard_code == code,
            RaGdeltDaily.day >= start,
        )
    )
    for day, count in counts.items():
        if count > 0 and day >= start:
            db.session.add(RaGdeltDaily(city_key=key, hazard_code=code, day=day, count=count))
    known = set(
        db.session.scalars(
            db.select(RaGdeltArticle.url_hash).where(
                RaGdeltArticle.city_key == key, RaGdeltArticle.hazard_code == code
            )
        )
    )
    for article in articles:
        url_hash = _hash(article["url"])
        if url_hash in known:
            continue
        known.add(url_hash)
        db.session.add(RaGdeltArticle(city_key=key, hazard_code=code, url_hash=url_hash, **article))
    db.session.flush()
    stale = db.session.scalars(
        db.select(RaGdeltArticle.id)
        .where(RaGdeltArticle.city_key == key, RaGdeltArticle.hazard_code == code)
        .order_by(RaGdeltArticle.seen_at.desc(), RaGdeltArticle.id.desc())
        .offset(ARTICLES_KEPT)
    ).all()
    if stale:
        db.session.execute(db.delete(RaGdeltArticle).where(RaGdeltArticle.id.in_(stale)))
    row.held_from = min(row.held_from or start, start)
    row.read_at, row.error = at, None
    db.session.commit()


def sync(
    feeder: Feeder | None = None, at: datetime | None = None, limit: int | None = None
) -> SyncResult:
    """Read the pairs due, DOC_BATCH (GDELT_DOC_BATCH) at most. GDELT asking to slow down stops
    the run."""
    at = at or now()
    feeder = feeder or http_feeder(DOC_PAUSE_SECONDS)
    limit = limit or current_app.config.get("GDELT_DOC_BATCH", DOC_BATCH)
    result = SyncResult()
    for key, name, code in due_pairs(at)[:limit]:
        try:
            read_pair(key, name, code, feeder, at)
            result.pairs += 1
        except Exception as error:  # noqa: BLE001 (kept on the pair, shown in Sites configuration)
            db.session.rollback()
            result.errors.append(f"{name}, {code}: {str(error)[:200]}")
            if isinstance(error, GdeltBusy):
                break
    settings = admin_config.settings()
    settings.gdelt_history_at = at
    settings.gdelt_history_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def sync_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> SyncResult | None:
    """The scheduled read (GDELT_SCHEDULED, off in tests), while GDELT is on and pairs are due."""
    at = at or now()
    if feeder is None and not current_app.config.get("GDELT_SCHEDULED", True):
        return None
    if not admin_config.settings().gdelt_enabled or not due_pairs(at):
        return None
    return sync(feeder, at)


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """Per hazard with keywords: the articles about it in the building's city in the review
    years (the last dibi_years years without them), the days with one, the last day and the
    latest five articles."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    key, name = city_key(location.city), city_name(location.city)
    keywords = keywords_of(settings)
    base = {
        "enabled": bool(settings.gdelt_enabled),
        "city": name,
        "from_year": from_year,
        "to_year": to_year,
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "hazards": {},
    }
    if not key:
        return base
    reads = {
        row.hazard_code: row
        for row in db.session.scalars(db.select(RaGdeltRead).where(RaGdeltRead.city_key == key))
    }
    totals = {
        code: (int(articles or 0), int(days or 0), last)
        for code, articles, days, last in db.session.execute(
            db.select(
                RaGdeltDaily.hazard_code,
                db.func.sum(RaGdeltDaily.count),
                db.func.count(RaGdeltDaily.day),
                db.func.max(RaGdeltDaily.day),
            )
            .where(
                RaGdeltDaily.city_key == key,
                RaGdeltDaily.day >= start.date(),
                RaGdeltDaily.day <= end.date(),
            )
            .group_by(RaGdeltDaily.hazard_code)
        )
    }
    hazards = {}
    for code, words in sorted(keywords.items()):
        if not words:
            continue
        read = reads.get(code)
        articles, days, last = totals.get(code, (0, 0, None))
        latest = db.session.scalars(
            db.select(RaGdeltArticle)
            .where(
                RaGdeltArticle.city_key == key,
                RaGdeltArticle.hazard_code == code,
                RaGdeltArticle.seen_at >= start,
                RaGdeltArticle.seen_at <= end,
            )
            .order_by(RaGdeltArticle.seen_at.desc(), RaGdeltArticle.id.desc())
            .limit(LATEST)
        ).all()
        hazards[code] = {
            "keywords": words,
            "read_at": _iso(read.read_at) if read else None,
            "held_from": _iso(read.held_from) if read else None,
            "articles": articles,
            "days": days,
            "last": _iso(last),
            "items": [
                {
                    "url": row.url,
                    "title": row.title,
                    "domain": row.domain,
                    "seen_at": _iso(row.seen_at),
                }
                for row in latest
            ],
        }
    return {**base, "hazards": hazards}


# --- Sites configuration -----------------------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    points = db.session.scalar(db.select(db.func.count(RaGdeltPoint.id)))
    read, first = db.session.execute(
        db.select(db.func.count(RaGdeltRead.read_at), db.func.min(RaGdeltRead.held_from))
    ).one()
    failing = db.session.scalar(
        db.select(db.func.count()).select_from(RaGdeltRead).where(RaGdeltRead.error.is_not(None))
    )
    city_count = len(cities())
    codes = [code for code, words in keywords_of(settings).items() if words]
    return {
        **map_status(settings, at),
        "radius_km": float(settings.gdelt_radius_km),
        "every_days": settings.gdelt_every_days,
        "themes": themes_of(settings),
        "keywords": keywords_of(settings),
        "default_themes": DEFAULT_THEMES,
        "default_keywords": DEFAULT_KEYWORDS,
        "themes_url": THEMES_URL,
        "points": points,
        "history": {
            "cities": city_count,
            "pairs": city_count * len(codes),
            "read": read,
            "due": len(due_pairs(at, settings)),
            "failing": failing,
            "held_from": _iso(first),
            "ran_at": _iso(settings.gdelt_history_at),
            "error": settings.gdelt_history_error,
        },
    }


def _terms(raw: dict[str, list[str]], known: set[str], field_name: str, pattern) -> dict:
    clean: dict[str, list[str]] = {}
    for code, words in raw.items():
        if code not in known:
            raise ValidationFailed({f"{field_name}.{code}": f"{code} is not an RA hazard."})
        seen: list[str] = []
        for word in words:
            text = " ".join(str(word).split())
            if field_name == "themes":
                text = text.upper()
            if not text:
                continue
            if not pattern.match(text) or '"' in text:
                problem = (
                    "Use GDELT theme names: capital letters, digits and _ (e.g. "
                    "NATURAL_DISASTER_FLOODS)."
                    if field_name == "themes"
                    else f'"{text}": 3 to 60 letters, digits or spaces.'
                )
                raise ValidationFailed({f"{field_name}.{code}": problem})
            if text.lower() not in (item.lower() for item in seen):
                seen.append(text)
        if len(seen) > MAX_TERMS:
            raise ValidationFailed({f"{field_name}.{code}": f"At most {MAX_TERMS}."})
        if seen:
            clean[code] = seen
    return dict(sorted(clean.items()))


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """On or off, the radius, how often a city is read, and the themes and keywords per
    hazard. A hazard whose keywords change loses its kept counts (read again), one whose
    themes change its map points."""
    themes = _terms(data.themes, known_codes, "themes", THEME)
    keywords = _terms(data.keywords, known_codes, "keywords", TERM)
    row = admin_config.settings()
    before = status_view(row)
    old_themes, old_keywords = themes_of(row), keywords_of(row)
    row.gdelt_enabled = data.enabled
    row.gdelt_radius_km = Decimal(str(round(data.radius_km, 1)))
    row.gdelt_every_days = data.every_days
    row.gdelt_themes = None if themes == DEFAULT_THEMES else themes
    row.gdelt_keywords = None if keywords == DEFAULT_KEYWORDS else keywords
    row.updated_by = actor
    for code in set(old_keywords) | set(keywords):
        if old_keywords.get(code) != keywords.get(code):
            for model in (RaGdeltDaily, RaGdeltArticle, RaGdeltRead):
                db.session.execute(
                    db.delete(model).where(model.hazard_code == code)  # type: ignore[attr-defined]
                )
    for code in set(old_themes) | set(themes):
        if old_themes.get(code) != themes.get(code):
            db.session.execute(db.delete(RaGdeltPoint).where(RaGdeltPoint.hazard_code == code))
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "radius_km", "every_days", "themes", "keywords")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.gdelt_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after


def read_now() -> dict:
    """Read the map at the next earthquake poll (within 2 minutes) and every city again over
    the next runs."""
    settings = admin_config.settings()
    settings.gdelt_tried_at = settings.gdelt_polled_at = None
    db.session.execute(db.update(RaGdeltRead).values(read_at=None, tried_at=None, error=None))
    db.session.commit()
    return status_view(settings)
