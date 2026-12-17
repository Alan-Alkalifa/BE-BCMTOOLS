"""Nearby hospitals, police and fire stations from the Geoapify Places API (GEOAPIFY_URL), a
hosted API on OpenStreetMap data: the first source of services/ra/nearby.py when
GEOAPIFY_API_KEY is set. The free plan allows 3,000 credits a day and 5 requests a second; a
request for up to 20 places costs one credit. It requires "Powered by Geoapify" and
OpenStreetMap's credit wherever the places show.

**One request per kind** (3 credits a lookup). In a real search around central Jakarta
(-6.2088, 106.8456, 5 km, 1 Dec 2026) one request for the three kinds together gave 7 hospitals,
2 police stations and no fire station at `limit=9`: the commonest kind fills the limit. Each
request asks for three times the places shown per kind, 20 at most (one credit), because places
without a name are left out.

**Field names**, as read from real answers on 1 Dec 2026 (a trimmed one is in
tests/data/geoapify_places_jakarta.json). A GeoJSON FeatureCollection; each feature's
`properties`:

- `name` (absent for some places), `lat`, `lon`, `distance` (metres from the `bias` point),
  `place_id` (60 to 180 hexadecimal characters);
- `formatted` (the whole address, starting with the name), `address_line1`, `address_line2`,
  `street`, `housenumber`, `suburb`, `village`, `city`, `postcode`;
- `categories`, e.g. ["healthcare", "healthcare.hospital"];
- the phone: `contact.phone`; also among the OpenStreetMap tags in `datasource.raw`: `phone`,
  `emergency:phone` (and `contact:phone` where a mapper used it). Several numbers are one text
  separated by ";";
- the OpenStreetMap element: `datasource.raw.osm_id` (a number) and `datasource.raw.osm_type`,
  one letter: "n", "w" or "r";
- more name tags in `datasource.raw`: `name`, `name:id` (and `official_name`);
- `datasource.attribution`, `.license`, `.url`: OpenStreetMap, ODbL.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable
from urllib.request import Request, urlopen

from flask import current_app

from . import fetch
from .places import ADDRESS_LIMIT, PHONE_TAGS, place, tag

# Geoapify's categories and the contact kind each is.
CATEGORIES = {
    "healthcare.hospital": "hospital",
    "service.police": "police",
    "service.fire_station": "fire_brigade",
}
OSM_LETTERS = {"n": "node", "w": "way", "r": "relation"}
# One credit covers up to 20 places.
MAX_LIMIT = 20
MAX_BYTES = 5 * 1024 * 1024
USER_AGENT = "BCM-Tools/1.0 (business continuity; emergency contacts)"
# "geoapify:<place_id>" must fit the contact's reference column.
PLACE_ID = re.compile(r"[0-9A-Za-z_-]{1,240}")


def _request(
    url: str, key: str, category: str, latitude: float, longitude: float, radius_m: int, limit: int
) -> Request:
    # Geoapify takes the longitude first.
    position = f"{longitude:.4f},{latitude:.4f}"
    query = urllib.parse.urlencode(
        {
            "categories": category,
            "filter": f"circle:{position},{radius_m}",
            "bias": f"proximity:{position}",
            "limit": limit,
            "lang": "id",
            "apiKey": key,
        },
        safe=",:",
    )
    return Request(  # noqa: S310 (https only, checked by the caller)
        f"{url}?{query}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )


def search(
    latitude: float,
    longitude: float,
    radius_m: int,
    per_kind: int,
    seconds: Callable[[], float],
    answered: Callable[[], None],
    credit: Callable[[int], None] | None = None,
) -> list[dict]:
    """The places around a position, one request per kind. `seconds()` is how long the next
    request may take; `answered()` is called for each one that answered, and `credit(places)` with
    the number of places it gave (what it cost in credits). Raises fetch.Refused (a key refused)
    or fetch.Failed, never naming the address (it carries the key)."""
    url = current_app.config["GEOAPIFY_URL"]
    key = current_app.config["GEOAPIFY_API_KEY"]
    if not url.startswith("https://"):
        raise fetch.Failed("GEOAPIFY_URL must be an https:// address", retry=False)
    found: dict[str, dict] = {}
    for category in CATEGORIES:
        request = _request(
            url, key, category, latitude, longitude, radius_m, min(per_kind * 3, MAX_LIMIT)
        )
        try:
            answer = fetch.read_json(urlopen, request, seconds(), MAX_BYTES)
        except fetch.Refused:
            raise
        except fetch.Failed as error:
            # No reason should hold the key; make sure none reaches a log.
            raise fetch.Failed(str(error).replace(key, "***"), error.retry) from None
        features = answer.get("features")
        if not isinstance(features, list):
            raise fetch.Failed("the answer is not the expected JSON")
        answered()
        if credit is not None:
            credit(len(features))
        for item in parse(features):
            found.setdefault(item["place_id"] or f"{item['osm_type']}/{item['osm_id']}", item)
    return list(found.values())


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def parse(features: list) -> list[dict]:
    """The hospitals, police and fire stations among the features that have a name and a
    position. A phone or address Geoapify doesn't give stays empty."""
    places = []
    for feature in features:
        properties = _dict(_dict(feature).get("properties"))
        categories = properties.get("categories")
        categories = categories if isinstance(categories, list) else []
        raw = _dict(_dict(properties.get("datasource")).get("raw"))
        phone = tag(_dict(properties.get("contact")), "phone") or tag(raw, *PHONE_TAGS)
        address = tag(properties, "formatted", limit=ADDRESS_LIMIT) or ", ".join(
            filter(None, (tag(properties, "address_line1"), tag(properties, "address_line2")))
        )
        osm_id = raw.get("osm_id")
        place_id = properties.get("place_id")
        website = tag(_dict(properties.get("contact")), "website") or tag(raw, "website", limit=500)
        distance = properties.get("distance")
        item = place(
            kind=next((CATEGORIES[name] for name in CATEGORIES if name in categories), None),
            name=tag(properties, "name") or tag(raw, "name:id", "official_name"),
            phone=phone,
            address=address,
            latitude=properties.get("lat"),
            longitude=properties.get("lon"),
            osm_type=OSM_LETTERS.get(str(raw.get("osm_type")), raw.get("osm_type")),
            osm_id=osm_id if isinstance(osm_id, int) and osm_id > 0 else None,
            place_id=place_id
            if isinstance(place_id, str) and PLACE_ID.fullmatch(place_id)
            else None,
            distance_m=distance if isinstance(distance, int | float) else None,
            website=website[:500] if website.lower().startswith(("http://", "https://")) else "",
        )
        if item:
            places.append(item)
    return places


# --- every place of a city (services/ra/emergency_places.py) ------------------------------------


def credits_for(places: int) -> int:
    """What an answer costs: one credit for every 20 places, one at least."""
    return max(1, -(-places // MAX_LIMIT))


def _get(url: str, params: dict, seconds: float, key: str) -> dict:
    """One answer of Geoapify as a JSON object, never naming the address (it carries the key)."""
    if not url.startswith("https://"):
        raise fetch.Failed("the Geoapify address must be an https:// address", retry=False)
    query = urllib.parse.urlencode({**params, "apiKey": key}, safe=",:")
    request = Request(  # noqa: S310 (https only, checked above)
        f"{url}?{query}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        return fetch.read_json(urlopen, request, seconds, MAX_BYTES)
    except fetch.Refused:
        raise
    except fetch.Failed as error:
        raise fetch.Failed(str(error).replace(key, "***"), error.retry, error.wait) from None


# What a geocoding answer may be to count as the city's boundary.
BOUNDARIES = ("city", "county", "state_district", "district", "suburb", "state")


def geocode(place: str, seconds: float) -> dict | None:
    """The boundary of a city ("Kota Bandung, Jawa Barat"): {"place_id", "bbox"}. When the best
    match is no boundary it has no place to filter by: `place_id` is then None and its bbox is
    used. None when Geoapify knows no such city. One credit."""
    config = current_app.config
    answer = _get(
        config["GEOAPIFY_GEOCODE_URL"],
        {
            "text": f"{place}, Indonesia",
            "type": "city",
            "filter": "countrycode:id",
            "format": "json",
            "lang": "id",
            "limit": 5,
        },
        seconds,
        config["GEOAPIFY_API_KEY"],
    )
    results = [item for item in _list(answer.get("results")) if isinstance(item, dict)]
    best = next(
        (
            item
            for item in results
            if item.get("result_type") in BOUNDARIES and _place_id(item.get("place_id"))
        ),
        results[0] if results else None,
    )
    if best is None:
        return None
    box = _dict(best.get("bbox"))
    bbox = {key: box.get(key) for key in ("lon1", "lat1", "lon2", "lat2")}
    usable = all(isinstance(value, int | float) for value in bbox.values())
    place_id = _place_id(best.get("place_id")) if best.get("result_type") in BOUNDARIES else None
    if place_id is None and not usable:
        return None
    return {"place_id": place_id, "bbox": bbox if usable else None}


def find_address(text: str, seconds: float, limit: int = 5) -> list[dict]:
    """Where an address is, for a building's map pin: up to `limit` matches in Indonesia, each
    {"label", "lat", "lng"}. One credit."""
    config = current_app.config
    answer = _get(
        config["GEOAPIFY_GEOCODE_URL"],
        {
            "text": f"{text}, Indonesia",
            "filter": "countrycode:id",
            "format": "json",
            "lang": "id",
            "limit": limit,
        },
        seconds,
        config["GEOAPIFY_API_KEY"],
    )
    found = []
    for item in _list(answer.get("results")):
        if not isinstance(item, dict):
            continue
        lat, lng = item.get("lat"), item.get("lon")
        if not (isinstance(lat, int | float) and isinstance(lng, int | float)):
            continue
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            continue
        label = str(item.get("formatted") or "").strip()[:ADDRESS_LIMIT]
        found.append({"label": label or f"{lat:.6f}, {lng:.6f}", "lat": lat, "lng": lng})
    return found


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _place_id(value: object) -> str | None:
    return value if isinstance(value, str) and PLACE_ID.fullmatch(value) else None


def city_page(boundary: dict, offset: int, limit: int, seconds: float) -> tuple[list[dict], int]:
    """One page of the hospitals, police and fire stations inside a city's boundary: (the
    places, the features Geoapify gave, which costs credits_for(features))."""
    config = current_app.config
    if boundary.get("place_id"):
        where = f"place:{boundary['place_id']}"
    else:
        box = boundary["bbox"]
        where = f"rect:{box['lon1']},{box['lat1']},{box['lon2']},{box['lat2']}"
    answer = _get(
        config["GEOAPIFY_URL"],
        {
            "categories": ",".join(CATEGORIES),
            "filter": where,
            "limit": limit,
            "offset": offset,
            "lang": "id",
        },
        seconds,
        config["GEOAPIFY_API_KEY"],
    )
    features = answer.get("features")
    if not isinstance(features, list):
        raise fetch.Failed("the answer is not the expected JSON")
    return parse(features), len(features)
