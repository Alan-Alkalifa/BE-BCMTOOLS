"""The nearest hospitals, police stations and fire stations of a building, from OpenStreetMap,
as starting data for its emergency contacts (Section B of the LRP). The user checks each one
before saving: nothing here changes a building.

Source: OpenStreetMap through the Overpass API (OVERPASS_URL), one query for the three kinds
around the building's pin: `nwr` elements tagged `amenity=hospital`, `amenity=police` or
`amenity=fire_station`. Data © OpenStreetMap contributors, ODbL
(https://www.openstreetmap.org/copyright), credited wherever it shows.

The public server is shared, so it is asked as little as possible: an answer is kept 7 days per
position (the pin rounded to 4 decimals, about 11 m) and radius, in the database; no more than
OVERPASS_DAILY_LIMIT calls a day (WIB), after which only the cache answers; and every call says
who asks (OVERPASS_USER_AGENT). A failed call is a clear message and never blocks saving a
building. Switched on or off, with the radius and how many places per kind, in Administration >
Sites configuration.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.request import Request, urlopen

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import RaNearbyCache, RaNearbyUsage, User
from ..admin import audit
from ..sanitize import clean_text
from ..scca.workdays import local_today
from . import admin_config, fetch
from .crisis import distance_m

# The contact kinds and the OpenStreetMap amenity each is.
KINDS = {"hospital": "hospital", "police": "police", "fire_brigade": "fire_station"}
KEEP = timedelta(days=7)
ATTRIBUTION = {
    "text": "Places from OpenStreetMap",
    "licence": "© OpenStreetMap contributors",
    "url": "https://www.openstreetmap.org/copyright",
}
UNREACHABLE = "OpenStreetMap can't be reached right now."
LIMIT_REACHED = "Nearby places can't be looked up again today."
MAX_BYTES = 10 * 1024 * 1024
# The tags a place's name and phone are taken from, the first one present.
NAME_TAGS = ("name", "name:id", "official_name")
PHONE_TAGS = ("phone", "contact:phone", "emergency:phone")


class Unavailable(Exception):
    """Overpass didn't answer (timeout, 429 or an error)."""


class LimitReached(Exception):
    """Today's calls are used up and nothing is cached for the position."""


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat(timespec='seconds')}Z" if moment else None


# --- settings (Sites configuration) ------------------------------------------------------------


def settings_view(row=None) -> dict:
    row = row or admin_config.settings()
    used = db.session.get(RaNearbyUsage, local_today())
    return {
        "enabled": bool(row.nearby_enabled),
        "radius_km": float(row.nearby_radius_km),
        "per_kind": row.nearby_per_kind,
        "daily_limit": current_app.config["OVERPASS_DAILY_LIMIT"],
        "calls_today": used.calls if used else 0,
        "source": ATTRIBUTION["text"],
        "source_url": ATTRIBUTION["url"],
    }


def set_settings(data, actor: User | None) -> dict:
    """On or off, the radius around a building and the places given per kind."""
    row = admin_config.settings()
    before = settings_view(row)
    row.nearby_enabled = data.enabled
    row.nearby_radius_km = Decimal(str(round(data.radius_km, 1)))
    row.nearby_per_kind = data.per_kind
    row.updated_by = actor
    db.session.flush()
    after = settings_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "radius_km", "per_kind")
        if before[key] != after[key]
    }
    if changed:
        audit.record(
            "ra.nearby_emergency_settings_updated", actor, target=row, detail={"changed": changed}
        )
    db.session.commit()
    return after


# --- Overpass ----------------------------------------------------------------------------------


def query_for(latitude: float, longitude: float, radius_m: int) -> str:
    """One Overpass QL query for the three kinds around a position."""
    around = f"(around:{radius_m},{latitude:.4f},{longitude:.4f})"
    parts = "".join(f'nwr["amenity"="{amenity}"]{around};' for amenity in KINDS.values())
    return f"[out:json][timeout:25];({parts});out center tags;"


def _ask(query: str) -> list[dict]:
    url = current_app.config["OVERPASS_URL"]
    if not url.startswith("https://"):
        raise ValueError("OVERPASS_URL must be an https:// address.")
    request = Request(  # noqa: S310 (https only, checked above)
        url,
        data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
        headers={
            "User-Agent": current_app.config["OVERPASS_USER_AGENT"],
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        seconds = current_app.config["OVERPASS_TIMEOUT_SECONDS"]
        body = fetch.read(urlopen, request, seconds, MAX_BYTES)
        if len(body) > MAX_BYTES:
            raise Unavailable("the answer is too large")
        answer = json.loads(body)
        elements = answer["elements"]
    except urllib.error.HTTPError as error:
        raise Unavailable(f"HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise Unavailable(str(getattr(error, "reason", error))) from error
    except (ValueError, KeyError, TypeError) as error:
        raise Unavailable("the answer is not the expected JSON") from error
    # A query that ran out of time or memory answers 200 with a remark and part of the places.
    remark = str(answer.get("remark") or "")
    if "runtime error" in remark.lower():
        raise Unavailable(remark[:200])
    if not isinstance(elements, list):
        raise Unavailable("the answer is not the expected JSON")
    return elements


def _tag(tags: dict, *names: str, limit: int = 255) -> str:
    for name in names:
        value = tags.get(name)
        if isinstance(value, str) and (text := " ".join(clean_text(value).split())):
            return text[:limit]
    return ""


def _address(tags: dict) -> str:
    """ "Jl. Sehat 1, Gunung, Jakarta Selatan 12120" from the addr:* tags present."""
    street = " ".join(filter(None, (_tag(tags, "addr:street"), _tag(tags, "addr:housenumber"))))
    district = _tag(tags, "addr:subdistrict", "addr:district")
    city = " ".join(filter(None, (_tag(tags, "addr:city"), _tag(tags, "addr:postcode"))))
    return ", ".join(filter(None, (street, district, city)))


def parse(elements: list) -> list[dict]:
    """The places of an Overpass answer that have a name and a position. A phone or address
    OpenStreetMap doesn't have stays empty."""
    kinds = {amenity: kind for kind, amenity in KINDS.items()}
    places = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags") or {}
        kind = kinds.get(tags.get("amenity"))
        name = _tag(tags, *NAME_TAGS)
        # A node has its own position; a way or relation the centre asked for.
        position = element if "lat" in element else element.get("center") or {}
        latitude, longitude = position.get("lat"), position.get("lon")
        osm_type, osm_id = element.get("type"), element.get("id")
        if (
            kind is None
            or not name
            or osm_type not in ("node", "way", "relation")
            or not isinstance(osm_id, int)
            or not isinstance(latitude, (int, float))
            or not isinstance(longitude, (int, float))
        ):
            continue
        places.append(
            {
                "kind": kind,
                "name": name,
                "phone": _tag(tags, *PHONE_TAGS),
                "address": _address(tags),
                "latitude": float(latitude),
                "longitude": float(longitude),
                "osm_type": osm_type,
                "osm_id": osm_id,
            }
        )
    return places


def _take_call() -> bool:
    """Count one call against today's limit; False when the limit is used up."""
    day = local_today()
    limit = current_app.config["OVERPASS_DAILY_LIMIT"]
    for _ in range(2):
        row = db.session.get(RaNearbyUsage, day, with_for_update=True)
        if row is None:
            row = RaNearbyUsage(day=day, calls=0)
            db.session.add(row)
        if row.calls >= limit:
            db.session.rollback()
            return False
        row.calls += 1
        try:
            db.session.commit()
        except IntegrityError:
            # Someone else started the day's row first.
            db.session.rollback()
            continue
        return True
    return False


def _places(latitude: float, longitude: float, radius_m: int) -> tuple[list, datetime, bool]:
    """The places around a position: (places, when read, from the cache)."""
    position = f"{latitude:.4f},{longitude:.4f},{radius_m}"
    row = db.session.get(RaNearbyCache, position)
    if row is not None and now() - row.fetched_at < KEEP:
        return row.places, row.fetched_at, True
    kept = (row.places, row.fetched_at) if row is not None else None
    if not _take_call():
        if kept:
            return kept[0], kept[1], True
        raise LimitReached(LIMIT_REACHED)
    try:
        places = parse(_ask(query_for(latitude, longitude, radius_m)))
    except Unavailable as error:
        current_app.logger.warning("Overpass not read: %s", error)
        raise Unavailable(UNREACHABLE) from error
    at = now()
    db.session.merge(RaNearbyCache(position=position, places=places, fetched_at=at))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    return places, at, False


def nearby(latitude: float, longitude: float) -> dict:
    """The nearest places of each kind within the radius of a position, nearest first, with
    their distance in km. Switched off: no places and `enabled` false (nothing is asked)."""
    settings = admin_config.settings()
    radius_km = float(settings.nearby_radius_km)
    out: dict[str, Any] = {
        "enabled": bool(settings.nearby_enabled),
        "radius_km": radius_km,
        "per_kind": settings.nearby_per_kind,
        "fetched_at": None,
        "cached": False,
        "kinds": {kind: [] for kind in KINDS},
        "attribution": ATTRIBUTION,
    }
    if not settings.nearby_enabled:
        return out
    per_kind = settings.nearby_per_kind
    places, fetched_at, cached = _places(latitude, longitude, round(radius_km * 1000))
    out["fetched_at"], out["cached"] = _iso(fetched_at), cached
    measured = sorted(
        (
            (distance_m(latitude, longitude, place["latitude"], place["longitude"]), place)
            for place in places
        ),
        key=lambda pair: (pair[0], pair[1]["name"]),
    )
    for metres, place in measured:
        found = out["kinds"].get(place["kind"])
        # Overpass also gives an area that only reaches into the radius: its centre is outside.
        if found is None or len(found) >= per_kind or metres > radius_km * 1000:
            continue
        ref = f"{place['osm_type']}/{place['osm_id']}"
        found.append(
            {
                **{key: value for key, value in place.items() if key != "kind"},
                "distance_km": round(metres / 1000, 1),
                "osm_ref": ref,
                "url": f"https://www.openstreetmap.org/{ref}",
            }
        )
    return out
