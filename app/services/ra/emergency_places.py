"""The hospitals, police stations and fire stations of Indonesia's cities, kept in one table
(ra_emergency_places) for the emergency contacts of an RA.

- **Geoapify's columns** (`src_name`, `src_address`, `src_phone`, `src_website`, the position and
  the times seen) are written only by BCM Tools' fetch: the live lookup of services/ra/nearby.py
  (every place it returns is kept) and the night read below.
- **The admin's columns** (`name`, `address`, `phone`, `notes`, `status`, who verified and
  when) are written by a BCM Administrator while reviewing an RA, or by the Sites admin (pulled
  back by services/ra/sites_places.py). On each place the edit with the newer `admin_updated_at`
  wins, in both apps. The shown value of a field is the admin's if set, else Geoapify's.
- **The night read** (`flask ra sync-emergency-places`, run by the scheduler loop with
  --if-due): per city (the 514 regencies and cities of regencies.csv, plus a building's city that
  matches none), Geoapify's boundary is asked once and kept, then every place inside it is read
  and upserted by `osm_ref`. Cities never read whose city has a building go first, then the
  other never read, then those older than the refresh days. A place missing from a full read of
  its city gets `missing_since`; nothing is ever deleted.
- **Credits.** One daily counter (WIB, ra_geoapify_usage) counts every Geoapify call, the live
  lookups too: 1 per geocoding call, 1 per 20 places returned. Live lookups are never held back
  by it. The night read (01:00 to 05:00 WIB) spends at most the night credits; a never-read city
  that just got a building is read at the next scheduler run at any hour, from the urgent
  credits. Neither may push the day past GEOAPIFY_DAILY_CREDITS. A 429 stops the run and the
  next waits (Retry-After, else 15 minutes); a refused key stops it and is kept as the error.
"""

from __future__ import annotations

import csv
import hashlib
import math
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaEmergencyPlace,
    RaEmergencyPlaceArea,
    RaGeoapifyUsage,
    RaLocation,
    User,
)
from ..admin import audit
from ..sanitize import clean_text
from ..scca.workdays import local, local_today
from . import admin_config, fetch, geoapify
from .crisis import distance_m
from .places import merged, reference, without_name

KINDS = ("hospital", "police", "fire_brigade")
STATUSES = ("hidden", "closed")
SOURCES = ("bcmtools", "sites")
REGENCIES = Path(__file__).with_name("regencies.csv")
PAGE_LIMIT = 500
MAX_PAGES = 20
# The most credits one page of PAGE_LIMIT places can cost.
PAGE_CREDITS = geoapify.credits_for(PAGE_LIMIT)
NIGHT_FROM, NIGHT_TO = 1, 5
# A city that couldn't be read is not tried again for this long; one Geoapify doesn't know,
# much longer (asking again gives the same answer).
RETRY_AFTER = timedelta(hours=6)
NO_BOUNDARY = "Geoapify has no boundary for this city."
NO_BOUNDARY_RETRY_AFTER = timedelta(days=7)
WAIT_AFTER_429 = 15 * 60
WAIT_AFTER_REFUSED = 60 * 60
# Geoapify answers 5 requests a second at most.
PAUSE_SECONDS = 0.25
RUN_SECONDS = 50 * 60
SECONDS_LIMIT = 30
ERROR_LIMIT = 500
FIELD_LIMITS = {"name": 255, "address": 20_000, "phone": 255, "notes": 5_000, "by": 255}
ADMIN_FIELDS = ("name", "address", "phone", "notes", "status")
PROVINCES = {
    "11": "Aceh",
    "12": "Sumatera Utara",
    "13": "Sumatera Barat",
    "14": "Riau",
    "15": "Jambi",
    "16": "Sumatera Selatan",
    "17": "Bengkulu",
    "18": "Lampung",
    "19": "Kepulauan Bangka Belitung",
    "21": "Kepulauan Riau",
    "31": "DKI Jakarta",
    "32": "Jawa Barat",
    "33": "Jawa Tengah",
    "34": "DI Yogyakarta",
    "35": "Jawa Timur",
    "36": "Banten",
    "51": "Bali",
    "52": "Nusa Tenggara Barat",
    "53": "Nusa Tenggara Timur",
    "61": "Kalimantan Barat",
    "62": "Kalimantan Tengah",
    "63": "Kalimantan Selatan",
    "64": "Kalimantan Timur",
    "65": "Kalimantan Utara",
    "71": "Sulawesi Utara",
    "72": "Sulawesi Tengah",
    "73": "Sulawesi Selatan",
    "74": "Sulawesi Tenggara",
    "75": "Gorontalo",
    "76": "Sulawesi Barat",
    "81": "Maluku",
    "82": "Maluku Utara",
    "91": "Papua",
    "92": "Papua Barat",
    "93": "Papua Selatan",
    "94": "Papua Tengah",
    "95": "Papua Pegunungan",
    "96": "Papua Barat Daya",
}


class OutOfCredits(Exception):
    """The credits a read may spend are used up."""


class NoBoundary(Exception):
    """Geoapify knows no boundary for the city: kept on it, and tried again much later."""


class Stop(Exception):
    """Geoapify asked to wait (429) or refused the key: the run ends and says why. `wait` is the
    seconds the next run holds back."""

    def __init__(self, reason: str, wait: int):
        super().__init__(reason)
        self.wait = wait


@dataclass
class RunResult:
    mode: str = "night"
    areas: int = 0
    places: int = 0
    credits: int = 0
    errors: list[str] = field(default_factory=list)
    stopped: str | None = None


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat(timespec='seconds')}Z" if moment else None


def has_key() -> bool:
    return bool(current_app.config.get("GEOAPIFY_API_KEY"))


def in_night_window(at: datetime) -> bool:
    return NIGHT_FROM <= local(at).hour < NIGHT_TO


# --- the cities ---------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _regencies() -> tuple[dict[str, Any], ...]:
    """The 514 regencies and cities of regencies.csv: code, province code and name."""
    with REGENCIES.open(encoding="utf-8") as handle:
        rows = csv.DictReader(line for line in handle if not line.startswith("#"))
        return tuple(
            {"code": row["code"], "province": row["province_code"], "name": row["name"].strip()}
            for row in rows
        )


def _words(name: str | None) -> str:
    """A city name compared however it is written: "KOTA ADM. JAKARTA SELATAN", "Kota
    Jakarta Selatan" and "Kota Administrasi Jakarta Selatan" are one."""
    text = re.sub(r"[^\w\s]", " ", (name or "").casefold())
    words = [{"kab": "kabupaten", "adm": "administrasi"}.get(word, word) for word in text.split()]
    return " ".join(word for word in words if word != "administrasi")


def _bare(words: str) -> str:
    return re.sub(r"^(kota|kabupaten)\s+", "", words)


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, dict], dict[str, list[dict]], dict[str, dict]]:
    by_code: dict[str, dict] = {}
    bare: dict[str, list[dict]] = {}
    by_name: dict[str, dict] = {}
    for row in _regencies():
        by_code[row["code"]] = row
        words = _words(row["name"])
        by_name[words] = row
        bare.setdefault(_bare(words), []).append(row)
    return by_name, bare, by_code


def _regency_for(city: str | None, regency_code: str | None) -> dict | None:
    by_name, bare, by_code = _index()
    if regency_code and regency_code in by_code:
        return by_code[regency_code]
    words = _words(city)
    if not words:
        return None
    if words in by_name:
        return by_name[words]
    found = bare.get(_bare(words))
    if not found:
        return None
    # "Bogor" is both a city and a regency: a building is far likelier in the city.
    return next((row for row in found if row["name"].startswith("Kota")), found[0])


def _custom_key(province: str | None, city: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", f"{province or ''} {city}".casefold()).strip("-")[:40]
    digest = hashlib.sha1(  # noqa: S324 (a short name for a row, not a secret)
        f"{(province or '').casefold()}|{_words(city)}".encode(), usedforsecurity=False
    ).hexdigest()[:10]
    return f"city:{slug}:{digest}"


def _make_area(key: str, province: str, city: str) -> RaEmergencyPlaceArea:
    area = RaEmergencyPlaceArea(key=key, province=province[:255], city=city[:255])
    db.session.add(area)
    return area


def area_for(
    province: str | None,
    city: str | None,
    regency_code: str | None = None,
    *,
    create_custom: bool = True,
) -> RaEmergencyPlaceArea | None:
    """The area of a city as a building or a form writes it: its regency or city of
    regencies.csv (by code, else by name), else one of its own, made now when `create_custom`
    (a building's city; a form's typed text doesn't make one). None without a city."""
    city = " ".join((city or "").split())
    if not city:
        return None
    regency = _regency_for(city, regency_code)
    if regency is not None:
        key, where, name = regency["code"], PROVINCES.get(regency["province"], ""), regency["name"]
    else:
        key, where, name = _custom_key(province, city), " ".join((province or "").split()), city
    area = db.session.scalar(db.select(RaEmergencyPlaceArea).filter_by(key=key))
    if area is None and (regency is not None or create_custom):
        area = _make_area(key, where, name)
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            area = db.session.scalar(db.select(RaEmergencyPlaceArea).filter_by(key=key))
    return area


def ensure_areas() -> int:
    """The 514 regencies and cities, and the city of every building not deleted that matches
    none: one area each. Safe to run again. Returns how many areas there are."""
    have = set(db.session.scalars(db.select(RaEmergencyPlaceArea.key)))
    for row in _regencies():
        if row["code"] not in have:
            _make_area(row["code"], PROVINCES.get(row["province"], ""), row["name"])
    db.session.flush()
    for province, city, code in db.session.execute(
        db.select(RaLocation.province, RaLocation.city, RaLocation.regency_code)
        .where(RaLocation.deleted_at.is_(None), RaLocation.city.is_not(None))
        .distinct()
    ):
        area_for(province, city, code)
    db.session.commit()
    return db.session.scalar(db.select(db.func.count(RaEmergencyPlaceArea.id))) or 0


def building_area_ids() -> set[int]:
    """The areas that have a building (any approval status, not deleted)."""
    found: set[int] = set()
    for province, city, code in db.session.execute(
        db.select(RaLocation.province, RaLocation.city, RaLocation.regency_code)
        .where(RaLocation.deleted_at.is_(None), RaLocation.city.is_not(None))
        .distinct()
    ):
        area = area_for(province, city, code)
        if area is not None:
            found.add(area.id)
    return found


def geocode_text(area: RaEmergencyPlaceArea) -> str:
    city = " ".join(word for word in area.city.split() if word.casefold() != "administrasi")
    return f"{city}, {area.province}"


# --- what is shown ------------------------------------------------------------------------------


def shown(row: RaEmergencyPlace) -> dict[str, str]:
    """The name, address and phone of a place: the admin's value if set, else Geoapify's."""
    return {
        "name": row.name or row.src_name or "",
        "address": row.address or row.src_address or "",
        "phone": row.phone or row.src_phone or "",
    }


def is_complete(row: RaEmergencyPlace) -> bool:
    """The shown name, phone and address are all present: what the pickers, the review and the
    export count as a complete place."""
    return all(shown(row).values())


def is_listed(row: RaEmergencyPlace) -> bool:
    """A place the pickers offer: not hidden and not closed."""
    return row.status not in STATUSES


def view(row: RaEmergencyPlace) -> dict:
    """A place for the review and the building form: the shown values and what they come from."""
    area = row.area
    return {
        "id": row.id,
        "osm_ref": row.osm_ref,
        "category": row.category,
        "province": area.province if area else None,
        "city": area.city if area else None,
        **shown(row),
        "complete": is_complete(row),
        "latitude": row.latitude,
        "longitude": row.longitude,
        "source": {
            "name": row.src_name,
            "address": row.src_address,
            "phone": row.src_phone,
            "website": row.src_website,
        },
        "notes": row.notes,
        "status": row.status,
        "verified_by_name": row.verified_by_name,
        "verified_at": _iso(row.verified_at),
        "admin_updated_at": _iso(row.admin_updated_at),
        "admin_source": row.admin_source,
        "missing_since": _iso(row.missing_since),
        "url": f"https://www.openstreetmap.org/{row.osm_ref[4:]}"
        if row.osm_ref.startswith("osm:")
        else None,
    }


# --- the day's credits --------------------------------------------------------------------------


def _usage(day: date | None = None) -> RaGeoapifyUsage | None:
    # Today by the module's clock (`now`), as everything else here, so a fixed clock counts on
    # its own day.
    return db.session.get(RaGeoapifyUsage, day or local_today(now()))


def credits_today() -> int:
    row = _usage()
    return row.credits if row else 0


def spend(credits: int, bucket: str | None = None) -> None:
    """Count credits Geoapify charged against today. `bucket` is "night" or "urgent" for a
    background read (it may spend its own credits at most), None for a live lookup."""
    if credits <= 0:
        return
    day = local_today(now())
    values: dict[str, Any] = {"credits": RaGeoapifyUsage.credits + credits}
    if bucket in ("night", "urgent"):
        values[bucket] = getattr(RaGeoapifyUsage, bucket) + credits
    for _ in range(2):
        counted = db.session.execute(  # type: ignore[attr-defined]  # UPDATE rowcount
            db.update(RaGeoapifyUsage).where(RaGeoapifyUsage.day == day).values(**values)
        ).rowcount
        if not counted:
            db.session.add(
                RaGeoapifyUsage(
                    day=day,
                    credits=credits,
                    night=credits if bucket == "night" else 0,
                    urgent=credits if bucket == "urgent" else 0,
                )
            )
        try:
            db.session.commit()
            return
        except IntegrityError:
            # Someone else started the day's row first.
            db.session.rollback()


def remaining(bucket: str, settings=None) -> int:
    """The credits a background read may still spend today: what is left of its own credits and
    of the day's, whichever is less."""
    settings = settings or admin_config.settings()
    usage = _usage()
    spent_total = usage.credits if usage else 0
    spent_here = (getattr(usage, bucket) if usage else 0) or 0
    night = bucket == "night"
    own = settings.emergency_night_credits if night else settings.emergency_urgent_credits
    day = current_app.config["GEOAPIFY_DAILY_CREDITS"]
    return max(0, min(own - spent_here, day - spent_total))


# --- keeping places -----------------------------------------------------------------------------


def upsert(
    items: list[dict],
    area: RaEmergencyPlaceArea | None,
    at: datetime,
    *,
    precise: bool = False,
    merge: bool = True,
) -> list[RaEmergencyPlace]:
    """Keep the places as Geoapify's columns only, by `osm_ref`: never the admin's. Seen again,
    a place is no longer missing. `precise`: the area is the boundary the places were read
    inside, so it is the place's area; else a place keeps the area it has. `merge`: records of
    one place a few metres apart are one (the live lookup keeps every record and merges when it
    answers, so the contact can remember both references). Commits nothing."""
    if merge:
        items = merged(items)
    refs = [reference(item) for item in items]
    found: dict[str, RaEmergencyPlace] = {}
    for start in range(0, len(refs), 400):
        found.update(
            {
                row.osm_ref: row
                for row in db.session.scalars(
                    db.select(RaEmergencyPlace).where(
                        RaEmergencyPlace.osm_ref.in_(refs[start : start + 400])
                    )
                )
            }
        )
    kept: list[RaEmergencyPlace] = []
    for item, ref in zip(items, refs, strict=True):
        row = found.get(ref)
        address = without_name(item.get("address") or "", item["name"])
        values = {
            "category": item["kind"],
            "geoapify_place_id": item.get("place_id"),
            "src_name": item["name"][:255],
            "src_address": address or None,
            "src_phone": (item.get("phone") or "")[:255] or None,
            "src_website": (item.get("website") or "")[:500] or None,
            "latitude": round(item["latitude"], 6),
            "longitude": round(item["longitude"], 6),
        }
        if row is None:
            row = RaEmergencyPlace(osm_ref=ref, first_seen_at=at, updated_at=at, **values)
            db.session.add(row)
            found[ref] = row
        else:
            changed = row.missing_since is not None
            for name, value in values.items():
                if getattr(row, name) != value:
                    setattr(row, name, value)
                    changed = True
            if changed:
                row.updated_at = at
        row.last_seen_at = at
        row.missing_since = None
        if area is not None and (precise or row.area_id is None):
            row.area = area
        kept.append(row)
    return kept


def remember(
    places: list[dict], province: str | None, city: str | None, regency_code: str | None = None
) -> None:
    """Keep what a live lookup returned, in the area of the form's city. A failure to keep is
    logged: the lookup's answer never depends on it."""
    if not places:
        return
    try:
        area = area_for(province, city, regency_code, create_custom=False)
        upsert(places, area, now(), merge=False)
        db.session.commit()
    except Exception:  # noqa: BLE001 (the lookup still answers)
        db.session.rollback()
        current_app.logger.exception("Emergency places: a live lookup's places weren't kept")


# --- reading a city -----------------------------------------------------------------------------


def _seconds(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise fetch.Failed("the read took too long")
    return min(float(current_app.config.get("GEOAPIFY_TIMEOUT_SECONDS", 15)), left, SECONDS_LIMIT)


def _guard(error: fetch.Failed) -> None:
    """Stop the whole run on a 429 or a refused key: asking again, in this run, hides it."""
    if isinstance(error, fetch.Refused):
        raise Stop(f"Geoapify refused the key ({error}).", WAIT_AFTER_REFUSED)
    if str(error) == "HTTP 429":
        raise Stop(f"Geoapify asked to wait ({error}).", error.wait or WAIT_AFTER_429) from error


def read_area(
    area: RaEmergencyPlaceArea, at: datetime, bucket: str, deadline: float, settings=None
) -> int:
    """Read every place of one city and keep them, saved when it is done. Returns the places
    read. Raises OutOfCredits, NoBoundary, Stop or fetch.Failed; the credits spent are counted
    either way."""
    settings = settings or admin_config.settings()
    used = 0

    def pay(credits: int) -> None:
        nonlocal used
        used += credits
        spend(credits, bucket)

    try:
        if not (area.geoapify_place_id or area.bbox):
            if remaining(bucket, settings) < 1:
                raise OutOfCredits
            found = geoapify.geocode(geocode_text(area), _seconds(deadline))
            pay(1)
            if found is None:
                area.error, area.tried_at, area.credits = NO_BOUNDARY, at, used
                db.session.commit()
                raise NoBoundary
            area.geoapify_place_id, area.bbox = found["place_id"], found["bbox"]
            db.session.commit()
            time.sleep(PAUSE_SECONDS)
        boundary = {"place_id": area.geoapify_place_id, "bbox": area.bbox}
        items: list[dict] = []
        offset = 0
        for _ in range(MAX_PAGES):
            if remaining(bucket, settings) < PAGE_CREDITS:
                raise OutOfCredits
            page, count = geoapify.city_page(boundary, offset, PAGE_LIMIT, _seconds(deadline))
            pay(geoapify.credits_for(count))
            items += page
            if count < PAGE_LIMIT:
                break
            offset += PAGE_LIMIT
            time.sleep(PAUSE_SECONDS)
        else:
            raise fetch.Failed(f"more than {MAX_PAGES} pages")
    except fetch.Failed as error:
        # A 429 or a refused key is not this city's fault: the run ends, the city stays as it was.
        _guard(error)
        area.tried_at, area.error, area.credits = at, _reason(error), used
        db.session.commit()
        raise
    except OutOfCredits:
        area.credits = used
        db.session.commit()
        raise
    rows = upsert(items, area, at, precise=bool(area.geoapify_place_id))
    db.session.flush()
    for row in db.session.scalars(
        db.select(RaEmergencyPlace).where(
            RaEmergencyPlace.area_id == area.id,
            RaEmergencyPlace.missing_since.is_(None),
            db.or_(RaEmergencyPlace.last_seen_at.is_(None), RaEmergencyPlace.last_seen_at < at),
        )
    ):
        row.missing_since, row.updated_at = at, at
    area.read_at = area.tried_at = at
    area.error, area.places, area.credits, area.due = None, len(rows), used, False
    db.session.commit()
    return len(rows)


def _reason(error: fetch.Failed) -> str:
    return f"Geoapify couldn't be read: {error}."[:ERROR_LIMIT]


# --- the order, the windows and the run ---------------------------------------------------------


def _retry_ok(area: RaEmergencyPlaceArea, at: datetime) -> bool:
    if not area.error or area.tried_at is None:
        return True
    wait = NO_BOUNDARY_RETRY_AFTER if area.error == NO_BOUNDARY else RETRY_AFTER
    return at - area.tried_at >= wait


def queue(
    at: datetime, *, urgent_only: bool = False, key: str | None = None, settings=None
) -> list[RaEmergencyPlaceArea]:
    """The cities to read, in order: never read with a building, other never read, then those
    due or older than the refresh days (oldest first). A city that failed waits a while."""
    settings = settings or admin_config.settings()
    stale = at - timedelta(days=settings.emergency_refresh_days)
    built = building_area_ids()
    ranked: list[tuple[int, datetime, int, RaEmergencyPlaceArea]] = []
    for area in db.session.scalars(db.select(RaEmergencyPlaceArea)):
        if key and area.key != key:
            continue
        if area.read_at is None:
            rank = 0 if area.id in built else 1
        elif area.due or area.read_at < stale:
            rank = 2
        else:
            continue
        if (urgent_only and rank != 0) or not _retry_ok(area, at):
            continue
        ranked.append((rank, area.read_at or datetime.min, area.id, area))
    ranked.sort(key=lambda item: item[:3])
    return [item[3] for item in ranked]


def configured() -> bool:
    return has_key()


def run(
    at: datetime | None = None,
    *,
    mode: str = "night",
    key: str | None = None,
    limit: int | None = None,
    everything: bool = False,
) -> RunResult:
    """Read the cities now, in order, until the credits of `mode` ("night" or "urgent") or the
    cities run out. `everything` marks every city due first; `key` reads that one city only."""
    at = at or now()
    settings = admin_config.settings()
    result = RunResult(mode=mode)
    if not configured():
        result.errors.append("Set GEOAPIFY_API_KEY first.")
        return result
    if settings.emergency_wait_until and at < settings.emergency_wait_until:
        result.stopped = f"waiting until {_iso(settings.emergency_wait_until)}"
        return result
    ensure_areas()
    if everything:
        db.session.execute(db.update(RaEmergencyPlaceArea).values(due=True))
        db.session.commit()
    bucket = "urgent" if mode == "urgent" else "night"
    pending = queue(at, urgent_only=mode == "urgent", key=key, settings=settings)
    if limit is not None:
        pending = pending[:limit]
    settings.emergency_tried_at = at
    db.session.commit()
    deadline = time.monotonic() + RUN_SECONDS
    try:
        for area in pending:
            try:
                result.places += read_area(area, at, bucket, deadline, settings)
            except fetch.Failed as error:
                result.errors.append(f"{area.city}: {_reason(error)}")
                result.credits += area.credits
                time.sleep(PAUSE_SECONDS)
                continue
            except NoBoundary:
                result.errors.append(f"{area.city}: {NO_BOUNDARY}")
                result.credits += area.credits
                time.sleep(PAUSE_SECONDS)
                continue
            except OutOfCredits:
                result.stopped = "the credits of this read are used up"
                result.credits += area.credits
                break
            result.areas += 1
            result.credits += area.credits
            if time.monotonic() > deadline:
                result.stopped = "the run took too long"
                break
            time.sleep(PAUSE_SECONDS)
    except Stop as error:
        result.stopped = str(error)
        result.errors.append(str(error))
        settings = admin_config.settings()
        settings.emergency_wait_until = at + timedelta(seconds=error.wait)
    settings = admin_config.settings()
    if result.areas:
        settings.emergency_read_at = at
    settings.emergency_error = "\n".join(result.errors)[:ERROR_LIMIT] or None
    db.session.commit()
    if result.errors:
        current_app.logger.warning("Emergency places: %s", result.errors[0])
    return result


def run_if_due(at: datetime | None = None, scheduled: bool | None = None) -> RunResult | None:
    """The scheduled read (EMERGENCY_PLACES_SCHEDULED, off in tests): in the night window, every
    city in order from the night credits; at any other hour, only a never-read city that has a
    building, from the urgent credits. Nothing due (or no credits left, or the night read
    switched off): None."""
    at = at or now()
    on = (
        current_app.config.get("EMERGENCY_PLACES_SCHEDULED", True)
        if scheduled is None
        else scheduled
    )
    if not on or not configured():
        return None
    settings = admin_config.settings()
    if not settings.emergency_night_enabled:
        return None
    if settings.emergency_wait_until and at < settings.emergency_wait_until:
        return None
    mode = "night" if in_night_window(at) else "urgent"
    if remaining(mode, settings) < 1:
        return None
    ensure_areas()
    if not queue(at, urgent_only=mode == "urgent", settings=settings):
        return None
    return run(at, mode=mode)


def summary(result: RunResult) -> str:
    text = (
        f"Emergency places ({result.mode}): {result.areas} cities read, {result.places} places, "
        f"{result.credits} credits"
    )
    if result.stopped:
        text += f"; stopped: {result.stopped}"
    if result.errors:
        text += f"; {len(result.errors)} errors, the first: {result.errors[0]}"
    return f"{text}."


# --- RA configuration > Nearby emergency places -------------------------------------------------


def status_view(settings=None) -> dict:
    settings = settings or admin_config.settings()
    total = db.session.scalar(db.select(db.func.count(RaEmergencyPlaceArea.id))) or 0
    read = (
        db.session.scalar(
            db.select(db.func.count(RaEmergencyPlaceArea.id)).where(
                RaEmergencyPlaceArea.read_at.is_not(None)
            )
        )
        or 0
    )
    return {
        "night_enabled": bool(settings.emergency_night_enabled),
        "night_credits": settings.emergency_night_credits,
        "urgent_credits": settings.emergency_urgent_credits,
        "refresh_days": settings.emergency_refresh_days,
        "daily_credits": current_app.config["GEOAPIFY_DAILY_CREDITS"],
        "credits_today": credits_today(),
        "areas": total,
        "areas_read": read,
        "places": db.session.scalar(db.select(db.func.count(RaEmergencyPlace.id))) or 0,
        "read_at": _iso(settings.emergency_read_at),
        "tried_at": _iso(settings.emergency_tried_at),
        "waiting_until": _iso(
            settings.emergency_wait_until
            if settings.emergency_wait_until and settings.emergency_wait_until > now()
            else None
        ),
        "error": settings.emergency_error,
    }


def set_read_settings(data, row) -> None:
    """Take the night read's settings of a body that sends them (an older frontend doesn't)."""
    for name in ("night_enabled", "night_credits", "urgent_credits", "refresh_days"):
        value = getattr(data, name, None)
        if value is not None:
            setattr(row, f"emergency_{name}", value)


def read_now(actor: User | None) -> dict:
    """Mark every city due: the night read, or the next scheduler run, reads them in order."""
    areas = ensure_areas()
    db.session.execute(db.update(RaEmergencyPlaceArea).values(due=True))
    settings = admin_config.settings()
    settings.emergency_wait_until = None
    audit.record(
        "ra.emergency_places_read_requested", actor, target=settings, detail={"areas": areas}
    )
    db.session.commit()
    return status_view(settings)


# --- a BCM Administrator's edit -----------------------------------------------------------------


def _text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return clean_text(value)[:limit].strip() or None


def clean_phone(value: object) -> str | None:
    """A phone as the contacts keep it: one line of free text, with a digit in it."""
    text = _text(value, FIELD_LIMITS["phone"])
    text = " ".join(text.split()) if text else None
    if text and not any(character.isdigit() for character in text):
        raise ValidationFailed({"phone": "Give a phone number, e.g. 0813 1226 2739."})
    return text


def get_place(place_id: int) -> RaEmergencyPlace | None:
    return db.session.get(RaEmergencyPlace, place_id)


def by_refs(refs: list[str]) -> list[RaEmergencyPlace]:
    return list(
        db.session.scalars(db.select(RaEmergencyPlace).where(RaEmergencyPlace.osm_ref.in_(refs)))
    )


def _audit_values(row: RaEmergencyPlace) -> dict:
    return {name: getattr(row, name) for name in ADMIN_FIELDS}


def update_place(
    row: RaEmergencyPlace, data, actor: User | None, at: datetime | None = None
) -> dict:
    """A BCM Administrator corrects a place: the fields sent are written as the admin's columns,
    with who and when; audited with before and after. It changes the place only: the RA and a
    building's contacts stay as they are. Nothing changed, nothing written."""
    at = at or now()
    sent = data.model_fields_set
    changes: dict[str, Any] = {}
    if "name" in sent:
        changes["name"] = _text(data.name, FIELD_LIMITS["name"])
    if "address" in sent:
        changes["address"] = _text(data.address, FIELD_LIMITS["address"])
    if "phone" in sent:
        changes["phone"] = clean_phone(data.phone)
    if "notes" in sent:
        changes["notes"] = _text(data.notes, FIELD_LIMITS["notes"])
    if "status" in sent:
        changes["status"] = data.status
    before = _audit_values(row)
    changed = {name: value for name, value in changes.items() if before[name] != value}
    if not changed:
        return view(row)
    for name, value in changed.items():
        setattr(row, name, value)
    who = (actor.name or actor.email or "") if actor else ""
    row.verified_by_name = who[: FIELD_LIMITS["by"]] or None
    row.verified_at = row.admin_updated_at = row.updated_at = at
    row.admin_source = "bcmtools"
    audit.record(
        "ra.emergency_place_updated",
        actor,
        target=row,
        detail={
            "osm_ref": row.osm_ref,
            "before": {name: before[name] for name in changed},
            "after": changed,
        },
    )
    db.session.commit()
    return view(row)


# --- what the Sites app pulls -------------------------------------------------------------------

EXPORT_FIELDS = (
    "id",
    "osm_ref",
    "category",
    "src_name",
    "src_address",
    "src_phone",
    "src_website",
    "latitude",
    "longitude",
    "first_seen_at",
    "last_seen_at",
    "missing_since",
    "name",
    "address",
    "phone",
    "notes",
    "status",
    "verified_by_name",
    "verified_at",
    "admin_updated_at",
    "admin_source",
    "updated_at",
)
EXPORT_PAGE = 1000


def export_place(row: RaEmergencyPlace) -> dict:
    area = row.area
    item: dict[str, Any] = {}
    for name in EXPORT_FIELDS:
        value = getattr(row, name)
        item[name] = _iso(value) if isinstance(value, datetime) else value
        if name == "category":
            item["province"] = area.province if area else None
            item["city"] = area.city if area else None
    return item


def export(
    updated_since: datetime | None = None, cursor: int = 0, limit: int = EXPORT_PAGE
) -> dict:
    """The places changed since `updated_since` (all without it), by id from `cursor`, one page
    at a time: `next_cursor` is the id to ask from next, null on the last page."""
    query = db.select(RaEmergencyPlace).where(RaEmergencyPlace.id > cursor)
    if updated_since is not None:
        query = query.where(RaEmergencyPlace.updated_at >= updated_since)
    rows = list(db.session.scalars(query.order_by(RaEmergencyPlace.id).limit(limit + 1)).unique())
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "format": 1,
        "generated_at": _iso(now()),
        "places": [export_place(row) for row in rows],
        "next_cursor": rows[-1].id if more and rows else None,
    }


# --- the pickers --------------------------------------------------------------------------------


def within(
    latitude: float, longitude: float, radius_m: float, category: str
) -> list[tuple[float, RaEmergencyPlace]]:
    """The listed places of a category within the radius of a pin, as (metres, place), nearest
    first. A box around the pin narrows the rows read; the distance is then exact."""
    span = radius_m / 111_000
    wide = span / max(0.2, abs(math.cos(math.radians(latitude))))
    rows = db.session.scalars(
        db.select(RaEmergencyPlace).where(
            RaEmergencyPlace.category == category,
            RaEmergencyPlace.latitude.between(latitude - span, latitude + span),
            RaEmergencyPlace.longitude.between(longitude - wide, longitude + wide),
        )
    )
    found = []
    for row in rows:
        if not is_listed(row) or row.latitude is None or row.longitude is None:
            continue
        metres = distance_m(latitude, longitude, float(row.latitude), float(row.longitude))
        if metres <= radius_m:
            found.append((metres, row))
    found.sort(key=lambda pair: (pair[0], shown(pair[1])["name"]))
    return found


def in_area(area: RaEmergencyPlaceArea, category: str) -> list[RaEmergencyPlace]:
    """The listed places of a category in a city, by name."""
    rows = db.session.scalars(
        db.select(RaEmergencyPlace).where(
            RaEmergencyPlace.area_id == area.id, RaEmergencyPlace.category == category
        )
    )
    return sorted(
        (row for row in rows if is_listed(row)), key=lambda row: shown(row)["name"].casefold()
    )
