"""What the providers of nearby emergency places (services/ra/geoapify.py and overpass.py) give
back: one shape, whichever answered. Nothing is made up: a phone or address the source doesn't
have stays empty, and a place without a name is left out."""

from __future__ import annotations

import re

from ..sanitize import clean_text

# The OpenStreetMap tags a name and a phone are taken from, the first one present.
NAME_TAGS = ("name", "name:id", "official_name")
PHONE_TAGS = ("phone", "contact:phone", "emergency:phone")
OSM_TYPES = ("node", "way", "relation")
ADDRESS_LIMIT = 1000
# OpenStreetMap often has one hospital twice, as a point and as its building, a few metres
# apart. Same-named places this close are one; further apart they are two (two "Pos Polisi").
SAME_PLACE_METRES = 250
# Mappers write a hospital both ways.
ABBREVIATIONS = {"rs": "rumah sakit"}


def same_name_key(name: str) -> str:
    """A name as two records of one place are compared: case, punctuation and "RS" for "Rumah
    Sakit" aside. "RSIA …" and "RSU …" stay different hospitals."""
    words = re.sub(r"[^\w\s]", " ", name.casefold()).split()
    return " ".join(ABBREVIATIONS.get(word, word) for word in words)


def without_name(address: str, name: str) -> str:
    """The address without the place's name in front ("RS Agung, Jalan Padang, …" is "Jalan
    Padang, …"): the contact has its own name field."""
    start, rest = address[: len(name)], address[len(name) :].lstrip()
    if start.casefold() != name.casefold() or (rest and not rest.startswith(",")):
        return address
    return rest.lstrip(", ")


def tag(tags: dict, *names: str, limit: int = 255) -> str:
    """The first of `names` that holds text, cleaned, on one line."""
    for name in names:
        value = tags.get(name)
        if isinstance(value, str) and (text := " ".join(clean_text(value).split())):
            return text[:limit]
    return ""


def place(
    *,
    kind: str | None,
    name: str,
    phone: str,
    address: str,
    latitude: object,
    longitude: object,
    osm_type: object = None,
    osm_id: object = None,
    place_id: str | None = None,
    distance_m: float | None = None,
) -> dict | None:
    """A place with a kind, a name, a position and something to know it by (its OpenStreetMap
    element, else the provider's own id), or None."""
    if (
        kind is None
        or not name
        or not isinstance(latitude, (int, float))
        or not isinstance(longitude, (int, float))
    ):
        return None
    known = osm_type in OSM_TYPES and isinstance(osm_id, int)
    if not known and not place_id:
        return None
    return {
        "kind": kind,
        "name": name,
        "phone": phone,
        "address": address,
        "latitude": float(latitude),
        "longitude": float(longitude),
        "osm_type": osm_type if known else None,
        "osm_id": osm_id if known else None,
        "place_id": place_id,
        "distance_m": distance_m,
    }
