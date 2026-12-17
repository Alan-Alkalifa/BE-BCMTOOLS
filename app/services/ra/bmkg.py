"""BMKG earthquakes: BMKG's open earthquake data (https://data.bmkg.go.id/gempabumi/) on the
building map, with an email to BCM when one may affect a building or branch.

`flask ra poll-bmkg` runs every few minutes (cron, like the reminders). Each run reads BMKG's
three JSON feeds (three requests; BMKG allows 60 a minute per IP):

- autogempa: the latest earthquake, with where it was felt and its shakemap;
- gempaterkini: the last 15 of magnitude 5.0 or more, with the tsunami potential;
- gempadirasakan: the last 15 felt by people, with where (MMI intensity).

An earthquake is the same in every feed by its UTC time (DateTime) and epicentre (Coordinates),
so the feeds are merged into one row (`ra_earthquakes`). Only the relevant ones are kept: of
magnitude 5.0 or more (Sites configuration > Earthquakes: `bmkg_min_magnitude`), or felt by people.
Every value BMKG sends is text ("5.1", "10 km", "-6.21,106.85"); a record that doesn't parse is
skipped and logged, never stopping the run. A feed that fails is reported in the poll status and
the others still count.

When a relevant earthquake has an active building or branch with a map pin within its alert
radius (`alert_radius_km`, from its magnitude: e^(M / 1.01 - 0.13) km, about 124 km at M5.0
and 334 km at M6.0) and happened in the last 24 hours, the users
who may update and close disasters (`sites.disaster.update`, BCM) are emailed once, with the
places, the distances and a link to the building map, where a disaster can be declared from
it. Nothing is declared automatically: the disaster still waits for someone else's approval.
While the Sites menu is off (Administration > Menus), BMKG is still polled and stored but no
email goes out: the earthquake is marked handled (`alerted_at` set, `alert_sent` false), so
switching Sites back on never sends old alerts.

BMKG must be credited as the data source wherever the data is shown (`SOURCE`).
"""

from __future__ import annotations

import json
import logging
import math
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaEarthquake, RaLocation, User
from ..admin import audit, mail, rbac
from ..menus import sites_shown
from ..scca.workdays import LOCAL_OFFSET
from . import admin_config, crisis
from .access import UPDATE

logger = logging.getLogger(__name__)

FEEDS = ("autogempa", "gempaterkini", "gempadirasakan")
SOURCE = "BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)"
SOURCE_URL = "https://data.bmkg.go.id/gempabumi/"
SHAKEMAP_BASE = "https://static.bmkg.go.id/"
USER_AGENT = "BCM-Tools/1.0 (business continuity; earthquake feed)"
# Only recent earthquakes are emailed: the feeds list weeks of them, and the first run must not
# send a backlog.
ALERT_MAX_AGE = timedelta(hours=24)
# The building map says the data may be old when the last good poll is older than this.
STALE_AFTER = timedelta(minutes=30)
SHAKEMAP_PATTERN = re.compile(r"^[\w.-]{1,60}\.jpg$")
NOUNS = {"head_office": "building", "branch": "branch"}

Feeder = Callable[[str], dict]


@dataclass
class Quake:
    """One BMKG record, parsed."""

    key: str
    occurred_at: datetime
    magnitude: Decimal
    depth_km: int | None
    latitude: Decimal
    longitude: Decimal
    region: str | None
    tsunami: str | None
    felt: str | None
    is_felt: bool
    shakemap: str | None
    feeds: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class PollResult:
    read: int = 0
    kept: int = 0
    new: int = 0
    alerts: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --- reading the feeds -------------------------------------------------------------------------


def http_feeder(base_url: str | None = None, timeout: int | None = None) -> Feeder:
    """Reads a feed from BMKG over HTTPS."""
    config = current_app.config
    base = (base_url or config["BMKG_BASE_URL"]).rstrip("/")
    seconds = timeout or config["BMKG_TIMEOUT_SECONDS"]
    if not base.startswith("https://"):
        raise ValueError("BMKG_BASE_URL must be an https:// address.")

    def read(feed: str) -> dict:
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            f"{base}/{feed}.json", headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=seconds) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))

    return read


def folder_feeder(folder: str | Path) -> Feeder:
    """Reads saved feeds (autogempa.json, …) from a folder: for tests and offline runs."""
    root = Path(folder)

    def read(feed: str) -> dict:
        return json.loads((root / f"{feed}.json").read_text(encoding="utf-8"))

    return read


def records(payload: dict) -> list[dict]:
    """The records of a feed: Infogempa.gempa, one record (autogempa) or a list."""
    gempa = (payload or {}).get("Infogempa", {}).get("gempa")
    if isinstance(gempa, dict):
        return [gempa]
    if isinstance(gempa, list):
        return [item for item in gempa if isinstance(item, dict)]
    return []


def _text(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _coordinates(record: dict) -> tuple[Decimal, Decimal]:
    """Coordinates ("-6.21,106.85": latitude, longitude), else Lintang ("6.21 LS") and Bujur
    ("106.85 BT")."""
    text = _text(record.get("Coordinates"))
    if text and "," in text:
        lat, lng = (Decimal(part.strip()) for part in text.split(",", 1))
        return lat, lng
    lintang, bujur = _text(record.get("Lintang")) or "", _text(record.get("Bujur")) or ""
    lat_match = re.match(r"^([\d.]+)\s*(LU|LS)$", lintang)
    lng_match = re.match(r"^([\d.]+)\s*(BT|BB)$", bujur)
    if not (lat_match and lng_match):
        raise ValueError("no coordinates")
    lat = Decimal(lat_match[1]) * (-1 if lat_match[2] == "LS" else 1)
    lng = Decimal(lng_match[1]) * (-1 if lng_match[2] == "BB" else 1)
    return lat, lng


def parse(record: dict, feed: str) -> Quake:
    """One record as a Quake (ValueError when it can't be read)."""
    stamp = _text(record.get("DateTime"))
    if not stamp:
        raise ValueError("no DateTime")
    occurred = datetime.fromisoformat(stamp)
    occurred = (occurred if occurred.tzinfo else occurred.replace(tzinfo=UTC)).astimezone(UTC)
    try:
        magnitude = Decimal(_text(record.get("Magnitude")) or "").quantize(Decimal("0.1"))
        lat, lng = _coordinates(record)
    except (InvalidOperation, ArithmeticError) as error:
        raise ValueError("bad magnitude or coordinates") from error
    if not (-90 <= lat <= 90 and -180 <= lng <= 180 and 0 <= magnitude < 10):
        raise ValueError("out of range")
    depth = re.match(r"^\s*(\d+)", _text(record.get("Kedalaman")) or "")
    felt = _text(record.get("Dirasakan"))
    shakemap = _text(record.get("Shakemap"))
    occurred_at = occurred.replace(tzinfo=None, microsecond=0)
    return Quake(
        key=f"{occurred_at.isoformat()}Z|{lat:.2f},{lng:.2f}",
        occurred_at=occurred_at,
        magnitude=magnitude,
        depth_km=int(depth[1]) if depth else None,
        latitude=lat,
        longitude=lng,
        region=(_text(record.get("Wilayah")) or "")[:500] or None,
        tsunami=(_text(record.get("Potensi")) or "")[:255] or None,
        felt=felt,
        is_felt=feed == "gempadirasakan" or bool(felt),
        shakemap=shakemap if shakemap and SHAKEMAP_PATTERN.match(shakemap) else None,
        feeds=[feed],
        raw={feed: record},
    )


def _merge(into: Quake, other: Quake) -> None:
    """The same earthquake from another feed: keep every detail either one has."""
    for name in ("region", "tsunami", "felt", "shakemap", "depth_km"):
        if getattr(into, name) is None and getattr(other, name) is not None:
            setattr(into, name, getattr(other, name))
    into.is_felt = into.is_felt or other.is_felt
    into.feeds = sorted(set(into.feeds) | set(other.feeds))
    into.raw = {**into.raw, **other.raw}


def read_feeds(feeder: Feeder, result: PollResult) -> dict[str, Quake]:
    quakes: dict[str, Quake] = {}
    for feed in FEEDS:
        try:
            payload = feeder(feed)
        except Exception as error:  # noqa: BLE001 (one feed down never stops the others)
            logger.warning("BMKG %s could not be read: %s", feed, error)
            result.errors.append(f"{feed}: {error}")
            continue
        for record in records(payload):
            result.read += 1
            try:
                quake = parse(record, feed)
            except (ValueError, TypeError) as error:
                result.skipped += 1
                logger.info("BMKG %s record skipped (%s): %s", feed, error, record)
                continue
            if quake.key in quakes:
                _merge(quakes[quake.key], quake)
            else:
                quakes[quake.key] = quake
    return quakes


# --- which earthquakes count -------------------------------------------------------------------


def relevant(quake: Quake | RaEarthquake, min_magnitude: Decimal) -> bool:
    """Of the minimum magnitude or more (5.0 by default), or felt by people."""
    return Decimal(quake.magnitude) >= Decimal(min_magnitude) or bool(quake.is_felt)


@dataclass
class Nearby:
    location: RaLocation
    distance_m: float


def alert_radius_km(magnitude) -> float:
    """How far an earthquake of this magnitude may be felt, in km: e^(M / 1.01 - 0.13), one
    decimal. M3.0 17.1, M5.0 124.0, M6.0 333.8, M7.0 898.5."""
    return round(math.exp(float(magnitude) / 1.01 - 0.13), 1)


def nearby(quake: RaEarthquake, places: list[RaLocation] | None = None):
    """Active buildings and branches with a pin within the earthquake's alert radius, nearest
    first."""
    radius_km = alert_radius_km(quake.magnitude)
    lat, lng = float(quake.latitude), float(quake.longitude)
    found = []
    for location in places if places is not None else crisis.pinned_locations():
        point = crisis.pin(location)
        if point is None:
            continue
        distance = crisis.distance_m(lat, lng, *point)
        if distance <= radius_km * 1000:
            found.append(Nearby(location, distance))
    return sorted(found, key=lambda item: (item.distance_m, item.location.name))


def earthquake_hazard_code() -> str:
    """The RA hazard for an earthquake: the one BCM set in Master hazard, else the hazard named
    for earthquakes (Gempa Bumi, H03 in the workbook)."""
    hazards = crisis.hazards()
    stored = admin_config.settings().quake_hazard
    if stored and stored in hazards:
        return stored
    for code, hazard in hazards.items():
        name = f"{hazard.short_name or ''} {hazard.name or ''}".lower()
        if "gempa" in name:
            return code
    return "H03"


# --- the run -----------------------------------------------------------------------------------


def _save(quake: Quake, at: datetime) -> tuple[RaEarthquake, bool]:
    row = db.session.scalars(db.select(RaEarthquake).filter_by(source_key=quake.key)).first()
    created = row is None
    if created:
        row = RaEarthquake(source_key=quake.key, first_seen_at=at, feeds=[], raw={})
        db.session.add(row)
    row.occurred_at = quake.occurred_at
    row.magnitude = quake.magnitude
    row.latitude, row.longitude = quake.latitude, quake.longitude
    # A later feed may add what the first one lacked; nothing BMKG sent is lost.
    for name in ("depth_km", "region", "tsunami", "felt", "shakemap"):
        value = getattr(quake, name)
        if value is not None:
            setattr(row, name, value)
    row.is_felt = bool(row.is_felt) or quake.is_felt
    row.feeds = sorted(set(row.feeds or []) | set(quake.feeds))
    row.raw = {**(row.raw or {}), **quake.raw}
    row.updated_at = at
    return row, created


def poll(feeder: Feeder | None = None, at: datetime | None = None) -> PollResult:
    """Read the feeds, keep the relevant earthquakes, email BCM about new nearby ones."""
    settings = admin_config.settings()
    result = PollResult()
    if not settings.bmkg_enabled:
        result.errors.append("Earthquakes from BMKG are switched off (Sites configuration).")
        return result
    at = at or now()
    quakes = read_feeds(feeder or http_feeder(), result)
    min_magnitude = Decimal(settings.bmkg_min_magnitude or Decimal("5.0"))
    saved = []
    for quake in quakes.values():
        if not relevant(quake, min_magnitude):
            continue
        row, created = _save(quake, at)
        result.kept += 1
        result.new += int(created)
        saved.append(row)
    # A good poll is one where at least one feed answered.
    if len(result.errors) < len(FEEDS):
        settings.bmkg_polled_at = at
    settings.bmkg_poll_error = "; ".join(result.errors)[:2000] or None
    db.session.commit()

    places = crisis.pinned_locations()
    for row in saved:
        if row.alerted_at is None and at - row.occurred_at <= ALERT_MAX_AGE:
            found = nearby(row, places)
            if found:
                result.alerts += int(alert(row, found, at))
    return result


# --- the email to BCM --------------------------------------------------------------------------


def recipients() -> list[User]:
    """BCM: who may update and close an event of the earthquake hazard's type
    (`sites.disaster.update` for a disaster, the default; `sites.incident.update` when BCM made
    it an incident). Who may only declare isn't emailed."""
    code = UPDATE[crisis.type_of(earthquake_hazard_code())]
    return list(
        db.session.scalars(
            db.select(User).where(User.id.in_(rbac.users_with(code)), User.is_active)
        )
    )


def wib(moment: datetime) -> str:
    """A naive UTC time as WIB (UTC+7, no daylight saving), e.g. "6 Nov 2026, 13:42 WIB"."""
    local = moment + LOCAL_OFFSET
    return f"{local.day} {local:%b %Y, %H:%M} WIB"


def km(distance_m: float) -> str:
    value = distance_m / 1000
    return f"{value:.0f} km" if value >= 10 else f"{value:.1f} km".replace(".", ",")


def format_magnitude(value) -> str:
    """M5,6: one decimal with a comma, as the app writes it."""
    return f"M{Decimal(value):.1f}".replace(".", ",")


def title(row: RaEarthquake, found: list[Nearby]) -> str:
    return f"Earthquake {format_magnitude(row.magnitude)} near {found[0].location.name}"


def alert(row: RaEarthquake, found: list[Nearby], at: datetime | None = None) -> bool:
    """Email the users who may declare disasters, once per earthquake. While the Sites menu is
    off nothing is sent, and the earthquake is marked handled all the same."""
    if not sites_shown():
        _handled(row, found, at, sent=False, skipped="Sites menu off")
        return False
    base = current_app.config["PUBLIC_BASE_URL"]
    lines = [
        f"<b>Magnitude:</b> {format_magnitude(row.magnitude)}",
        f"<b>When:</b> {escape(wib(row.occurred_at))}",
        f"<b>Depth:</b> {row.depth_km} km" if row.depth_km is not None else None,
        f"<b>Epicentre:</b> {escape(row.region or '—')}",
        f"<b>Felt:</b> {escape(row.felt)}" if row.felt else None,
        f"<b>Tsunami:</b> {escape(row.tsunami)}" if row.tsunami else None,
    ]
    places = "".join(
        f"<li>{escape(item.location.name)} ({NOUNS.get(item.location.kind, 'building')}),"
        f" {km(item.distance_m)} from the epicentre</li>"
        for item in found[:10]
    )
    more = f"<p>And {len(found) - 10} more.</p>" if len(found) > 10 else ""
    body = mail.layout(
        title(row, found),
        "<p>BMKG reports an earthquake near your buildings or branches. If they are affected,"
        " declare a disaster from it on the building map: it waits for someone else's"
        " approval, as usual.</p>"
        f"<p>{'<br>'.join(line for line in lines if line)}</p>"
        f"<p><b>Within {km(alert_radius_km(row.magnitude) * 1000)}:</b></p>"
        f"<ul>{places}</ul>{more}"
        f'<p style="color:#666;font-size:12px">Source: {escape(SOURCE)},'
        f' <a href="{SOURCE_URL}">{SOURCE_URL}</a>.</p>',
        f"{base}/sites/map?quake={row.id}",
        "Open the building map",
    )
    to = sorted({user.email for user in recipients() if user.email})
    sent = False
    if to:
        try:
            sent = bool(mail.send(to, f"{title(row, found)}: declare a disaster?", body))
        except Exception as error:  # noqa: BLE001 (never block the run)
            logger.warning("Could not send the earthquake email to %s: %s", to, error)
    _handled(row, found, at, sent=sent)
    return sent


def _handled(
    row: RaEarthquake,
    found: list[Nearby],
    at: datetime | None,
    *,
    sent: bool,
    skipped: str | None = None,
) -> None:
    """Mark the earthquake alerted, so it is never emailed again, and audit it."""
    row.alerted_at = at or now()
    row.alert_sent = sent
    row.alerted_location_ids = [item.location.id for item in found]
    detail: dict = {
        "magnitude": str(row.magnitude),
        "places": [item.location.name for item in found[:20]],
        "sent": sent,
    }
    if skipped:
        detail["skipped"] = skipped
    audit.record("ra.earthquake_alert_sent", None, target=row, detail=detail)
    db.session.commit()


# --- views -------------------------------------------------------------------------------------


def recent(days: int = 7, at: datetime | None = None) -> list[RaEarthquake]:
    since = (at or now()) - timedelta(days=days)
    return list(
        db.session.scalars(
            db.select(RaEarthquake)
            .where(RaEarthquake.occurred_at >= since)
            .order_by(RaEarthquake.occurred_at.desc())
        )
    )


def shakemap_url(row: RaEarthquake) -> str | None:
    return f"{SHAKEMAP_BASE}{row.shakemap}" if row.shakemap else None


def status_view(settings) -> dict:
    polled = settings.bmkg_polled_at
    return {
        "enabled": bool(settings.bmkg_enabled),
        "min_magnitude": float(settings.bmkg_min_magnitude),
        "polled_at": f"{polled.isoformat()}Z" if polled else None,
        "poll_error": settings.bmkg_poll_error,
        "stale": polled is None or now() - polled > STALE_AFTER,
    }


def set_settings(data, actor: User | None):
    """Sites configuration > Earthquakes: switch the feed on or off, and the minimum magnitude.
    The alert radius follows each earthquake's magnitude (alert_radius_km)."""
    if data.min_magnitude is None or not Decimal("3.0") <= data.min_magnitude <= Decimal("9.0"):
        raise ValidationFailed({"min_magnitude": "Use a magnitude from 3.0 to 9.0."})
    row = admin_config.settings()
    before = status_view(row)
    row.bmkg_enabled = data.enabled
    row.bmkg_min_magnitude = data.min_magnitude.quantize(Decimal("0.1"))
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "min_magnitude")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.bmkg_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return row
