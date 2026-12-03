"""Nearby hospitals, police and fire stations from OpenStreetMap's Overpass API (OVERPASS_URL):
the fallback of services/ra/nearby.py, used without a Geoapify key or when Geoapify fails.

One query for the three kinds around a position: `nwr` elements tagged `amenity=hospital`,
`amenity=police` or `amenity=fire_station`. The public server is shared and often busy; its
usage policy asks every call to say who asks (OVERPASS_USER_AGENT).
"""

from __future__ import annotations

import urllib.parse
from urllib.request import Request, urlopen

from flask import current_app

from . import fetch
from .places import ADDRESS_LIMIT, NAME_TAGS, PHONE_TAGS, place, tag

# The contact kinds and the OpenStreetMap amenity each is.
AMENITIES = {"hospital": "hospital", "police": "police", "fire_brigade": "fire_station"}
MAX_BYTES = 10 * 1024 * 1024


def query_for(latitude: float, longitude: float, radius_m: int) -> str:
    """One Overpass QL query for the three kinds around a position."""
    around = f"(around:{radius_m},{latitude:.4f},{longitude:.4f})"
    parts = "".join(f'nwr["amenity"="{amenity}"]{around};' for amenity in AMENITIES.values())
    return f"[out:json][timeout:25];({parts});out center tags;"


def search(latitude: float, longitude: float, radius_m: int, seconds: float) -> list[dict]:
    """The places around a position, waiting `seconds` at most. Raises fetch.Failed."""
    url = current_app.config["OVERPASS_URL"]
    if not url.startswith("https://"):
        raise fetch.Failed("OVERPASS_URL must be an https:// address", retry=False)
    request = Request(  # noqa: S310 (https only, checked above)
        url,
        data=urllib.parse.urlencode({"data": query_for(latitude, longitude, radius_m)}).encode(
            "utf-8"
        ),
        headers={
            "User-Agent": current_app.config["OVERPASS_USER_AGENT"],
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    answer = fetch.read_json(urlopen, request, seconds, MAX_BYTES)
    # A query that ran out of time or memory answers 200 with a remark and part of the places.
    remark = str(answer.get("remark") or "")
    if "runtime error" in remark.lower():
        raise fetch.Failed(remark[:200])
    elements = answer.get("elements")
    if not isinstance(elements, list):
        raise fetch.Failed("the answer is not the expected JSON")
    return parse(elements)


def _address(tags: dict) -> str:
    """ "Jl. Sehat 1, Gunung, Jakarta Selatan 12120" from the addr:* tags present."""
    street = " ".join(filter(None, (tag(tags, "addr:street"), tag(tags, "addr:housenumber"))))
    district = tag(tags, "addr:subdistrict", "addr:district")
    city = " ".join(filter(None, (tag(tags, "addr:city"), tag(tags, "addr:postcode"))))
    return ", ".join(filter(None, (street, district, city)))[:ADDRESS_LIMIT]


def parse(elements: list) -> list[dict]:
    """The places of an Overpass answer that have a name and a position. A phone or address
    OpenStreetMap doesn't have stays empty."""
    kinds = {amenity: kind for kind, amenity in AMENITIES.items()}
    places = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags") or {}
        # A node has its own position; a way or relation the centre asked for.
        position = element if "lat" in element else element.get("center") or {}
        found = place(
            kind=kinds.get(str(tags.get("amenity"))),
            name=tag(tags, *NAME_TAGS),
            phone=tag(tags, *PHONE_TAGS),
            address=_address(tags),
            latitude=position.get("lat"),
            longitude=position.get("lon"),
            osm_type=element.get("type"),
            osm_id=element.get("id"),
        )
        if found:
            places.append(found)
    return places
