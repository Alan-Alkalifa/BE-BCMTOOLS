"""The World Air Quality Index project (WAQI, aqicn.org), a second source of air quality for
the building map, next to OpenAQ (services/ra/air_quality.py).

- The stations of one area (AREAS, Jakarta by default, up to the whole of Indonesia in
  WAQI_BOUNDS) are read live from WAQI's station list (`map/bounds`, every network), each with
  its AQI. A large area is read in parts, at the same time, so it doesn't come back cut short.
  A station's area is a circle of waqi_radius_km (Sites configuration > Past disasters). A
  building inside it goes with its nearest station, and is affected when that station's AQI is
  waqi_threshold or more.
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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import User
from ..admin import audit
from . import admin_config
from .crisis import distance_m, now, pin, pinned_locations

DEFAULT_API_URL = "https://api.waqi.info"
USER_AGENT = "BCM-Tools/1.0 (business continuity; air quality)"
STATION_PAGE = "https://aqicn.org/city/"
SOURCE = "World Air Quality Index Project"
SOURCE_URL = "https://waqi.info"
# Indonesia, with a margin: south, west, north, east. WAQI_BOUNDS can widen or narrow it.
INDONESIA_BOUNDS = "-11.2,94.7,6.3,141.1"
# The areas the building map can show, south, west, north, east. "indonesia" is WAQI_BOUNDS.
AREAS = (
    ("jakarta", "Jakarta", "-6.45,106.55,-6.05,107.10"),
    ("jabodetabek", "Jabodetabek", "-6.80,106.35,-5.90,107.30"),
    ("java", "Java", "-8.90,105.10,-5.80,114.70"),
    ("sumatra", "Sumatra", "-6.00,94.70,6.30,108.60"),
    ("kalimantan", "Kalimantan", "-4.30,108.60,4.50,119.30"),
    ("sulawesi", "Sulawesi", "-6.50,118.70,5.60,125.90"),
    ("bali_nusa_tenggara", "Bali and Nusa Tenggara", "-11.20,114.40,-7.90,127.40"),
    ("maluku_papua", "Maluku and Papua", "-9.20,124.00,4.50,141.10"),
    ("indonesia", "All of Indonesia", None),
)
DEFAULT_AREA = "jakarta"
# A large area is read in parts of at most PART_DEGREES (height, width), a few at a time.
PART_DEGREES = (6.0, 8.0)
WORKERS = 6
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


class WaqiNoData(WaqiUnavailable):
    """WAQI answered, but with an error about what was asked (e.g. a station it has no feed for)."""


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


def _client() -> dict:
    """What a request needs, read from the app now, so parts can be read on other threads."""
    base = (current_app.config.get("WAQI_API_URL") or DEFAULT_API_URL).rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("WAQI_API_URL must be an https:// address.")
    return {
        "base": base,
        "token": token(),
        "timeout": current_app.config.get("WAQI_TIMEOUT_SECONDS", 10),
    }


def _get(path: str, params: dict | None = None, client: dict | None = None):
    client = client or _client()
    query = urllib.parse.urlencode({**(params or {}), "token": client["token"]}, safe=",")
    request = urllib.request.Request(  # noqa: S310 (https only, checked in _client)
        f"{client['base']}{path}?{query}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    timeout = client["timeout"]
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
        raise WaqiNoData(f"WAQI answered with {detail}.")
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


def _box(text: str) -> tuple[float, float, float, float]:
    try:
        south, west, north, east = (float(value) for value in text.split(","))
    except ValueError:
        raise ValueError("WAQI_BOUNDS must be south,west,north,east.") from None
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("WAQI_BOUNDS must be south,west,north,east.")
    return south, west, north, east


def bounds() -> tuple[float, float, float, float]:
    """All of Indonesia: south, west, north, east (unless WAQI_BOUNDS says otherwise)."""
    return _box(current_app.config.get("WAQI_BOUNDS") or INDONESIA_BOUNDS)


def areas() -> list[dict]:
    """The areas to pick from, each with its box (south, west, north, east)."""
    return [
        {"code": code, "label": label, "bounds": list(_box(box) if box else bounds())}
        for code, label, box in AREAS
    ]


def area(code: str | None) -> dict:
    """The area asked for, Jakarta when none is. An unknown code is refused."""
    code = code or DEFAULT_AREA
    for item in areas():
        if item["code"] == code:
            return item
    known = ", ".join(item[0] for item in AREAS)
    raise ValidationFailed({"area": f"Use one of {known}."})


def _parts(area: tuple[float, float, float, float]) -> list[str]:
    """The area cut into boxes of at most PART_DEGREES, each as WAQI's latlng
    (south,west,north,east). A small area is one box."""
    south, west, north, east = area
    rows = max(1, math.ceil((north - south) / PART_DEGREES[0]))
    columns = max(1, math.ceil((east - west) / PART_DEGREES[1]))
    height, width = (north - south) / rows, (east - west) / columns
    return [
        ",".join(
            f"{value:.4f}"
            for value in (
                south + row * height,
                west + column * width,
                south + (row + 1) * height,
                west + (column + 1) * width,
            )
        )
        for row in range(rows)
        for column in range(columns)
    ]


def _stations_in(area: tuple[float, float, float, float]) -> list[dict]:
    """Every station WAQI lists in the area, from every network, each once (by uid)."""
    client = _client()

    def read(latlng: str):
        return _get("/v2/map/bounds", {"latlng": latlng, "networks": "all"}, client) or []

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        answers = list(pool.map(read, _parts(area)))
    seen: dict[int, dict] = {}
    for items in answers:
        for item in items:
            row = _station(item)
            if row and row["id"] not in seen:
                seen[row["id"]] = row
    return list(seen.values())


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


def report(area_code: str | None = None) -> dict:
    """The WAQI stations of one area (Jakarta by default), read live, the worst first, with the
    pinned buildings in service in each station's area and which of them are affected. Not
    stored."""
    chosen = area(area_code)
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
        "area": chosen,
        "areas": [{"code": item["code"], "label": item["label"]} for item in areas()],
        "stations": [],
        "places": [],
        "message": None,
    }
    if not token():
        return {**base, "message": "WAQI isn't set up."}
    stations = _stations_in(tuple(chosen["bounds"]))
    places = pinned_locations()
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
    sources to credit. Not stored. Some stations on WAQI's map come from other networks (their
    uid is negative) and have no feed: that is said, not treated as a failure."""
    if not token():
        return {"enabled": False, "station": None, "message": "WAQI isn't set up."}
    try:
        data = _get(f"/feed/@{uid}/") or {}
    except WaqiNoData:
        return {
            "enabled": True,
            "station": None,
            "message": "WAQI shows this station on its map but gives no details for it.",
        }
    if not isinstance(data, dict) or not data.get("city"):
        return {
            "enabled": True,
            "station": None,
            "message": "WAQI shows this station on its map but gives no details for it.",
        }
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
