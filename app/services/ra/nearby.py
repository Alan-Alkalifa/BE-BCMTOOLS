"""The nearest hospitals, police stations and fire stations of a building, as starting data for
its emergency contacts (Section B of the LRP). The user checks each one before saving: nothing
here changes a building.

Source: OpenStreetMap data, from the Geoapify Places API when GEOAPIFY_API_KEY is set
(services/ra/geoapify.py), else from the public Overpass API (services/ra/overpass.py). Overpass
also answers when Geoapify fails with a network error, a timeout, 429 or 5xx; a refused key
(401, 403) does not fall back. The answer says which (`source`), and the screens credit it.

An answer is kept 7 days per position (the pin rounded to 4 decimals, about 11 m), radius and
places per kind, in the database. No more than NEARBY_DAILY_LIMIT answered calls a day (WIB) are
made, after which only the cache answers; a call that fails doesn't count. A failed lookup is a
clear message and never blocks saving a building. Switched on or off, with the radius and how
many places per kind, in Administration > Sites configuration.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import RaNearbyCache, RaNearbyUsage, User
from ..admin import audit
from ..scca.workdays import local_today
from . import admin_config, fetch, geoapify, overpass
from .crisis import distance_m
from .places import SAME_PLACE_METRES, same_name_key, without_name

KINDS = ("hospital", "police", "fire_brigade")
KEEP = timedelta(days=7)
# A whole lookup, both providers: under gunicorn's 60 s.
LOOKUP_SECONDS = 50
GEOAPIFY, OVERPASS = "geoapify", "overpass"
SOURCES = {
    GEOAPIFY: "Geoapify",
    OVERPASS: "OpenStreetMap Overpass (no Geoapify key)",
}
OSM_COPYRIGHT = "https://www.openstreetmap.org/copyright"
# What the screens must credit, per source. Geoapify's free plan requires its "Powered by
# Geoapify" link beside OpenStreetMap's credit (geoapify.com/terms-and-conditions).
ATTRIBUTION = {
    GEOAPIFY: {
        "text": "Places from OpenStreetMap, via Geoapify",
        "licence": "© OpenStreetMap contributors",
        "url": OSM_COPYRIGHT,
        "provider": "Powered by Geoapify",
        "provider_url": "https://www.geoapify.com/",
    },
    OVERPASS: {
        "text": "Places from OpenStreetMap",
        "licence": "© OpenStreetMap contributors",
        "url": OSM_COPYRIGHT,
    },
}
UNREACHABLE = "Nearby places can't be looked up right now."
LIMIT_REACHED = "Nearby places can't be looked up again today."
# Whether the refused key has been logged since Geoapify last answered (one line, not one per
# visit of a Contacts tab).
_refused = {"logged": False}


class Unavailable(Exception):
    """No provider gave an answer."""


class LimitReached(Exception):
    """Today's calls are used up and nothing is cached for the position."""


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat(timespec='seconds')}Z" if moment else None


def source_in_use() -> str:
    return GEOAPIFY if current_app.config["GEOAPIFY_API_KEY"] else OVERPASS


# --- settings (Sites configuration) ------------------------------------------------------------


def settings_view(row=None) -> dict:
    """The settings, and read-only: the source in use, whether a key is set (never the key) and
    today's calls against the daily limit."""
    row = row or admin_config.settings()
    return {
        "enabled": bool(row.nearby_enabled),
        "radius_km": float(row.nearby_radius_km),
        "per_kind": row.nearby_per_kind,
        "daily_limit": current_app.config["NEARBY_DAILY_LIMIT"],
        "calls_today": _used_today(),
        "source": SOURCES[source_in_use()],
        "key_set": bool(current_app.config["GEOAPIFY_API_KEY"]),
        "source_url": OSM_COPYRIGHT,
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


# --- the day's calls ---------------------------------------------------------------------------


def _used_today() -> int:
    calls = db.session.scalar(
        db.select(RaNearbyUsage.calls).where(RaNearbyUsage.day == local_today())
    )
    return calls or 0


def _count_call() -> None:
    """Count one call a provider answered against today's limit."""
    day = local_today()
    for _ in range(2):
        counted = db.session.execute(  # type: ignore[attr-defined]  # UPDATE rowcount
            db.update(RaNearbyUsage)
            .where(RaNearbyUsage.day == day)
            .values(calls=RaNearbyUsage.calls + 1)
        ).rowcount
        if not counted:
            db.session.add(RaNearbyUsage(day=day, calls=1))
        try:
            db.session.commit()
            return
        except IntegrityError:
            # Someone else started the day's row first.
            db.session.rollback()


# --- the providers -----------------------------------------------------------------------------


def _lookup(latitude: float, longitude: float, radius_m: int, per_kind: int) -> tuple[list, str]:
    """The places around a position and the provider that gave them. Raises Unavailable."""
    config = current_app.config
    deadline = time.monotonic() + LOOKUP_SECONDS

    def seconds(timeout: float) -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise fetch.Failed("no time left")
        return min(timeout, left)

    if source_in_use() == GEOAPIFY:
        try:
            places = geoapify.search(
                latitude,
                longitude,
                radius_m,
                per_kind,
                lambda: seconds(config["GEOAPIFY_TIMEOUT_SECONDS"]),
                _count_call,
            )
        except fetch.Refused as error:
            if not _refused["logged"]:
                _refused["logged"] = True
                current_app.logger.warning("Geoapify refused the API key (%s)", error)
            raise Unavailable(UNREACHABLE) from None
        except fetch.Failed as error:
            current_app.logger.warning("Geoapify not read: %s", error)
            if not error.retry:
                raise Unavailable(UNREACHABLE) from None
        else:
            _refused["logged"] = False
            return places, GEOAPIFY
    try:
        places = overpass.search(
            latitude, longitude, radius_m, seconds(config["OVERPASS_TIMEOUT_SECONDS"])
        )
    except fetch.Failed as error:
        current_app.logger.warning("Overpass not read: %s", error)
        raise Unavailable(UNREACHABLE) from None
    _count_call()
    return places, OVERPASS


def _places(
    latitude: float, longitude: float, radius_m: int, per_kind: int
) -> tuple[list, str, datetime, bool]:
    """The places around a position: (places, source, when read, from the cache)."""
    position = f"{latitude:.4f},{longitude:.4f},{radius_m},{per_kind}"
    row = db.session.get(RaNearbyCache, position)
    kept = (row.places, row.source or OVERPASS, row.fetched_at) if row is not None else None
    if kept and now() - kept[2] < KEEP:
        return (*kept, True)
    if _used_today() >= current_app.config["NEARBY_DAILY_LIMIT"]:
        if kept:
            return (*kept, True)
        raise LimitReached(LIMIT_REACHED)
    places, source = _lookup(round(latitude, 4), round(longitude, 4), radius_m, per_kind)
    at = now()
    db.session.merge(RaNearbyCache(position=position, places=places, source=source, fetched_at=at))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    return places, source, at, False


def _answer(place: dict, metres: float) -> dict:
    """A place as the API gives it. `osm_ref` is what a contact keeps: its OpenStreetMap
    element, else Geoapify's own id. Only the first has a page on openstreetmap.org.
    `also_refs`: the other records merged into it."""
    element = f"{place['osm_type']}/{place['osm_id']}" if place.get("osm_type") else None
    reference = f"osm:{element}" if element else f"geoapify:{place['place_id']}"
    return {
        **{
            key: place.get(key)
            for key in ("name", "phone", "latitude", "longitude", "osm_type", "osm_id")
        },
        "address": without_name(place.get("address") or "", place["name"]),
        "distance_km": round(metres / 1000, 1),
        "osm_ref": reference,
        "also_refs": [],
        "url": f"https://www.openstreetmap.org/{element}" if element else None,
    }


def _nearest(
    latitude: float, longitude: float, places: list[dict], radius_m: float
) -> list[tuple[str, dict]]:
    """The places within the radius as (kind, answer), nearest first, each once: a record of the
    same kind and name within SAME_PLACE_METRES of a nearer one is merged into it, which takes
    the phone or address it lacks and keeps the other's reference."""
    measured = []
    for place in places:
        # The provider's own distance, else the straight line from the building's pin.
        metres = place.get("distance_m")
        if metres is None:
            metres = distance_m(latitude, longitude, place["latitude"], place["longitude"])
        # Overpass also gives an area that only reaches into the radius: its centre is outside.
        if metres <= radius_m:
            measured.append((metres, place))
    merged: list[tuple[str, dict]] = []
    for metres, place in sorted(measured, key=lambda pair: (pair[0], pair[1]["name"])):
        answer = _answer(place, metres)
        name = same_name_key(answer["name"])
        same = next(
            (
                kept
                for kind, kept in merged
                if kind == place["kind"]
                and same_name_key(kept["name"]) == name
                and distance_m(
                    kept["latitude"], kept["longitude"], answer["latitude"], answer["longitude"]
                )
                <= SAME_PLACE_METRES
            ),
            None,
        )
        if same is None:
            merged.append((place["kind"], answer))
            continue
        same["phone"] = same["phone"] or answer["phone"]
        same["address"] = same["address"] or answer["address"]
        same["also_refs"].append(answer["osm_ref"])
    return merged


def nearby(latitude: float, longitude: float) -> dict:
    """The nearest places of each kind within the radius of a position, nearest first, with
    their distance in km. Switched off: no places and `enabled` false (nothing is asked)."""
    settings = admin_config.settings()
    radius_km = float(settings.nearby_radius_km)
    per_kind = settings.nearby_per_kind
    source = source_in_use()
    out: dict[str, Any] = {
        "enabled": bool(settings.nearby_enabled),
        "radius_km": radius_km,
        "per_kind": per_kind,
        "source": source,
        "fetched_at": None,
        "cached": False,
        "kinds": {kind: [] for kind in KINDS},
        "attribution": ATTRIBUTION[source],
    }
    if not settings.nearby_enabled:
        return out
    places, source, fetched_at, cached = _places(
        latitude, longitude, round(radius_km * 1000), per_kind
    )
    out.update(
        source=source,
        attribution=ATTRIBUTION[source],
        fetched_at=_iso(fetched_at),
        cached=cached,
    )
    for kind, answer in _nearest(latitude, longitude, places, radius_km * 1000):
        found = out["kinds"].get(kind)
        if found is not None and len(found) < per_kind:
            found.append(answer)
    return out
