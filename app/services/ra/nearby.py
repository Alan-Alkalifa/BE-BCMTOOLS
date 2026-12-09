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
from . import admin_config, emergency_places, fetch, geoapify, overpass, sites_places
from .crisis import distance_m
from .places import SAME_PLACE_METRES, same_name_key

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
        # The night read of every city's places: its settings and status.
        "emergency": emergency_places.status_view(row),
        "sites_places": sites_places.status_view(row),
    }


def set_settings(data, actor: User | None) -> dict:
    """On or off, the radius around a building and the places given per kind."""
    row = admin_config.settings()
    before = settings_view(row)
    row.nearby_enabled = data.enabled
    row.nearby_radius_km = Decimal(str(round(data.radius_km, 1)))
    row.nearby_per_kind = data.per_kind
    emergency_places.set_read_settings(data, row)
    row.updated_by = actor
    db.session.flush()
    after = settings_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "radius_km", "per_kind")
        if before[key] != after[key]
    }
    for key in ("night_enabled", "night_credits", "urgent_credits", "refresh_days"):
        old, new = before["emergency"][key], after["emergency"][key]
        if old != new:
            changed[key] = {"from": old, "to": new}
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
                lambda count: emergency_places.spend(geoapify.credits_for(count)),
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


def _answer(row, metres: float | None) -> dict:
    """A place as the API gives it: its shown name, phone and address (the admin's value if set,
    else Geoapify's). `osm_ref` is what a contact keeps: its OpenStreetMap element, else
    Geoapify's own id; only the first has a page on openstreetmap.org. `id` is the place's,
    for the review's "Edit place"; `complete` says it has a name, phone and address."""
    element = row.osm_ref[4:] if row.osm_ref.startswith("osm:") else None
    kind, _, number = (element or "").partition("/")
    return {
        "id": row.id,
        **emergency_places.shown(row),
        "latitude": row.latitude,
        "longitude": row.longitude,
        "osm_type": kind or None,
        "osm_id": int(number) if number.isdigit() else None,
        "distance_km": round(metres / 1000, 1) if metres is not None else None,
        "osm_ref": row.osm_ref,
        "also_refs": [],
        "url": f"https://www.openstreetmap.org/{element}" if element else None,
        "complete": emergency_places.is_complete(row),
    }


def _answers(found: list[tuple[float | None, Any]]) -> list[dict]:
    """The places as answers, each place once: a record of the same name within SAME_PLACE_METRES
    of an earlier one (the nearest, or the first by name) is merged into it, which takes the phone
    or address it lacks and remembers the other's reference. Complete places first, each group in
    the order it came."""
    answers: list[dict] = []
    for metres, row in found:
        answer = _answer(row, metres)
        name = same_name_key(answer["name"])
        same = next(
            (
                kept
                for kept in answers
                if same_name_key(kept["name"]) == name
                and distance_m(
                    kept["latitude"], kept["longitude"], answer["latitude"], answer["longitude"]
                )
                <= SAME_PLACE_METRES
            ),
            None,
        )
        if same is None:
            answers.append(answer)
            continue
        same["phone"] = same["phone"] or answer["phone"]
        same["address"] = same["address"] or answer["address"]
        same["complete"] = bool(same["name"] and same["phone"] and same["address"])
        same["also_refs"].append(answer["osm_ref"])
    return sorted(answers, key=lambda answer: not answer["complete"])


# What a list of a city's places holds at most (a city has hundreds).
CITY_LIST_LIMIT = 100


def _by_pin(
    out: dict, latitude: float, longitude: float, radius_m: int, per_kind: int, where: tuple
) -> None:
    """The places of the table within the radius of a pin. When a kind has none, the live lookup
    runs once, keeps what it finds in the table, and the table answers again."""

    def around() -> dict[str, list]:
        return {
            kind: emergency_places.within(latitude, longitude, radius_m, kind) for kind in KINDS
        }

    found = around()
    if not all(found.values()):
        try:
            places, source, fetched_at, cached = _places(latitude, longitude, radius_m, per_kind)
        except (Unavailable, LimitReached):
            # Whatever the table has still answers; only an empty table has nothing to give.
            if not any(found.values()):
                raise
        else:
            emergency_places.remember(places, *where)
            out.update(
                source=source,
                attribution=ATTRIBUTION[source],
                fetched_at=_iso(fetched_at),
                cached=cached,
            )
            found = around()
    for kind in KINDS:
        out["kinds"][kind] = _answers(found[kind])[:per_kind]


def _by_city(out: dict, where: tuple) -> None:
    """The places of a city, by name, without distances: no pin to measure from. A city not read
    yet has none, and `area.read` says so."""
    area = emergency_places.area_for(*where, create_custom=False)
    out["area"] = {
        "province": area.province if area else where[0],
        "city": area.city if area else where[1],
        "read": bool(area and area.read_at),
    }
    if area is None:
        return
    for kind in KINDS:
        rows: list[tuple[float | None, Any]] = [
            (None, row) for row in emergency_places.in_area(area, kind)
        ]
        out["kinds"][kind] = _answers(rows)[:CITY_LIST_LIMIT]


def nearby(
    latitude: float | None = None,
    longitude: float | None = None,
    province: str | None = None,
    city: str | None = None,
    regency_code: str | None = None,
) -> dict:
    """The places of each kind for a building. With its pin: those within the radius, nearest
    first (complete ones first), `per_kind` of each, with their distance in km. Without one: the
    places of its city, by name. Switched off: no places and `enabled` false (nothing is asked)."""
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
        "area": None,
    }
    if not settings.nearby_enabled:
        return out
    where = (province, city, regency_code)
    if latitude is None or longitude is None:
        _by_city(out, where)
    else:
        _by_pin(out, latitude, longitude, round(radius_km * 1000), per_kind, where)
    return out
