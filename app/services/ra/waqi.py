"""The World Air Quality Index project (WAQI, aqicn.org), a second source of air quality for
the building map, next to OpenAQ (services/ra/air_quality.py).

- The stations over the pinned buildings are read live from WAQI's station list (`map/bounds`,
  every network), each with its AQI. A station's area is a circle of waqi_radius_km (Sites
  configuration > Past disasters). A building inside it goes with its nearest station, and is
  affected when that station's AQI is waqi_threshold or more.
- One station's details (pollutants, sources, the path its widget takes) are read from its feed.
- WAQI's terms don't allow its data to be kept as cached or archived data, so nothing read from
  WAQI is stored. WAQI and the station's original sources must be credited wherever it is shown.

Needs a free token (aqicn.org/data-platform/token). Without one, WAQI is off.
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from decimal import Decimal

from flask import current_app

from ...extensions import db
from ...models import RaLocation, User
from ..admin import audit
from . import admin_config
from .crisis import distance_m, now, pin, pinned_locations

DEFAULT_API_URL = "https://api.waqi.info"
USER_AGENT = "BCM-Tools/1.0 (business continuity; air quality)"
STATION_PAGE = "https://aqicn.org/city/"
SOURCE = "World Air Quality Index Project"
SOURCE_URL = "https://waqi.info"
KM_PER_DEGREE = 111.32
# US EPA's AQI bands, the scale WAQI's numbers use.
BANDS = (
    (50, "good", "Good"),
    (100, "moderate", "Moderate"),
    (150, "sensitive", "Unhealthy for sensitive groups"),
    (200, "unhealthy", "Unhealthy"),
    (300, "very_unhealthy", "Very unhealthy"),
    (None, "hazardous", "Hazardous"),
)
POLLUTANTS = {
    "pm25": "PM2.5",
    "pm10": "PM10",
    "o3": "O₃",
    "no2": "NO₂",
    "so2": "SO₂",
    "co": "CO",
}


class WaqiUnavailable(Exception):
    """WAQI couldn't be read (refused, down)."""


def token() -> str:
    return (current_app.config.get("WAQI_TOKEN") or "").strip()


def band(aqi: int | None) -> dict | None:
    if aqi is None:
        return None
    for top, code, label in BANDS:
        if top is None or aqi <= top:
            return {"code": code, "label": label}
    return None


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _aqi(value) -> int | None:
    number = _number(value)
    return round(number) if number is not None else None


def _get(path: str, params: dict | None = None):
    base = (current_app.config.get("WAQI_API_URL") or DEFAULT_API_URL).rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("WAQI_API_URL must be an https:// address.")
    query = urllib.parse.urlencode({**(params or {}), "token": token()}, safe=",")
    request = urllib.request.Request(  # noqa: S310 (https only, checked above)
        f"{base}{path}?{query}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    timeout = current_app.config.get("WAQI_TIMEOUT_SECONDS", 10)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise WaqiUnavailable(f"WAQI answered HTTP {error.code}.") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise WaqiUnavailable("WAQI couldn't be reached.") from None
    if body.get("status") != "ok":
        detail = body.get("data") if isinstance(body.get("data"), str) else "an error"
        if detail in ("Invalid key", "Unknown key"):
            raise WaqiUnavailable("WAQI refused the token. Check WAQI_TOKEN.")
        raise WaqiUnavailable(f"WAQI answered with {detail}.")
    return body.get("data")


def _measured_at(value) -> str | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace(" ", "T")).isoformat()
    except ValueError:
        return None


# --- settings (Sites configuration > Past disasters) -------------------------------------------


def settings_view(row=None) -> dict:
    row = row or admin_config.settings()
    return {
        "configured": bool(token()),
        "radius_km": float(row.waqi_radius_km),
        "threshold": int(row.waqi_threshold),
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


def set_settings(data, actor: User | None) -> dict:
    """The area around a station and the AQI from which a building inside it is affected."""
    row = admin_config.settings()
    before = settings_view(row)
    row.waqi_radius_km = Decimal(str(round(data.radius_km, 1)))
    row.waqi_threshold = data.threshold
    row.updated_by = actor
    db.session.flush()
    after = settings_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("radius_km", "threshold")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.waqi_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after


# --- the stations over the buildings -----------------------------------------------------------


def _bounds(places: list[RaLocation], radius_km: float) -> str:
    """The pinned places' box, widened by a station's area so a station just outside still
    counts: south, west, north, east."""
    lats = [float(place.latitude) for place in places]
    lngs = [float(place.longitude) for place in places]
    pad_lat = radius_km / KM_PER_DEGREE
    middle = math.radians((min(lats) + max(lats)) / 2)
    pad_lng = radius_km / (KM_PER_DEGREE * max(math.cos(middle), 0.1))
    south, north = max(min(lats) - pad_lat, -90.0), min(max(lats) + pad_lat, 90.0)
    west, east = max(min(lngs) - pad_lng, -180.0), min(max(lngs) + pad_lng, 180.0)
    return ",".join(f"{value:.4f}" for value in (south, west, north, east))


def _station(item: dict) -> dict | None:
    lat, lng = _number(item.get("lat")), _number(item.get("lon"))
    if lat is None or lng is None or item.get("uid") is None:
        return None
    aqi = _aqi(item.get("aqi"))
    info = item.get("station") or {}
    return {
        "id": int(item["uid"]),
        "name": info.get("name"),
        "latitude": lat,
        "longitude": lng,
        "aqi": aqi,
        "band": band(aqi),
        "measured_at": _measured_at(info.get("time")),
        "places": [],
        "affected": False,
    }


def report() -> dict:
    """WAQI's stations over the pinned buildings in service, read live, the worst first, with
    the buildings in each station's area and which of them are affected. Not stored."""
    settings = admin_config.settings()
    radius_km = float(settings.waqi_radius_km)
    threshold = int(settings.waqi_threshold)
    base = {
        "enabled": bool(token()),
        "radius_km": radius_km,
        "threshold": threshold,
        "read_at": now().isoformat() + "Z",
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "stations": [],
        "places": [],
        "message": None,
    }
    if not token():
        return {**base, "message": "WAQI isn't set up."}
    places = pinned_locations()
    if not places:
        return {**base, "message": "No building or branch in service is pinned on the map."}
    data = _get("/v2/map/bounds", {"latlng": _bounds(places, radius_km), "networks": "all"})
    stations = [row for row in (_station(item) for item in data or []) if row]
    rated = [row for row in stations if row["aqi"] is not None]
    rows = []
    for place in places:
        lat, lng = pin(place)
        nearest = None
        for station in rated:
            km = distance_m(lat, lng, station["latitude"], station["longitude"]) / 1000
            if km <= radius_km and (nearest is None or km < nearest[1]):
                nearest = (station, km)
        if nearest is None:
            continue
        station, km = nearest
        affected = station["aqi"] >= threshold
        station["places"].append({"id": place.id, "distance_km": round(km, 1)})
        station["affected"] = station["affected"] or affected
        rows.append(
            {
                "location_id": place.id,
                "station_id": station["id"],
                "distance_km": round(km, 1),
                "aqi": station["aqi"],
                "affected": affected,
            }
        )
    for station in stations:
        station["places"].sort(key=lambda row: row["distance_km"])
    stations.sort(key=lambda row: (row["aqi"] is None, -(row["aqi"] or 0), row["name"] or ""))
    rows.sort(key=lambda row: (-row["aqi"], row["distance_km"]))
    return {**base, "stations": stations, "places": rows}


# --- one station -------------------------------------------------------------------------------


def _widget_city(data: dict) -> str | None:
    """What WAQI's widget takes as `city`: the station's path on aqicn.org, or its id."""
    url = ((data.get("city") or {}).get("url") or "").strip()
    if url.startswith(STATION_PAGE):
        path = url[len(STATION_PAGE) :].strip("/")
        if path:
            return path
    idx = data.get("idx")
    return f"@{idx}" if idx is not None else None


def station(uid: int) -> dict:
    """One station as it is now, from its feed: what its widget needs, each pollutant and the
    sources to credit. Not stored."""
    if not token():
        return {"enabled": False, "station": None, "message": "WAQI isn't set up."}
    data = _get(f"/feed/@{uid}/") or {}
    city = data.get("city") or {}
    geo = city.get("geo") or []
    aqi = _aqi(data.get("aqi"))
    readings = data.get("iaqi") or {}
    pollutants = [
        {"code": code, "label": label, "value": _number(readings[code].get("v"))}
        for code, label in POLLUTANTS.items()
        if isinstance(readings.get(code), dict) and _number(readings[code].get("v")) is not None
    ]
    dominant = data.get("dominentpol") or None
    return {
        "enabled": True,
        "message": None,
        "station": {
            "id": data.get("idx", uid),
            "name": city.get("name"),
            "url": city.get("url"),
            "widget_city": _widget_city(data),
            "latitude": _number(geo[0]) if len(geo) == 2 else None,
            "longitude": _number(geo[1]) if len(geo) == 2 else None,
        },
        "aqi": aqi,
        "band": band(aqi),
        "dominant": POLLUTANTS.get(dominant, dominant),
        "pollutants": pollutants,
        "read_at": _measured_at((data.get("time") or {}).get("iso")),
        "attributions": [
            {"name": item.get("name"), "url": item.get("url")}
            for item in data.get("attributions") or []
            if item.get("name")
        ],
    }
