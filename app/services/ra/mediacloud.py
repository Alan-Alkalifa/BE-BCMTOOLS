"""Media Cloud's news archive: the hazard page's history of each incident hazard, since 2016.

Media Cloud (mediacloud.org, an open-source archive of online news) answers keyword searches over
a date range with the matching stories. Its search API needs a free key (MEDIACLOUD_API_KEY);
without one Media Cloud is off. It replaces GDELT's DOC 2.0 API for the history, which refuses
every request since 23 Nov 2026.

**Strict rule.** Only the hazards set as Incident (Sites configuration > Disaster or incident)
with keywords are searched, across all of Indonesia: one search per hazard, whose headline must
name the hazard (one of its keywords), in Indonesian:

    article_title:(perampokan OR rampok OR robbery) AND language:id

A story then counts for a city only when its **headline** also names that city: one of the 514
regencies and cities of Indonesia (regencies.csv, Kepmendagri 2022) or a building's city. A
headline naming none is not counted. Names that are also everyday words (Batu, Batang, Buru,
Metro, Palu, ...) count only after "Kota", "Kabupaten", "di", "ke" or "dari", capitalised.

Disasters come from BNPB's DIBI, GDACS and NASA FIRMS. The keywords are the ones GDELT's map
uses (Sites configuration > Past disasters), so one list per hazard serves both.

Media Cloud's search refuses a request that names no collection (HTTP 422), so nothing is read,
and no request is sent, until at least one collection is picked in RA configuration.

Media Cloud allows 4,000 requests a week. `flask ra sync-mediacloud --if-due` (the scheduler,
every 10 minutes) calls `sync_if_due`, which pages through each hazard's stories a quarter at a
time, from 1 Jan 2016 the first time and then from the last day read (MEDIACLOUD_BATCH requests
per run, 10, PAUSE_SECONDS between requests: about 10 a minute, as Media Cloud's own client), the
hazards never read first.
Each hazard is read again every mediacloud_every_days days once its history is in. HTTP 429 stops
the run; the next one waits at least WAIT_AFTER_429, or the Retry-After Media Cloud sends.
"""

from __future__ import annotations

import csv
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
from functools import lru_cache
from pathlib import Path

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaLocation,
    RaMediacloudDaily,
    RaMediacloudHazardRead,
    RaMediacloudStory,
    User,
)
from ..admin import audit
from . import admin_config
from .crisis import hazard_types
from .dibi import year_range
from .gdelt import cities, city_key, city_name, keywords_of

SOURCE = "Media Cloud"
SOURCE_URL = "https://www.mediacloud.org/"
KEY_URL = "https://search.mediacloud.org/"
API_URL = "https://search.mediacloud.org/api/"
PLATFORM = "onlinenews-mediacloud"
USER_AGENT = "BCM-Tools/1.0 (business continuity; incident news history)"
TIMEOUT = 60
HISTORY_START = date(2016, 1, 1)
# Requests a run: 48 runs a day stay under Media Cloud's 4,000 requests a week.
BATCH = 10
# About 10 requests a minute, as Media Cloud's own client.
PAUSE_SECONDS = 6.0
RETRY_AFTER = timedelta(hours=6)
# After HTTP 429 no hazard is read for this long (or for the Retry-After Media Cloud sends, up to
# MAX_WAIT).
WAIT_AFTER_429 = timedelta(minutes=15)
MAX_WAIT = timedelta(hours=24)
RATE_LIMITED = "HTTP 429"
NO_COLLECTION = "Pick at least one collection."
REASON_LIMIT = 200
WINDOW_DAYS = 92
PAGE_SIZE = 1000
MAX_PAGES = 60
STORIES_KEPT = 20
LATEST = 5
MAX_COLLECTIONS = 20

# URL -> the answer's bytes.
Feeder = Callable[[str], bytes]


class RateLimited(RuntimeError):
    """Media Cloud answered HTTP 429; `wait` is how long to leave it alone."""

    def __init__(self, message: str, wait: timedelta):
        super().__init__(message)
        self.wait = wait


@dataclass
class SyncResult:
    hazards: int = 0
    requests: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def _hash(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest()


def api_key() -> str:
    return (current_app.config.get("MEDIACLOUD_API_KEY") or "").strip()


def has_key() -> bool:
    return bool(api_key())


def configured() -> bool:
    """A key and at least one collection: without a collection Media Cloud refuses every search,
    so nothing is read."""
    return has_key() and bool(collections_of())


def picked_collections(settings=None) -> list[dict]:
    """The collections searched, each {id, name} (a bare id from an earlier save has no name)."""
    settings = settings or admin_config.settings()
    found = []
    for item in settings.mediacloud_collections or []:
        if isinstance(item, dict):
            found.append({"id": int(item["id"]), "name": item.get("name")})
        else:
            found.append({"id": int(item), "name": None})
    return found


def collections_of(settings=None) -> list[int]:
    return [item["id"] for item in picked_collections(settings)]


def incident_keywords(settings=None) -> dict[str, list[str]]:
    """The incident hazards with keywords: the ones searched."""
    types = hazard_types()
    return {
        code: words
        for code, words in sorted(keywords_of(settings).items())
        if words and types.get(code, "incident") == "incident"
    }


# --- the strict query --------------------------------------------------------------------------


def _term(word: str) -> str:
    """A keyword as Media Cloud's query syntax wants it: a phrase in quotes."""
    clean = " ".join(word.replace('"', " ").split())
    return f'"{clean}"' if " " in clean or "-" in clean else clean


def query(keywords: list[str]) -> str:
    """The headline must name one of the hazard's keywords, in Indonesian, anywhere in
    Indonesia (the city it names is found afterwards)."""
    words = " OR ".join(_term(word) for word in keywords)
    return f"article_title:({words}) AND language:id"


# --- reading Media Cloud -----------------------------------------------------------------------


def http_feeder(timeout: int | None = None, pause: float = PAUSE_SECONDS) -> Feeder:
    seconds = timeout or current_app.config.get("MEDIACLOUD_TIMEOUT_SECONDS", TIMEOUT)
    last = {"at": 0.0}

    def read(url: str) -> bytes:
        if not url.startswith("https://"):
            raise ValueError("Media Cloud is read over https only.")
        wait = pause - (time.monotonic() - last["at"])
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            url,
            headers={
                "Authorization": f"Token {api_key()}",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise RuntimeError(f"Media Cloud refused the key (HTTP {error.code}).") from None
            reason = _reason(error)
            message = f"HTTP {error.code} from Media Cloud" + (f": {reason}" if reason else ".")
            if error.code == 429:
                raise RateLimited(message, _wait_after(error.headers)) from None
            raise RuntimeError(message) from None
        except urllib.error.URLError as error:
            raise RuntimeError(f"Media Cloud could not be reached ({error.reason}).") from None
        finally:
            last["at"] = time.monotonic()

    return read


def _reason(error: urllib.error.HTTPError) -> str:
    """Why Media Cloud refused, from its answer: the "note" of a JSON body, else the first
    characters of the body, as plain text. Never the key."""
    try:
        text = error.read(4096).decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001 (the reason is a courtesy; the status code is enough)
        return ""
    note = None
    try:
        data = json.loads(text)
        note = data.get("note") if isinstance(data, dict) else None
    except ValueError:
        pass
    reason = " ".join(str(note if isinstance(note, str) and note.strip() else text).split())
    if api_key():
        reason = reason.replace(api_key(), "[key]")
    return reason[:REASON_LIMIT].rstrip()


def _wait_after(headers) -> timedelta:
    """How long to wait after HTTP 429: at least WAIT_AFTER_429, longer when Media Cloud sends a
    Retry-After in seconds."""
    try:
        seconds = int(str(headers.get("Retry-After") or "").strip())
    except (ValueError, AttributeError):
        seconds = 0
    return min(max(WAIT_AFTER_429, timedelta(seconds=max(seconds, 0))), MAX_WAIT)


def search_url(path: str, q: str, start: date, end: date, **extra) -> str:
    params = {
        "q": q,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "platform": PLATFORM,
        **{key: str(value) for key, value in extra.items() if value is not None},
    }
    picked = collections_of()
    if picked:
        params["cs"] = ",".join(str(item) for item in picked)
    base = (current_app.config.get("MEDIACLOUD_API_URL") or API_URL).rstrip("/")
    return f"{base}/search/{path}?{urllib.parse.urlencode(params)}"


def _json(raw: bytes) -> dict:
    text = raw.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        raise RuntimeError(f"Media Cloud: {' '.join(text.split())[:200]}") from None
    if not isinstance(data, dict):
        raise RuntimeError("Media Cloud's answer isn't a JSON object.")
    return data


def _day(value) -> date | None:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_page(raw: bytes) -> tuple[list[dict], str | None]:
    """The stories of one `search/story-list` page and the token of the next page."""
    data = _json(raw)
    found = []
    for item in data.get("stories") or []:
        url = str(item.get("url") or "").strip()
        day = _day(item.get("publish_date") or item.get("indexed_date"))
        if not url.startswith(("http://", "https://")) or day is None:
            continue
        found.append(
            {
                "url": url[:1000],
                "title": " ".join(str(item.get("title") or "").split())[:500] or None,
                "media_name": str(item.get("media_name") or "")[:255] or None,
                "published_on": day,
            }
        )
    token = data.get("pagination_token")
    return found, (str(token) if token else None)


# --- the cities of Indonesia --------------------------------------------------------------------

REGENCIES = Path(__file__).with_name("regencies.csv")
# Regency and city names that are also everyday Indonesian words ("batu" stone, "buru" hunt,
# "palu" hammer, "Polda Metro Jaya", "batu bara" coal): they count only after a place word.
AMBIGUOUS = frozenset(
    {
        "batang",
        "batu",
        "batu bara",
        "bima",
        "banjar",
        "buru",
        "landak",
        "malaka",
        "malang",
        "medan",
        "metro",
        "padang",
        "palu",
        "pati",
        "puncak",
        "tebing tinggi",
    }
)
PLACE_WORDS = r"(?:Kota|KOTA|Kabupaten|KABUPATEN|Kab\.|di|Di|DI|ke|Ke|KE|dari|Dari|DARI)"


@lru_cache(maxsize=1)
def regencies() -> dict[str, str]:
    """Indonesia's regencies and cities by key, as news writes them ("Kota Bogor" and "Kabupaten
    Bogor" are both "Bogor")."""
    found: dict[str, str] = {}
    with REGENCIES.open(encoding="utf-8") as handle:
        rows = csv.DictReader(line for line in handle if not line.startswith("#"))
        for row in rows:
            name = re.sub(r"^(Kabupaten|Kota)\s+Administrasi\s+", "", row["name"].strip())
            key, clean = city_key(name), city_name(name)
            if key and clean:
                found.setdefault(key, clean[:120])
    return found


def all_cities() -> dict[str, str]:
    """Every regency and city of Indonesia, and the buildings' cities as they are written."""
    return {**regencies(), **cities()}


@dataclass
class CityMatcher:
    """Finds the cities a headline names: the longest name wins ("Bandung Barat", not
    "Bandung"), each city once."""

    plain: re.Pattern | None
    strict: re.Pattern | None
    keys: dict[str, str]

    def __call__(self, title: str | None) -> list[str]:
        text = " ".join((title or "").split())
        found: list[str] = []
        spans: list[tuple[int, int]] = []
        for pattern in (self.plain, self.strict):
            if pattern is None:
                continue
            for match in pattern.finditer(text):
                start, end = match.span("city")
                if any(start < right and left < end for left, right in spans):
                    continue
                key = self.keys.get(" ".join(match.group("city").lower().split()))
                if key and key not in found:
                    spans.append((start, end))
                    found.append(key)
        return found


def _alternation(names: list[str]) -> str:
    ordered = sorted(names, key=len, reverse=True)
    return "|".join(r"\s+".join(re.escape(part) for part in name.split()) for name in ordered)


def city_matcher(places: dict[str, str] | None = None) -> CityMatcher:
    places = places if places is not None else all_cities()
    keys = {" ".join(name.lower().split()): key for key, name in places.items()}
    plain = [name for name in places.values() if name.lower() not in AMBIGUOUS]
    strict = [name for name in places.values() if name.lower() in AMBIGUOUS]
    edge_left, edge_right = r"(?<!\w)", r"(?!\w)"
    return CityMatcher(
        plain=re.compile(f"{edge_left}(?P<city>{_alternation(plain)}){edge_right}", re.I)
        if plain
        else None,
        strict=re.compile(
            f"{edge_left}{PLACE_WORDS}\\s+(?P<city>{_alternation(strict)}){edge_right}"
        )
        if strict
        else None,
        keys=keys,
    )


# --- the history -------------------------------------------------------------------------------


def due_hazards(at: datetime, settings=None) -> list[str]:
    """The incident hazards to read: never read first, then those whose history is not in yet,
    then those read least recently. A hazard that failed waits RETRY_AFTER."""
    settings = settings or admin_config.settings()
    reads = {row.hazard_code: row for row in db.session.scalars(db.select(RaMediacloudHazardRead))}
    every = timedelta(days=settings.mediacloud_every_days)
    due = []
    for code in incident_keywords(settings):
        row = reads.get(code)
        if row is None:
            due.append((0, datetime.min, code))
            continue
        # A hazard that failed waits; HTTP 429 is waited out for every hazard at once instead.
        if (
            row.tried_at
            and row.error
            and not row.error.startswith(RATE_LIMITED)
            and at - row.tried_at < RETRY_AFTER
        ):
            continue
        if row.read_until is None or row.read_until < at.date() - timedelta(days=1):
            due.append((1, row.read_at or datetime.min, code))
        elif row.read_at is None or at - row.read_at >= every:
            due.append((2, row.read_at, code))
    due.sort()
    return [code for _rank, _when, code in due]


def read_window(
    code: str,
    words: list[str],
    start: date,
    end: date,
    feeder: Feeder,
    match: CityMatcher,
) -> tuple[int, int, int]:
    """Every story of one hazard from `start` to `end` (both included), counted per city its
    headline names. The days of the window are replaced, so reading it again counts nothing
    twice. Returns (requests, stories, stories naming a city)."""
    q = query(words)
    requests = stories = tagged = 0
    counts: dict[tuple[str, date], int] = {}
    latest: dict[str, list[dict]] = {}
    token = None
    while True:
        raw = feeder(
            search_url(
                "story-list",
                q,
                start,
                end,
                page_size=PAGE_SIZE,
                sort_order="desc",
                pagination_token=token,
            )
        )
        requests += 1
        page, token = parse_page(raw)
        for story in page:
            if not start <= story["published_on"] <= end:
                continue
            stories += 1
            keys = match(story["title"])
            tagged += bool(keys)
            for key in keys:
                counts[(key, story["published_on"])] = (
                    counts.get((key, story["published_on"]), 0) + 1
                )
                kept = latest.setdefault(key, [])
                if len(kept) < STORIES_KEPT:
                    kept.append(story)
        if not token or not page or requests >= MAX_PAGES:
            break
    db.session.execute(
        db.delete(RaMediacloudDaily).where(
            RaMediacloudDaily.hazard_code == code,
            RaMediacloudDaily.day >= start,
            RaMediacloudDaily.day <= end,
        )
    )
    for (key, day), count in counts.items():
        db.session.add(RaMediacloudDaily(city_key=key, hazard_code=code, day=day, count=count))
    for key, found in latest.items():
        known = set(
            db.session.scalars(
                db.select(RaMediacloudStory.url_hash).where(
                    RaMediacloudStory.city_key == key, RaMediacloudStory.hazard_code == code
                )
            )
        )
        for story in found:
            url_hash = _hash(story["url"])
            if url_hash not in known:
                known.add(url_hash)
                db.session.add(
                    RaMediacloudStory(city_key=key, hazard_code=code, url_hash=url_hash, **story)
                )
        db.session.flush()
        stale = db.session.scalars(
            db.select(RaMediacloudStory.id)
            .where(RaMediacloudStory.city_key == key, RaMediacloudStory.hazard_code == code)
            .order_by(RaMediacloudStory.published_on.desc(), RaMediacloudStory.id.desc())
            .offset(STORIES_KEPT)
        ).all()
        if stale:
            db.session.execute(db.delete(RaMediacloudStory).where(RaMediacloudStory.id.in_(stale)))
    return requests, stories, tagged


def read_hazard(
    code: str, feeder: Feeder, at: datetime, budget: int, match: CityMatcher | None = None
) -> int:
    """Read one hazard a quarter at a time from where it stopped (1 Jan 2016 the first time,
    the last day read again), while `budget` requests are left; a quarter is always finished.
    Each quarter is saved as it is read. Returns the requests made."""
    words = incident_keywords().get(code) or []
    match = match or city_matcher()
    row = db.session.get(RaMediacloudHazardRead, code)
    if row is None:
        row = RaMediacloudHazardRead(hazard_code=code, stories=0, tagged=0)
        db.session.add(row)
    row.tried_at = at
    today = at.date()
    start = row.read_until or HISTORY_START
    used = 0
    while used < budget and start <= today:
        end = min(start + timedelta(days=WINDOW_DAYS - 1), today)
        try:
            requests, stories, tagged = read_window(code, words, start, end, feeder, match)
        except Exception as error:
            db.session.rollback()
            row = db.session.get(RaMediacloudHazardRead, code) or RaMediacloudHazardRead(
                hazard_code=code, stories=0, tagged=0
            )
            db.session.add(row)
            row.tried_at, row.error = at, str(error)[:500]
            db.session.commit()
            raise
        used += requests
        row.held_from = min(row.held_from or start, start)
        row.read_until = end
        row.stories = (row.stories or 0) + stories
        row.tagged = (row.tagged or 0) + tagged
        row.error = None
        if end == today:
            row.read_at = at
        db.session.commit()
        if end == today:
            break
        start = end + timedelta(days=1)
    return used


def sync(
    feeder: Feeder | None = None, at: datetime | None = None, limit: int | None = None
) -> SyncResult:
    """Read the hazards due with `limit` (MEDIACLOUD_BATCH) requests at most. Nothing is sent
    without a collection or while Media Cloud asked to be left alone (HTTP 429). A refused key or
    HTTP 429 stops the run."""
    at = at or now()
    result = SyncResult()
    settings = admin_config.settings()
    if not collections_of(settings):
        result.errors.append(NO_COLLECTION)
        return result
    if settings.mediacloud_wait_until and at < settings.mediacloud_wait_until:
        result.errors.append(
            f"Media Cloud asked to wait: not before {_iso(settings.mediacloud_wait_until)}."
        )
        return result
    feeder = feeder or http_feeder()
    limit = limit or current_app.config.get("MEDIACLOUD_BATCH", BATCH)
    match = city_matcher()
    for code in due_hazards(at):
        if result.requests >= limit:
            break
        try:
            result.requests += read_hazard(code, feeder, at, limit - result.requests, match)
            result.hazards += 1
        except Exception as error:  # noqa: BLE001 (kept on the hazard, shown in configuration)
            db.session.rollback()
            result.requests += 1
            result.errors.append(f"{code}: {str(error)[: REASON_LIMIT + 60]}")
            if isinstance(error, RateLimited):
                admin_config.settings().mediacloud_wait_until = at + error.wait
                break
            if "refused the key" in str(error) or str(error).startswith(RATE_LIMITED):
                break
    settings = admin_config.settings()
    settings.mediacloud_history_at = at
    settings.mediacloud_history_error = "\n".join(result.errors[:5]) or None
    db.session.commit()
    return result


def sync_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> SyncResult | None:
    """The scheduled read (MEDIACLOUD_SCHEDULED, off in tests), while Media Cloud is on with a
    key and a collection, not asked to wait, and hazards are due."""
    at = at or now()
    if feeder is None and not current_app.config.get("MEDIACLOUD_SCHEDULED", True):
        return None
    settings = admin_config.settings()
    if not settings.mediacloud_enabled or not configured():
        return None
    if settings.mediacloud_wait_until and at < settings.mediacloud_wait_until:
        return None
    if not due_hazards(at):
        return None
    return sync(feeder, at)


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """Per incident hazard with keywords: the stories whose headline names it and the
    building's city in the review years (the last dibi_years years without them), as far as
    read (`read_until`), the days with one, the last day and the latest five."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    key, name = city_key(location.city), city_name(location.city)
    base = {
        "enabled": bool(settings.mediacloud_enabled) and configured(),
        "city": name,
        "from_year": from_year,
        "to_year": to_year,
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "hazards": {},
    }
    if not key:
        return base
    reads = {row.hazard_code: row for row in db.session.scalars(db.select(RaMediacloudHazardRead))}
    totals = {
        code: (int(stories or 0), int(days or 0), last)
        for code, stories, days, last in db.session.execute(
            db.select(
                RaMediacloudDaily.hazard_code,
                db.func.sum(RaMediacloudDaily.count),
                db.func.count(RaMediacloudDaily.day),
                db.func.max(RaMediacloudDaily.day),
            )
            .where(
                RaMediacloudDaily.city_key == key,
                RaMediacloudDaily.day >= start.date(),
                RaMediacloudDaily.day <= end.date(),
            )
            .group_by(RaMediacloudDaily.hazard_code)
        )
    }
    hazards = {}
    for code, words in incident_keywords(settings).items():
        read = reads.get(code)
        stories, days, last = totals.get(code, (0, 0, None))
        latest = db.session.scalars(
            db.select(RaMediacloudStory)
            .where(
                RaMediacloudStory.city_key == key,
                RaMediacloudStory.hazard_code == code,
                RaMediacloudStory.published_on >= start.date(),
                RaMediacloudStory.published_on <= end.date(),
            )
            .order_by(RaMediacloudStory.published_on.desc(), RaMediacloudStory.id.desc())
            .limit(LATEST)
        ).all()
        hazards[code] = {
            "keywords": words,
            "read_at": _iso(read.read_at) if read else None,
            "held_from": _iso(read.held_from) if read else None,
            "read_until": _iso(read.read_until) if read else None,
            "stories": stories,
            "days": days,
            "last": _iso(last),
            "items": [
                {
                    "url": row.url,
                    "title": row.title,
                    "media_name": row.media_name,
                    "published_on": _iso(row.published_on),
                }
                for row in latest
            ],
        }
    return {**base, "hazards": hazards}


# --- Sites configuration -----------------------------------------------------------------------


def status_view(settings=None, at: datetime | None = None) -> dict:
    settings = settings or admin_config.settings()
    at = at or now()
    codes = list(incident_keywords(settings))
    reads = [
        row
        for row in db.session.scalars(db.select(RaMediacloudHazardRead))
        if row.hazard_code in codes
    ]
    today = at.date()
    return {
        "enabled": bool(settings.mediacloud_enabled) and configured(),
        "switched_on": bool(settings.mediacloud_enabled),
        # The server has a key (the collections are picked below).
        "configured": has_key(),
        "note": None if collections_of(settings) else NO_COLLECTION,
        "key_url": KEY_URL,
        "every_days": settings.mediacloud_every_days,
        "collections": picked_collections(settings),
        "history_start": HISTORY_START.isoformat(),
        "hazards": codes,
        "example_query": query(keywords_of(settings).get(codes[0], [])) if codes else None,
        "history": {
            "cities": len(all_cities()),
            "hazards": len(codes),
            "complete": sum(
                1 for row in reads if row.read_until and row.read_until >= today - timedelta(days=1)
            ),
            "read_until": _iso(
                min((row.read_until for row in reads if row.read_until), default=None)
            ),
            "due": len(due_hazards(at, settings)),
            "failing": sum(1 for row in reads if row.error),
            "stories": sum(row.stories or 0 for row in reads),
            "tagged": sum(row.tagged or 0 for row in reads),
            "held_from": _iso(min((row.held_from for row in reads if row.held_from), default=None)),
            "ran_at": _iso(settings.mediacloud_history_at),
            "wait_until": _iso(settings.mediacloud_wait_until),
            "error": settings.mediacloud_history_error,
        },
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


def set_settings(data, actor: User | None) -> dict:
    """On or off, how often each hazard is read again, and the collections searched (at least one
    while it is on). New collections read every hazard again from 2016."""
    chosen: dict[int, str | None] = {}
    for item in data.collections:
        chosen.setdefault(int(item.id), (item.name or "").strip()[:255] or None)
    if any(key <= 0 for key in chosen) or len(chosen) > MAX_COLLECTIONS:
        raise ValidationFailed(
            {"collections": f"Pick Media Cloud collections, at most {MAX_COLLECTIONS}."}
        )
    if data.enabled and not chosen:
        raise ValidationFailed({"collections": NO_COLLECTION})
    picked = [{"id": key, "name": name} for key, name in sorted(chosen.items())]
    row = admin_config.settings()
    before = status_view(row)
    if sorted(chosen) != sorted(collections_of(row)):
        for model in (RaMediacloudDaily, RaMediacloudStory, RaMediacloudHazardRead):
            db.session.execute(db.delete(model))
    row.mediacloud_enabled = data.enabled
    row.mediacloud_every_days = data.every_days
    row.mediacloud_collections = picked or None
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("switched_on", "every_days", "collections")
        if before[key] != after[key]
    }
    if changed:
        audit.record(
            "ra.mediacloud_settings_updated", actor, target=row, detail={"changed": changed}
        )
    db.session.commit()
    return after


def search_collections(term: str, feeder: Feeder | None = None) -> list[dict]:
    """Media Cloud's online news collections whose name has the term (its directory), e.g.
    "Indonesia": Indonesia - National, Indonesia - State & Local."""
    term = " ".join((term or "").split())[:100]
    if len(term) < 2:
        return []
    feeder = feeder or http_feeder(pause=0)
    base = (current_app.config.get("MEDIACLOUD_API_URL") or API_URL).rstrip("/")
    params = {"name": term, "platform": "online_news", "limit": "25"}
    data = _json(feeder(f"{base}/sources/collections/?{urllib.parse.urlencode(params)}"))
    rows = data.get("results") if isinstance(data.get("results"), list) else data.get("collections")
    found = []
    for row in rows or []:
        try:
            found.append(
                {
                    "id": int(row["id"]),
                    "name": " ".join(str(row.get("name") or "").split())[:255] or None,
                    "sources": row.get("source_count"),
                    "description": " ".join(
                        str(row.get("notes") or row.get("description") or "").split()
                    )[:300]
                    or None,
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def read_now() -> dict:
    """Read every hazard again over the next runs (from where each stopped)."""
    db.session.execute(
        db.update(RaMediacloudHazardRead).values(read_at=None, tried_at=None, error=None)
    )
    db.session.commit()
    return status_view()


def drop_hazard(code: str) -> None:
    """A hazard whose keywords changed is read again from 2016."""
    for model in (RaMediacloudDaily, RaMediacloudStory, RaMediacloudHazardRead):
        db.session.execute(db.delete(model).where(model.hazard_code == code))  # type: ignore[attr-defined]
