"""Indonesia's administrative regions for a building's address: province, city (regency),
district, village, postal code and boundary.

Source: emsifa's open "API Wilayah Indonesia", version 2
(https://www.emsifa.com/api-wilayah-indonesia/), static JSON files without a key. The server
reads it, never the browser, and keeps each answer for 30 days in `ra_wilayah_cache`, so the
list survives a restart and still answers (with the older copy) when the source is down. Fill the
cache ahead of time with `flask ra sync-wilayah`.

Field names, as read from the live answers on 1 Dec 2026 (base `.../v2`). Every answer is
`{"data": ..., "meta": {"level": 1-4, "updated_at": "YYYY-MM-DD"}}`. Codes are Kemendagri's:
province "31", regency "31.74", district "31.74.07", village "31.74.07.1001".

- `/provinces.json`, `/regencies/{province}.json`: a list of `id`, `name`, `capital`, `lat`,
  `lng`, `elv`, `tz`, `population`, `total_area`, `has_path`.
- `/districts/{regency}.json`: a list of `id`, `name`, `lat`, `lng`, `has_path`. (With a
  district's own code the same path answers that one district instead.)
- `/villages/{district}.json`: a list of `id`, `name`, `postal_code`, `lat`, `lng`,
  `has_path`.
- `/postal-codes/{code}.json`: a list of the villages sharing the code: `id`, `name`,
  `postal_code`, `has_path` (false here even when a boundary exists), `province`, `regency` and
  `district`, each `{id, name, has_path}`; no coordinates. An unknown code is a 404.
- `/paths/{region}.json`: `{"id": ..., "path": ...}`, the boundary as `[latitude, longitude]`
  points: a list of rings, or for a region in several parts (islands) a list of polygons, each a
  list of rings.

Names come in title case with the long official words ("Daerah Khusus Ibukota Jakarta", "Kota
Administrasi Jakarta Selatan"); `readable` shortens them to the form people write and the reports
show ("DKI Jakarta", "Kota Jakarta Selatan").
"""

from __future__ import annotations

import json
import re
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.request import Request, urlopen

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import RaWilayahCache
from ..sanitize import clean_text
from . import fetch

KEEP = timedelta(days=30)
USER_AGENT = "BCM-Tools/1.0 (business continuity; region list)"
UNAVAILABLE = "The region list can't be reached right now."
# The largest answer read: a province's boundary is a few megabytes.
MAX_BYTES = 20 * 1024 * 1024
# `flask ra sync-wilayah` stops after this many failures in a row: the source is down.
GIVE_UP_AFTER = 5
PROVINCE = re.compile(r"\d{2}")
REGENCY = re.compile(r"\d{2}\.\d{2}")
DISTRICT = re.compile(r"\d{2}\.\d{2}\.\d{2}")
VILLAGE = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{4}")
POSTAL_CODE = re.compile(r"\d{5}")
ROMAN = re.compile(r"[IVXL]+")
# The long official words and the short form people write.
SHORT_FORMS = (
    (re.compile(r"^daerah khusus(?: ibukota)?\b", re.I), "DKI"),
    (re.compile(r"^daerah istimewa\b", re.I), "DI"),
    (re.compile(r"^dki(?= jakarta\b)", re.I), "DKI"),
    (re.compile(r"^di(?= yogyakarta\b)", re.I), "DI"),
    (re.compile(r"^kota (?:administrasi|adm\.?)(?= )", re.I), "Kota"),
    (re.compile(r"^(?:kabupaten|kab\.) (?:administrasi|adm\.?)(?= )", re.I), "Kabupaten"),
)


class Unavailable(Exception):
    """The source can't be read and nothing is cached."""


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def readable(name: object) -> str:
    """A region's name as people write it: title case when the source sends capitals, and
    "DKI Jakarta", "DI Yogyakarta", "Kota Jakarta Selatan" for the long official names."""
    text = " ".join(clean_text(str(name or "")).split())
    if text.isupper():
        text = " ".join(
            word if ROMAN.fullmatch(word) else "-".join(p.capitalize() for p in word.split("-"))
            for word in text.split(" ")
        )
    for pattern, short in SHORT_FORMS:
        text = pattern.sub(short, text)
    return text[:255]


# --- reading the source ------------------------------------------------------------------------


def _fetch(path: str) -> Any:
    """The `data` of `<base>/<path>.json`, None when the source has no such file."""
    base = current_app.config["WILAYAH_BASE_URL"]
    if not base.startswith("https://"):
        raise ValueError("WILAYAH_BASE_URL must be an https:// address.")
    request = Request(  # noqa: S310 (https only, checked above)
        f"{base}/{path}.json",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        seconds = current_app.config["WILAYAH_TIMEOUT_SECONDS"]
        body = fetch.read(urlopen, request, seconds, MAX_BYTES)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise RuntimeError(f"HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError(str(getattr(error, "reason", error))) from error
    if len(body) > MAX_BYTES:
        raise RuntimeError("the answer is too large")
    try:
        return json.loads(body)["data"]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("the answer is not the expected JSON") from error


def _store(path: str, data: Any) -> None:
    db.session.merge(RaWilayahCache(path=path, data=data, fetched_at=now()))
    try:
        db.session.commit()
    except IntegrityError:
        # Another request kept the same answer first.
        db.session.rollback()


def _load(path: str, parse: Callable[[Any], Any]) -> Any:
    """Read the source and keep the answer. RuntimeError when it can't be read."""
    answer = _fetch(path)
    if answer is None:
        return None
    try:
        data = parse(answer)
    except (KeyError, TypeError, ValueError, IndexError) as error:
        raise RuntimeError("the answer is not the expected shape") from error
    _store(path, data)
    return data


def _cached(path: str, parse: Callable[[Any], Any]) -> Any:
    """The answer for `path`: the cached one for 30 days, then read again. An older copy still
    answers while the source is down. None when the source has no such region."""
    row = db.session.get(RaWilayahCache, path)
    if row is not None and now() - row.fetched_at < KEEP:
        return row.data
    try:
        return _load(path, parse)
    except RuntimeError as error:
        current_app.logger.warning("Region list not read (%s): %s", path, error)
        if row is not None:
            return row.data
        raise Unavailable(UNAVAILABLE) from error


# --- what each answer holds --------------------------------------------------------------------


def _code(pattern: re.Pattern, value: object) -> str:
    text = str(value)
    if not pattern.fullmatch(text):
        raise ValueError(f"Not a region code: {text[:20]}")
    return text


def _named(pattern: re.Pattern) -> Callable[[Any], list[dict]]:
    def parse(data: Any) -> list[dict]:
        items = [{"id": _code(pattern, row["id"]), "name": readable(row["name"])} for row in data]
        return sorted(items, key=lambda item: item["name"].casefold())

    return parse


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _postal(value: object) -> str | None:
    text = str(value or "").strip()
    return text if POSTAL_CODE.fullmatch(text) else None


def _villages(data: Any) -> list[dict]:
    items = [
        {
            "id": _code(VILLAGE, row["id"]),
            "name": readable(row["name"]),
            "postal_code": _postal(row.get("postal_code")),
            "lat": _number(row.get("lat")),
            "lng": _number(row.get("lng")),
        }
        for row in data
    ]
    return sorted(items, key=lambda item: item["name"].casefold())


def _sharing(data: Any) -> list[dict]:
    def ref(row: dict, pattern: re.Pattern) -> dict:
        return {"id": _code(pattern, row["id"]), "name": readable(row["name"])}

    return [
        {
            "id": _code(VILLAGE, row["id"]),
            "name": readable(row["name"]),
            "postal_code": _postal(row.get("postal_code")),
            "province": ref(row["province"], PROVINCE),
            "regency": ref(row["regency"], REGENCY),
            "district": ref(row["district"], DISTRICT),
        }
        for row in data
    ]


def _rings(path: Any) -> list[list[list[float]]]:
    """Every ring of a boundary, however deeply the source nests it."""
    if not isinstance(path, list) or not path:
        return []
    first = path[0]
    if isinstance(first, list) and first and isinstance(first[0], (int, float)):
        return [[[float(point[0]), float(point[1])] for point in path]]
    return [ring for part in path for ring in _rings(part)]


def _boundary(data: Any) -> dict:
    return {"id": str(data["id"]), "polygons": _rings(data["path"])}


# --- the lookups -------------------------------------------------------------------------------


def provinces() -> list[dict]:
    found = _cached("provinces", _named(PROVINCE))
    if found is None:
        # The one file that always exists: its absence is the source being wrong.
        raise Unavailable(UNAVAILABLE)
    return found


def regencies(province: str) -> list[dict] | None:
    """The cities and regencies of a province; None for a code that doesn't exist."""
    if not PROVINCE.fullmatch(province):
        return None
    return _cached(f"regencies/{province}", _named(REGENCY))


def districts(regency: str) -> list[dict] | None:
    if not REGENCY.fullmatch(regency):
        return None
    return _cached(f"districts/{regency}", _named(DISTRICT))


def villages(district: str) -> list[dict] | None:
    if not DISTRICT.fullmatch(district):
        return None
    return _cached(f"villages/{district}", _villages)


def postal_code(code: str) -> list[dict]:
    """The villages sharing a postal code; none for a code nothing uses."""
    if not POSTAL_CODE.fullmatch(code):
        return []
    return _cached(f"postal-codes/{code}", _sharing) or []


def boundary(region: str) -> dict | None:
    """The outline of a province, regency, district or village; None when there is none."""
    if not any(p.fullmatch(region) for p in (PROVINCE, REGENCY, DISTRICT, VILLAGE)):
        return None
    return _cached(f"paths/{region}", _boundary)


# --- filling the cache ahead of time -----------------------------------------------------------


@dataclass
class SyncResult:
    provinces: int = 0
    regencies: int = 0
    districts: int = 0
    read: int = 0
    errors: list[str] = field(default_factory=list)
    gave_up: bool = False


def sync(force: bool = False) -> SyncResult:
    """Read the provinces, each province's cities and each city's districts into the cache. An
    answer younger than 30 days is kept as it is unless `force`. Stops after several failures in
    a row."""
    result = SyncResult()
    failures = 0

    def read(path: str, parse: Callable[[Any], Any]) -> list[dict]:
        nonlocal failures
        if result.gave_up:
            return []
        row = db.session.get(RaWilayahCache, path)
        if row is not None and not force and now() - row.fetched_at < KEEP:
            return cast(list[dict], row.data)
        try:
            data = _load(path, parse)
            if data is None:
                raise RuntimeError("not found")
        except RuntimeError as error:
            result.errors.append(f"{path}: {error}")
            failures += 1
            result.gave_up = failures >= GIVE_UP_AFTER
            return cast(list[dict], row.data) if row is not None else []
        failures = 0
        result.read += 1
        return data

    for province in read("provinces", _named(PROVINCE)):
        result.provinces += 1
        for regency in read(f"regencies/{province['id']}", _named(REGENCY)):
            result.regencies += 1
            result.districts += len(read(f"districts/{regency['id']}", _named(DISTRICT)))
    return result
