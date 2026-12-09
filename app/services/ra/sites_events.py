"""The disasters and incidents declared in SPAPM's Sites app, for the RA hazard page.

The Sites app answers `GET {SITES_URL}/api/integrations/bcmtools/events` to the shared key
(SITES_PULL_KEY, by default SITES_SYNC_KEY; its BCMTOOLS_SYNC_KEY) sent as `X-Sites-Sync-Key`.
Each event is open or closed (pending and rejected ones are never sent) and names the buildings
it affected by BCM Tools' ids, with their distance.

- **Reading.** `flask ra run-reminders` reads when due (RaSettings.sites_events_every_minutes,
  30 by default): only what changed since the last good read (`updated_since`), and everything
  once a day, which also removes what the Sites app no longer lists. `flask ra
  sync-sites-events [--full]` reads now. Only SITES_URL is ever called: nothing from the answer
  becomes an address. A failure is kept as the last error and never blocks a page.
- **Storing.** ra_sites_events, one row per reference, and the buildings each affected
  (ra_sites_event_locations, replaced at each read). A building id this app doesn't have is
  skipped and counted.
- **The hazard page.** `view()`: per RA hazard, the events that affected the building in the
  review years, the suggested Historical of occurrence on DIBI's scale, and how many were
  declared within 25 km as context. BCM Tools' own disasters and incidents (Sites menu here)
  count too, unless the Sites app has the same reference: an event is never counted twice.
"""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.request import Request, urlopen

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaCrisisEvent, RaLocation, RaSitesEvent, RaSitesEventLocation, User
from ..admin import audit
from ..sanitize import clean_text
from . import admin_config, fetch
from .crisis import affected, distance_m, hazard_types, pin, type_of
from .dibi import historical_rating, year_range
from .formula import active_version

SOURCE = "BCM Sites"
PATH = "/api/integrations/bcmtools/events"
USER_AGENT = "BCM-Tools/1.0 (disasters and incidents from Sites)"
KEY_HEADER = "X-Sites-Sync-Key"
PAGE_SIZE = 500
MAX_PAGES = 100
MAX_BYTES = 8 * 1024 * 1024
# The whole read, every page, stops after this long; the next run goes on from the last good one.
RUN_SECONDS = 120
FULL_EVERY = timedelta(days=1)
# Asked again from a little before the last good read, so a change made while it ran isn't lost.
OVERLAP = timedelta(minutes=5)
CONTEXT_KM = 25
TYPES = ("disaster", "incident")
STATUSES = ("open", "closed")
ERROR_LIMIT = 500
FIELD_LIMITS = {"ref_no": 20, "hazard_code": 8, "hazard_name": 255, "url": 500}
DESCRIPTION_LIMIT = 500


class Unusable(Exception):
    """The answer isn't what the Sites app sends."""


@dataclass
class SyncResult:
    full: bool = False
    pages: int = 0
    read: int = 0
    saved: int = 0
    deleted: int = 0
    removed: int = 0
    skipped_buildings: int = 0
    # Events the Sites app sent that can't be read: skipped one by one, never a stalled read.
    skipped_events: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat()}Z" if moment else None


def base_url() -> str:
    return (current_app.config.get("SITES_URL") or "").strip().rstrip("/")


def pull_key() -> str:
    return (current_app.config.get("SITES_PULL_KEY") or "").strip()


def configured() -> bool:
    return bool(base_url() and pull_key())


def _local() -> bool:
    return current_app.config.get("APP_ENV") in ("local", "test", "testing")


# --- reading the Sites app ---------------------------------------------------------------------


def page_url(page: int, from_year: int, since: datetime | None) -> str:
    """The address of one page, made only from SITES_URL and our own values."""
    base = base_url()
    if not base.startswith("https://") and not (_local() and base.startswith("http://")):
        raise fetch.Failed("SITES_URL must start with https://", retry=False)
    params: dict[str, str | int] = {"page": page, "page_size": PAGE_SIZE, "from_year": from_year}
    if since is not None:
        params["updated_since"] = f"{since.replace(microsecond=0).isoformat()}Z"
    return f"{base}{PATH}?{urllib.parse.urlencode(params)}"


def _read_page(url: str, seconds: float) -> dict:
    request = Request(  # noqa: S310 (https, or http on a local machine: page_url checks it)
        url,
        headers={
            KEY_HEADER: pull_key(),
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "ngrok-skip-browser-warning": "1",
        },
    )
    return fetch.read_json(urlopen, request, seconds, MAX_BYTES)


def _text(value, limit: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    text = clean_text(value)
    return (text[:limit] if limit else text) or None


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _decimal(value, places: str) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return Decimal(str(value)).quantize(Decimal(places))
    except (InvalidOperation, ValueError):
        return None


def _link(value) -> str | None:
    """The event page in the Sites app, only as an http(s) address (never another scheme)."""
    text = _text(value, FIELD_LIMITS["url"])
    if text and text.lower().startswith(("https://", "http://")) and " " not in text:
        return text
    return None


def _event(item: dict) -> dict:
    """The stored values of one event, or Unusable."""
    values = {
        "ref_no": _text(item.get("ref_no"), FIELD_LIMITS["ref_no"]),
        "type": item.get("type"),
        "hazard_code": _text(item.get("hazard_code"), FIELD_LIMITS["hazard_code"]),
        "hazard_name": _text(item.get("hazard_name"), FIELD_LIMITS["hazard_name"]),
        "status": item.get("status"),
        "started_at": _moment(item.get("started_at")),
        "closed_at": _moment(item.get("closed_at")),
        "latitude": _decimal(item.get("latitude"), "0.000001"),
        "longitude": _decimal(item.get("longitude"), "0.000001"),
        "radius_m": item.get("radius_m"),
        "description": _text(item.get("description"), DESCRIPTION_LIMIT),
        "magnitude": _decimal(item.get("magnitude"), "0.1"),
        "url": _link(item.get("url")),
        "updated_at": _moment(item.get("updated_at")),
    }
    if (
        not values["ref_no"]
        or values["type"] not in TYPES
        or not values["hazard_code"]
        or values["status"] not in STATUSES
        or values["started_at"] is None
        or values["latitude"] is None
        or values["longitude"] is None
        or not isinstance(values["radius_m"], int)
        or isinstance(values["radius_m"], bool)
    ):
        raise Unusable(f"an event the Sites app sent can't be read ({values['ref_no'] or '?'})")
    if values["status"] != "closed":
        values["closed_at"] = None
    return values


def _affected(item: dict) -> list[tuple[int, Decimal]]:
    found = []
    for entry in item.get("affected") or []:
        if not isinstance(entry, dict):
            continue
        location_id, distance = entry.get("location_id"), _decimal(entry.get("distance_km"), "0.01")
        if (
            isinstance(location_id, int)
            and not isinstance(location_id, bool)
            and distance is not None
        ):
            found.append((location_id, distance))
    return found


def apply(items: list, at: datetime, known_ids: set[int], result: SyncResult) -> set[str]:
    """Upsert each event by reference, delete the ones reported deleted and replace each one's
    buildings. Returns the references the page listed (deleted ones excluded)."""
    listed: set[str] = set()
    for item in items:
        result.read += 1
        if not isinstance(item, dict):
            result.skipped_events += 1
            continue
        if item.get("deleted") is True:
            ref = _text(item.get("ref_no"), FIELD_LIMITS["ref_no"])
            row = db.session.scalar(db.select(RaSitesEvent).filter_by(ref_no=ref)) if ref else None
            if row is not None:
                db.session.delete(row)
                result.deleted += 1
            continue
        try:
            values = _event(item)
        except Unusable as error:
            # One malformed event must not stall every later read (the read time would never
            # advance): it is skipped and logged, and an event already stored keeps its row.
            result.skipped_events += 1
            kept = _text(item.get("ref_no"), FIELD_LIMITS["ref_no"])
            if kept:
                listed.add(kept)
            current_app.logger.warning("Sites events: skipped an event: %s", error)
            continue
        row = db.session.scalar(db.select(RaSitesEvent).filter_by(ref_no=values["ref_no"]))
        if row is None:
            row = RaSitesEvent(ref_no=values["ref_no"], read_at=at)
            db.session.add(row)
        for name, value in values.items():
            setattr(row, name, value)
        row.read_at = at
        places: dict[int, Decimal] = {}
        for location_id, distance in _affected(item):
            if location_id in known_ids:
                places.setdefault(location_id, distance)
            else:
                result.skipped_buildings += 1
        # Updated in place: replacing the list would insert the new rows before the old ones are
        # deleted, and MySQL refuses the duplicate (event, building) pair.
        current = {place.location_id: place for place in row.locations}
        for location_id, place in current.items():
            if location_id not in places:
                row.locations.remove(place)
        for location_id, distance in places.items():
            if location_id in current:
                current[location_id].distance_km = distance
            else:
                row.locations.append(
                    RaSitesEventLocation(location_id=location_id, distance_km=distance)
                )
        listed.add(values["ref_no"])
        result.saved += 1
    return listed


def sync(full: bool = False, at: datetime | None = None) -> SyncResult:
    """Read the Sites app now: what changed since the last good read, or everything (`full`, or
    when it was never read). A full read that went through removes what it didn't list."""
    at = at or now()
    settings = admin_config.settings()
    since = None if full else settings.sites_events_read_at
    full = since is None
    result = SyncResult(full=full)
    settings.sites_events_tried_at = at
    db.session.commit()
    if not configured():
        result.errors.append("Set SITES_URL and the shared key (SITES_PULL_KEY or SITES_SYNC_KEY).")
    else:
        from_year = at.year - settings.dibi_years
        deadline = time.monotonic() + RUN_SECONDS
        try:
            known_ids = set(db.session.scalars(db.select(RaLocation.id)))
            listed: set[str] = set()
            page: int | None = 1
            while page is not None:
                if result.pages >= MAX_PAGES:
                    raise Unusable(f"more than {MAX_PAGES} pages")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise fetch.Failed("the read took too long")
                timeout = float(current_app.config.get("SITES_TIMEOUT_SECONDS", 20))
                answer = _read_page(
                    page_url(page, from_year, since - OVERLAP if since else None),
                    min(timeout, left),
                )
                result.pages += 1
                items = answer.get("items")
                if not isinstance(items, list):
                    raise Unusable("the answer has no items")
                listed |= apply(items, at, known_ids, result)
                following = answer.get("next")
                if following is None:
                    page = None
                elif isinstance(following, int) and following == page + 1:
                    page = following
                else:
                    raise Unusable("the answer's next page isn't the one after")
            if full:
                start = datetime(from_year, 1, 1)
                stale = db.session.scalars(
                    db.select(RaSitesEvent).where(
                        RaSitesEvent.started_at >= start, RaSitesEvent.ref_no.not_in(listed)
                    )
                ).all()
                for row in stale:
                    db.session.delete(row)
                result.removed = len(stale)
            db.session.commit()
        except fetch.Refused as error:
            db.session.rollback()
            result.errors.append(f"The Sites app refused the key ({error}).")
        except (fetch.Failed, Unusable) as error:
            db.session.rollback()
            result.errors.append(f"The Sites app couldn't be read: {error}.")
        except Exception as error:  # noqa: BLE001 (e.g. a value the database refuses)
            # The session must be usable for what runs next (the reminders); the error is kept.
            db.session.rollback()
            current_app.logger.exception("Sites events: unexpected error")
            result.errors.append(f"The Sites app couldn't be read: {type(error).__name__}.")
    settings = admin_config.settings()
    settings.sites_events_tried_at = at
    if not result.errors:
        settings.sites_events_read_at = at
        settings.sites_events_skipped = result.skipped_buildings
        if full:
            settings.sites_events_full_at = at
    settings.sites_events_error = "\n".join(result.errors)[:ERROR_LIMIT] or None
    db.session.commit()
    if result.errors:
        current_app.logger.warning("Sites events not read: %s", result.errors[0])
    return result


def is_due(settings, at: datetime) -> bool:
    if not settings.sites_events_enabled:
        return False
    tried = settings.sites_events_tried_at
    return tried is None or at - tried >= timedelta(minutes=settings.sites_events_every_minutes)


def sync_if_due(at: datetime | None = None, scheduled: bool | None = None) -> SyncResult | None:
    """The scheduled read (SITES_EVENTS_SCHEDULED, off in tests): when on, configured and due;
    a full read once a day."""
    at = at or now()
    on = current_app.config.get("SITES_EVENTS_SCHEDULED", True) if scheduled is None else scheduled
    if not on or not configured():
        return None
    settings = admin_config.settings()
    if not is_due(settings, at):
        return None
    full_at = settings.sites_events_full_at
    return sync(full=full_at is None or at - full_at >= FULL_EVERY, at=at)


def summary(result: SyncResult) -> str:
    kind = "Full read" if result.full else "Changes"
    if result.errors:
        return f"Sites events not read: {result.errors[0]}"
    return (
        f"{kind}: {result.saved} events saved, {result.deleted} deleted, {result.removed} "
        f"removed, {result.skipped_buildings} unknown building ids skipped, "
        f"{result.skipped_events} unreadable events skipped ({result.pages} pages)."
    )


# --- RA configuration > Past disasters ----------------------------------------------------------


def status_view(settings=None) -> dict:
    settings = settings or admin_config.settings()
    return {
        "enabled": bool(settings.sites_events_enabled),
        "every_minutes": settings.sites_events_every_minutes,
        "configured": configured(),
        "read_at": _iso(settings.sites_events_read_at),
        "full_at": _iso(settings.sites_events_full_at),
        "tried_at": _iso(settings.sites_events_tried_at),
        "error": settings.sites_events_error,
        "skipped_buildings": settings.sites_events_skipped,
        "events": db.session.scalar(db.select(db.func.count(RaSitesEvent.id))) or 0,
        "source": SOURCE,
    }


def set_settings(data, actor: User | None) -> dict:
    """On or off and every how many minutes; audited as ra.sites_events_settings_updated."""
    row = admin_config.settings()
    before = status_view(row)
    row.sites_events_enabled = data.enabled
    row.sites_events_every_minutes = data.every_minutes
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "every_minutes")
        if before[key] != after[key]
    }
    if changed:
        audit.record(
            "ra.sites_events_settings_updated", actor, target=row, detail={"changed": changed}
        )
    db.session.commit()
    return after


def read_next_run() -> dict:
    """Read at the next `flask ra run-reminders` (within 30 minutes), in full."""
    settings = admin_config.settings()
    if not settings.sites_events_enabled:
        raise ValidationFailed({"enabled": "Switch the Sites source on first."})
    settings.sites_events_tried_at = settings.sites_events_full_at = None
    db.session.commit()
    return status_view(settings)


# --- the hazard page ----------------------------------------------------------------------------


def _own_events(location: RaLocation, start: datetime, end: datetime, codes: set[str]) -> list:
    """BCM Tools' own disasters and incidents in the window (open or closed) of `codes`."""
    return list(
        db.session.scalars(
            db.select(RaCrisisEvent).where(
                RaCrisisEvent.deleted_at.is_(None),
                RaCrisisEvent.status.in_(STATUSES),
                RaCrisisEvent.started_at >= start,
                RaCrisisEvent.started_at <= end,
                RaCrisisEvent.hazard_code.in_(codes),
            )
        )
    )


def _item(**values) -> dict:
    return {
        key: values.get(key)
        for key in (
            "ref_no",
            "source",
            "type",
            "status",
            "started_at",
            "closed_at",
            "distance_km",
            "radius_km",
            "description",
            "magnitude",
            "url",
            "event_id",
        )
    }


def _radius_km(radius_m: int) -> float:
    """The affected radius in kilometres, to 0.1 (the table shows "5 km")."""
    return round(radius_m / 1000, 1)


def _description(text: str | None) -> str | None:
    """The description as stored, at most DESCRIPTION_LIMIT characters; null when there is none."""
    return text[:DESCRIPTION_LIMIT] if text else None


def view(
    location: RaLocation,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """Per RA hazard of the building's module: the events that affected the building in the
    review years (newest first), the suggested Historical of occurrence, and how many were
    declared within CONTEXT_KM km of it."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    version = active_version(location.kind)
    codes = {hazard.code for hazard in version.hazards} if version is not None else set()
    base: dict[str, Any] = {
        "enabled": bool(settings.sites_events_enabled),
        "configured": configured(),
        "read_at": _iso(settings.sites_events_read_at),
        "tried_at": _iso(settings.sites_events_tried_at),
        # Only whether the last read failed: the reason stays in RA configuration.
        "failed": bool(settings.sites_events_error),
        "from_year": from_year,
        "to_year": to_year,
        "context_km": CONTEXT_KM,
        "source": SOURCE,
        "hazards": {},
    }
    if not settings.sites_events_enabled or settings.sites_events_read_at is None or not codes:
        return base
    where = pin(location)
    stored = db.session.scalars(
        db.select(RaSitesEvent).where(
            RaSitesEvent.started_at >= start,
            RaSitesEvent.started_at <= end,
            RaSitesEvent.hazard_code.in_(codes),
        )
    ).all()
    affecting: dict[str, list[dict]] = {}
    nearby: dict[str, dict[str, int]] = {}
    seen: set[str] = set()

    def near(code: str, type_: str, latitude, longitude) -> None:
        if where is None:
            return
        km = distance_m(where[0], where[1], float(latitude), float(longitude)) / 1000
        if km <= CONTEXT_KM:
            counts = nearby.setdefault(code, {"disaster": 0, "incident": 0})
            counts[type_] = counts.get(type_, 0) + 1

    for row in stored:
        seen.add(row.ref_no)
        near(row.hazard_code, row.type, row.latitude, row.longitude)
        place = next((p for p in row.locations if p.location_id == location.id), None)
        if place is None:
            continue
        affecting.setdefault(row.hazard_code, []).append(
            _item(
                ref_no=row.ref_no,
                source="sites",
                type=row.type,
                status=row.status,
                started_at=_iso(row.started_at),
                closed_at=_iso(row.closed_at),
                distance_km=float(place.distance_km),
                radius_km=_radius_km(row.radius_m),
                description=_description(row.description),
                magnitude=float(row.magnitude) if row.magnitude is not None else None,
                url=row.url,
            )
        )
    own = [event for event in _own_events(location, start, end, codes) if event.ref_no not in seen]
    if own:
        types = hazard_types()
        places = [location] if where is not None else []
        for event in own:
            type_ = type_of(event.hazard_code, types)
            near(event.hazard_code, type_, event.latitude, event.longitude)
            hit = next((n for n in affected(event, places) if n.location.id == location.id), None)
            if hit is None:
                continue
            quake = event.earthquake
            affecting.setdefault(event.hazard_code, []).append(
                _item(
                    ref_no=event.ref_no,
                    source="bcm_tools",
                    type=type_,
                    status=event.status,
                    started_at=_iso(event.started_at),
                    closed_at=_iso(event.closed_at) if event.status == "closed" else None,
                    distance_km=round(hit.distance_m / 1000, 2),
                    radius_km=_radius_km(event.radius_m),
                    description=_description(event.description),
                    magnitude=float(quake.magnitude) if quake is not None else None,
                    event_id=event.id,
                )
            )
    hazards = {}
    for code in sorted(set(affecting) | set(nearby)):
        items = sorted(affecting.get(code, []), key=lambda i: i["started_at"] or "", reverse=True)
        counts = nearby.get(code, {"disaster": 0, "incident": 0})
        hazards[code] = {
            "events": len(items),
            "disasters": sum(1 for item in items if item["type"] == "disaster"),
            "incidents": sum(1 for item in items if item["type"] == "incident"),
            "rating": historical_rating(len(items)),
            "last": items[0]["started_at"] if items else None,
            "items": items,
            "nearby": {"disasters": counts["disaster"], "incidents": counts["incident"]},
        }
    return {**base, "hazards": hazards}
