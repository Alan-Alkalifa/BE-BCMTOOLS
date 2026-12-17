"""Master data > Historical data: every disaster record BCM Tools keeps, one source per tab, with
every column the source gives, filtered, sorted, paged and downloaded. No ratings or scores.

Tabs (TABS): BNPB's DIBI records (ra_past_disasters), BMKG earthquakes (ra_earthquakes), BMKG
weather warnings (ra_weather_warnings), GDACS alerts (ra_gdacs_events), NASA FIRMS fires (one row
per building and day, ra_firms_daily: the points themselves are kept 7 days) and the Sites app's
disasters and incidents (ra_sites_events).

The same filters work on every tab, so one place can be read across the sources:
- `q` searches the tab's text; `hazard` is an RA hazard, matched through the tab's mapping
  (Past disasters for BNPB, Sites configuration for the others).
- `province`, `city` and `building` are a place. BNPB's records name their province and regency;
  the other sources are points or areas, so a place there means a building of that place
  nearby (within the source's radius). `building` is a building's id.
- `year_from`, `year_to`: the year the record happened, in WIB.
Each tab has a `columns` list (key, label, group, kind), which the page and the download follow.

Buildings nearby are the buildings in service: for BNPB those in the record's regency or city
(dibi.regency_of, as the past-disaster suggestion), for an earthquake those within its alert
radius (bmkg.alert_radius_km), for a GDACS alert within gdacs_radius_km, for a weather warning
the buildings inside its area (weather.covers, as the Historical card), for a Sites event
the buildings it affected.
"""

from __future__ import annotations

import calendar
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import IO, Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaEarthquake,
    RaFirmsDaily,
    RaGdacsEvent,
    RaLocation,
    RaPastDisaster,
    RaSitesEvent,
    RaWeatherWarning,
)
from ..sanitize import excel_text_cell
from ..scca.workdays import LOCAL_OFFSET
from . import admin_config, bmkg, crisis, dibi, gdacs, weather

TABS = ("bnpb", "earthquakes", "weather", "gdacs", "fires", "sites")
TAB_NAMES = {
    "bnpb": "BNPB disaster records",
    "earthquakes": "BMKG earthquakes",
    "weather": "BMKG weather warnings",
    "gdacs": "GDACS disaster alerts",
    "fires": "NASA FIRMS fires",
    "sites": "BCM Sites events",
}
PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
SEARCH_LENGTH = 200
EXPORT_LIMIT = 100_000
XLSX_MIMETYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EVENT_LABELS = {"disaster": "Disaster", "incident": "Incident"}
# BMKG's warning levels, by the alert's CAP severity.
WEATHER_LEVELS = {"Moderate": "Waspada", "Severe": "Siaga", "Extreme": "Awas"}
# A FIRMS day's strongest fire (its radiative power, MW) in words.
STRENGTHS = ((Decimal(100), "Strong"), (Decimal(20), "Moderate"), (Decimal(0), "Weak"))


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    # text, number, decimal, datetime, date, long (shown with Read), yesno, level, alert, strength
    kind: str = "text"
    group: str | None = None
    sortable: bool = False
    # Only in the download (BNPB's record number, the regency code, a number shown as words).
    export_only: bool = False

    def view(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "group": self.group,
            "sortable": self.sortable,
        }


WHEN = "When and where"
WHAT = "What happened"
PEOPLE = "People"
HOUSES = "Houses"
FACILITIES = "Facilities damaged"
LAND = "Land and roads"


def _n(key: str, label: str, group: str | None = None) -> Column:
    return Column(key, label, "number", group, sortable=True)


COLUMNS: dict[str, tuple[Column, ...]] = {
    "bnpb": (
        Column("occurred_at", "Date", "datetime", WHEN, sortable=True),
        Column("regency", "Regency or city", "text", WHEN),
        Column("province", "Province", "text", WHEN),
        Column("event_type", "Type", "text", WHAT),
        Column("hazard_type", "Hazard type", "text", WHAT),
        Column("hazard", "Hazard", "text", WHAT),
        Column("is_disaster", "Counted as a disaster by BNPB", "yesno", WHAT),
        Column("event_share", "Share of the event", "decimal", WHAT, sortable=True),
        _n("deaths", "Deaths", PEOPLE),
        _n("missing", "Missing", PEOPLE),
        _n("injured", "Injured or ill", PEOPLE),
        _n("displaced", "Affected and displaced", PEOPLE),
        _n("houses_heavy", "Heavily damaged", HOUSES),
        _n("houses_moderate", "Moderately damaged", HOUSES),
        _n("houses_light", "Lightly damaged", HOUSES),
        _n("houses_damaged", "Damaged in all", HOUSES),
        _n("houses_flooded", "Flooded", HOUSES),
        _n("schools_damaged", "Schools", FACILITIES),
        _n("health_damaged", "Health facilities", FACILITIES),
        _n("worship_damaged", "Places of worship", FACILITIES),
        _n("offices_damaged", "Offices", FACILITIES),
        _n("bridges_damaged", "Bridges", LAND),
        Column("week", "Week of the year", "number", WHEN, export_only=True),
        Column("record", "BNPB record number", "text", export_only=True),
        Column("province_code", "Province code", "text", export_only=True),
        Column("regency_code", "Regency code", "text", export_only=True),
        Column("kind_code", "Hazard code at BNPB", "text", export_only=True),
    ),
    "earthquakes": (
        Column("occurred_at", "Day and time (WIB)", "datetime", sortable=True),
        Column("magnitude", "Magnitude", "decimal", sortable=True),
        Column("depth_km", "Depth (km)", "number", sortable=True),
        Column("region", "Where", "long"),
        Column("felt", "Felt in", "long"),
        Column("tsunami", "Tsunami possible", "yesno"),
        Column("latitude", "Latitude", "decimal", export_only=True),
        Column("longitude", "Longitude", "decimal", export_only=True),
    ),
    "weather": (
        Column("effective_at", "From", "datetime", sortable=True),
        Column("expires_at", "To", "datetime", sortable=True),
        Column("level", "Level", "level"),
        Column("event", "Event", "text"),
        Column("province", "Province", "text"),
        Column("places", "Places covered", "long"),
        Column("urgency", "Urgency", "text", export_only=True),
        Column("certainty", "Certainty", "text", export_only=True),
    ),
    "gdacs": (
        Column("from_at", "From", "datetime", sortable=True),
        Column("to_at", "To", "datetime", sortable=True),
        Column("hazard", "Hazard", "text"),
        Column("alert", "Alert", "alert"),
        Column("what", "What happened", "long"),
        Column("size", "Size", "text"),
        Column("country", "Country area", "text"),
        Column("alert_score", "Alert score", "decimal", export_only=True),
        Column("latitude", "Latitude", "decimal", export_only=True),
        Column("longitude", "Longitude", "decimal", export_only=True),
    ),
    "fires": (
        Column("day", "Day", "date", sortable=True),
        Column("building", "Building", "text"),
        Column("city", "City", "text"),
        _n("count", "Fires seen"),
        Column("strength", "Strongest fire", "strength"),
        Column("max_frp", "Strongest fire (MW)", "decimal", export_only=True),
    ),
    "sites": (
        Column("ref_no", "Event", "text"),
        Column("hazard", "Hazard", "text"),
        Column("type", "Type", "text"),
        Column("status", "Status", "text"),
        Column("started_at", "Started", "datetime", sortable=True),
        Column("closed_at", "Ended", "datetime", sortable=True),
        Column("description", "Description", "long"),
        Column("magnitude", "Magnitude", "decimal", export_only=True),
    ),
}


@dataclass(frozen=True)
class Filters:
    q: str | None = None
    hazard: str | None = None
    province: str | None = None
    city: str | None = None
    building: int | None = None
    years: tuple[int | None, int | None] = (None, None)
    # BNPB's own: disaster or incident, BNPB's hazard type, with or without buildings nearby.
    event_type: str | None = None
    hazard_type: str | None = None
    nearby: str | None = None
    sort: str | None = None
    order: str = "desc"

    @property
    def placed(self) -> bool:
        return bool(self.province or self.city or self.building)


def tab_arg(tab: str) -> str:
    if tab not in TABS:
        raise ValidationFailed({"tab": f"Use one of {', '.join(TABS)}."})
    return tab


def parse(tab: str, args: Mapping[str, str]) -> Filters:
    """The query string as Filters (422 with a plain message on a value it can't be)."""
    errors: dict[str, str] = {}
    years: list[int | None] = []
    for name in ("year_from", "year_to"):
        text = (args.get(name) or "").strip()
        if text and not re.fullmatch(r"\d{4}", text):
            errors[name] = "Use a year such as 2024."
        years.append(int(text) if text and name not in errors else None)
    if years[0] and years[1] and years[0] > years[1]:
        errors["year_from"] = "The first year can't be after the last."
    building = (args.get("building") or "").strip()
    if building and not re.fullmatch(r"\d{1,9}", building):
        errors["building"] = "Pick a building from the list."
    event_type = args.get("event_type") or None
    if event_type is not None and event_type not in EVENT_LABELS:
        errors["event_type"] = "Use Disaster or Incident."
    nearby = args.get("nearby") or None
    if nearby is not None and nearby not in ("with", "without"):
        errors["nearby"] = "Use with or without buildings nearby."
    sortable = {column.key for column in COLUMNS[tab] if column.sortable}
    sort = args.get("sort") or None
    if sort is not None and sort not in sortable:
        errors["sort"] = "This column can't be sorted."
    order = args.get("order") or "desc"
    if order not in ("asc", "desc"):
        errors["order"] = "Use asc or desc."
    if errors:
        raise ValidationFailed(errors)
    return Filters(
        q=(args.get("q") or "").strip()[:SEARCH_LENGTH] or None,
        hazard=(args.get("hazard") or "").strip()[:8] or None,
        province=(args.get("province") or "").strip()[:255] or None,
        city=(args.get("city") or "").strip()[:255] or None,
        building=int(building) if building and "building" not in errors else None,
        years=(years[0], years[1]),
        event_type=event_type,
        hazard_type=(args.get("hazard_type") or "").strip()[:255] or None,
        nearby=nearby,
        sort=sort,
        order=order,
    )


def page_args(args: Mapping[str, str]) -> tuple[int, int]:
    errors = {}
    found = {}
    for name, default, most, message in (
        ("page", 1, 10_000_000, "Use a page number from 1."),
        ("page_size", PAGE_SIZE, MAX_PAGE_SIZE, f"Use 1 to {MAX_PAGE_SIZE} rows a page."),
    ):
        text = args.get(name) or str(default)
        if not re.fullmatch(r"\d{1,8}", text) or not 1 <= int(text) <= most:
            errors[name] = message
        else:
            found[name] = int(text)
    if errors:
        raise ValidationFailed(errors)
    return found["page"], found["page_size"]


# --- buildings -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Side:
    """Which module's buildings a request shows: head offices or branches, and of those the ones
    the user may see (None: all)."""

    kind: str
    ids: frozenset[int] | None = None


@dataclass
class Place:
    id: int
    code: str | None
    name: str
    city: str | None
    province: str | None
    lat: float | None
    lng: float | None


def _places(side: Side) -> list[Place]:
    """The buildings in service of the side that the user may see."""
    seen = [] if side.ids is None else [RaLocation.id.in_(side.ids or {0})]
    rows = db.session.execute(
        db.select(
            RaLocation.id,
            RaLocation.code,
            RaLocation.name,
            RaLocation.city,
            RaLocation.province,
            RaLocation.latitude,
            RaLocation.longitude,
        )
        .where(
            RaLocation.in_service,
            RaLocation.deleted_at.is_(None),
            RaLocation.kind == side.kind,
            *seen,
        )
        .order_by(RaLocation.name, RaLocation.id)
    )
    return [
        Place(
            row.id,
            row.code,
            row.name,
            row.city,
            row.province,
            float(row.latitude) if row.latitude is not None else None,
            float(row.longitude) if row.longitude is not None else None,
        )
        for row in rows
    ]


def _same(a: str | None, b: str | None) -> bool:
    return bool(a and b) and dibi.regency_key(a) == dibi.regency_key(b)


def _in_place(place: Place, filters: Filters) -> bool:
    if filters.building and place.id != filters.building:
        return False
    if filters.province and not _same(place.province, filters.province):
        return False
    return not (filters.city and not _same(place.city, filters.city))


def _scope(places: list[Place], filters: Filters) -> list[Place] | None:
    """The buildings the place filters name (None: no place filter)."""
    if not filters.placed:
        return None
    return [place for place in places if _in_place(place, filters)]


def _within(
    lat, lng, radius_km: float, places: Iterable[Place]
) -> list[tuple[Place, float | None]]:
    found: list[tuple[Place, float | None]] = []
    if lat is None or lng is None:
        return found
    lat, lng = float(lat), float(lng)
    # One degree of latitude is about 111 km: skip what is plainly too far before the haversine.
    span = radius_km / 111.0 + 0.01
    for place in places:
        if place.lat is None or place.lng is None or abs(place.lat - lat) > span:
            continue
        metres = crisis.distance_m(lat, lng, place.lat, place.lng)
        if metres <= radius_km * 1000:
            found.append((place, round(metres / 1000, 1)))
    return sorted(found, key=lambda item: (item[1] or 0, item[0].name))


# --- time ----------------------------------------------------------------------------------------


def _wib(moment: datetime | None) -> datetime | None:
    return moment + LOCAL_OFFSET if moment is not None else None


def _year_bounds(filters: Filters, utc: bool) -> tuple[datetime | None, datetime | None]:
    """The first moment of year_from and the first after year_to (UTC when the column is)."""
    shift = LOCAL_OFFSET if utc else LOCAL_OFFSET * 0
    first, last = filters.years
    start = datetime(first, 1, 1) - shift if first else None
    end = datetime(last + 1, 1, 1) - shift if last else None
    return start, end


def _year_conditions(column, filters: Filters, utc: bool = True) -> list:
    start, end = _year_bounds(filters, utc)
    found = []
    if start is not None:
        found.append(column >= (start.date() if isinstance(column.type, db.Date) else start))
    if end is not None:
        found.append(column < (end.date() if isinstance(column.type, db.Date) else end))
    return found


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


# --- hazards -------------------------------------------------------------------------------------


def _hazard_names() -> dict[str, str]:
    return {code: hazard.short_name or code for code, hazard in crisis.hazards().items()}


def _mapped(tab: str) -> list[str]:
    """The RA hazards the tab's records are mapped to."""
    settings = admin_config.settings()
    if tab == "bnpb":
        codes = set(dibi.hazard_map().values())
    elif tab == "earthquakes":
        codes = {bmkg.earthquake_hazard_code()}
    elif tab == "weather":
        codes = {settings.weather_hazard}
    elif tab == "gdacs":
        codes = set(gdacs.hazards_of(settings).values())
    elif tab == "fires":
        codes = {settings.firms_hazard}
    else:
        codes = set(db.session.scalars(db.select(RaSitesEvent.hazard_code).distinct()).all()) | set(
            crisis.hazards()
        )
    return [code for code in crisis.hazards() if code in codes]


def hazard_options(tab: str) -> list[dict]:
    """The hazards the filter offers: those the tab is mapped to whose type of event is
    Disaster (the records of the others still show)."""
    types, names = crisis.hazard_types(), _hazard_names()
    return [
        {"value": code, "label": names.get(code, code)}
        for code in _mapped(tab)
        if types.get(code) == "disaster"
    ]


def _bnpb_categories_for(code: str) -> list[str]:
    mapping = dibi.hazard_map()
    stored = db.session.scalars(
        db.select(RaPastDisaster.category).where(RaPastDisaster.category.is_not(None)).distinct()
    )
    return [name for name in stored if mapping.get(dibi.category_key(name)) == code]


def _bnpb_event_types() -> dict[str, str]:
    types = crisis.hazard_types()
    return {name: types[code] for name, code in dibi.hazard_map().items() if code in types}


# --- a tab ---------------------------------------------------------------------------------------


@dataclass
class Source:
    """How one tab reads its records."""

    model: Any
    date_column: Any
    utc: bool
    search: tuple
    sort_columns: Mapping[str, Any]
    conditions: Callable[[Filters], list]
    view: Callable[[Any], dict]
    # The buildings near one record: [(place, km or None)].
    near: Callable[[Any, list[Place]], list[tuple[Place, float | None]]]
    source_url: Callable[[Any], str | None] = lambda row: None
    extra_order: tuple = field(default_factory=tuple)


def _date_parts(moment) -> dict:
    """YEAR and MONTH as the table shows them (the moment already in local time)."""
    if moment is None:
        return {"year": None, "month": None, "month_name": None}
    return {
        "year": moment.year,
        "month": moment.month,
        "month_name": calendar.month_name[moment.month],
    }


# BNPB ---------------------------------------------------------------------------------------------


def _bnpb_conditions(filters: Filters, buildings: Mapping[str, list], places: list[Place]) -> list:
    found: list = []
    if filters.hazard:
        found.append(RaPastDisaster.category.in_(_bnpb_categories_for(filters.hazard)))
    if filters.event_type:
        types = _bnpb_event_types()
        stored = db.session.scalars(
            db.select(RaPastDisaster.category)
            .where(RaPastDisaster.category.is_not(None))
            .distinct()
        )
        found.append(
            RaPastDisaster.category.in_(
                [
                    name
                    for name in stored
                    if types.get(dibi.category_key(name)) == filters.event_type
                ]
            )
        )
    if filters.hazard_type:
        found.append(RaPastDisaster.category == filters.hazard_type)
    if filters.province:
        found.append(db.func.lower(RaPastDisaster.province) == filters.province.lower())
    if filters.city:
        found.append(RaPastDisaster.regency_key.in_(dibi.city_keys(filters.city) or ("",)))
    if filters.building:
        place = next((item for item in places if item.id == filters.building), None)
        held = set(buildings)
        key = dibi.regency_of(place.city, held) if place else None
        if key is None:
            key = (dibi.city_keys(place.city) or ("",))[0] if place else ""
        found.append(RaPastDisaster.regency_key == key)
    if filters.nearby == "with":
        found.append(RaPastDisaster.regency_key.in_(list(buildings) or [""]))
    elif filters.nearby == "without":
        found.append(
            db.or_(
                RaPastDisaster.regency_key.is_(None),
                RaPastDisaster.regency_key.not_in(list(buildings) or [""]),
            )
        )
    found += _year_conditions(RaPastDisaster.occurred_at, filters, utc=False)
    return found


def _bnpb_buildings(places: list[Place]) -> dict[str, list[Place]]:
    """The buildings in service of each regency that has records (as dibi_records)."""
    held = set(
        db.session.scalars(
            db.select(RaPastDisaster.regency_key)
            .where(RaPastDisaster.regency_key.is_not(None))
            .distinct()
        )
    )
    found: dict[str, list[Place]] = {}
    for place in places:
        key = dibi.regency_of(place.city, held)
        if key:
            found.setdefault(key, []).append(place)
    return found


def _bnpb_view(row: RaPastDisaster, types: Mapping[str, str]) -> dict:
    values: dict[str, Any] = {
        "occurred_at": _iso(row.occurred_at),
        "regency": row.regency,
        "province": row.province,
        "event_type": EVENT_LABELS.get(types.get(dibi.category_key(row.category), ""), None),
        "hazard_type": row.category,
        "hazard": row.kind,
        "is_disaster": row.is_disaster,
        "event_share": float(row.event_share) if row.event_share is not None else None,
        "record": row.id,
        "province_code": row.province_code,
        "regency_code": row.regency_code,
        "kind_code": row.kind_code,
        "week": row.week,
    }
    for key in (
        "deaths",
        "missing",
        "injured",
        "displaced",
        "houses_heavy",
        "houses_moderate",
        "houses_light",
        "houses_damaged",
        "houses_flooded",
        "schools_damaged",
        "health_damaged",
        "worship_damaged",
        "offices_damaged",
        "bridges_damaged",
    ):
        values[key] = getattr(row, key)
    moment = row.occurred_at
    parts = _date_parts(moment)
    if row.month and 1 <= row.month <= 12:
        parts.update(month=row.month, month_name=calendar.month_name[row.month])
    return {"id": row.id, **parts, "values": values}


# The other sources --------------------------------------------------------------------------------


def _search(columns: tuple, text: str | None) -> list:
    if not text:
        return []
    return [db.or_(*(column.icontains(text, autoescape=True) for column in columns))]


def _quake_view(row: RaEarthquake) -> dict:
    local = _wib(row.occurred_at)
    return {
        "id": row.id,
        **_date_parts(local),
        "values": {
            "occurred_at": _iso(local),
            "magnitude": float(row.magnitude),
            "depth_km": row.depth_km,
            "region": row.region,
            "felt": row.felt,
            "tsunami": _tsunami(row.tsunami),
            "latitude": float(row.latitude),
            "longitude": float(row.longitude),
        },
    }


def _tsunami(text: str | None) -> bool | None:
    """BMKG's "Potensi" text ("Tidak berpotensi tsunami") as Yes / No."""
    if not text:
        return None
    lowered = text.lower()
    if "tidak" in lowered or "no " in lowered or "not" in lowered:
        return False
    return "tsunami" in lowered


def _weather_view(row: RaWeatherWarning) -> dict:
    local = _wib(row.effective_at)
    level = WEATHER_LEVELS.get(row.severity or "")
    return {
        "id": row.id,
        **_date_parts(local),
        "values": {
            "effective_at": _iso(local),
            "expires_at": _iso(_wib(row.expires_at)),
            "level": {"label": level, "severity": row.severity}
            if (level or row.severity)
            else None,
            "event": row.event,
            "province": row.province,
            "places": row.description or row.headline,
            "urgency": row.urgency,
            "certainty": row.certainty,
        },
    }


def _gdacs_view(row: RaGdacsEvent, names: Mapping[str, str], hazards: Mapping[str, str]) -> dict:
    local = _wib(row.from_at)
    code = hazards.get(row.event_type)
    return {
        "id": row.id,
        **_date_parts(local),
        "values": {
            "from_at": _iso(local),
            "to_at": _iso(_wib(row.to_at)),
            "hazard": names.get(code or "", None) or row.event_type,
            "alert": row.alert_level,
            "what": row.name or row.description,
            "size": row.severity,
            "country": row.country,
            "alert_score": float(row.alert_score) if row.alert_score is not None else None,
            "latitude": float(row.latitude),
            "longitude": float(row.longitude),
        },
    }


def strength(frp) -> str | None:
    if frp is None:
        return None
    value = Decimal(str(frp))
    return next(label for least, label in STRENGTHS if value >= least)


def _fire_view(row, places: Mapping[int, Place], cities: Mapping[int, str | None]) -> dict:
    # A building the user may not see keeps its record, without the building.
    place = places.get(row.location_id)
    return {
        "id": f"{row.location_id}-{row.day.isoformat()}",
        **_date_parts(row.day),
        "values": {
            "day": _iso(row.day),
            "building": place.name if place else None,
            "building_id": row.location_id if place else None,
            "city": cities.get(row.location_id),
            "count": row.count,
            "strength": strength(row.max_frp),
            "max_frp": float(row.max_frp) if row.max_frp is not None else None,
        },
    }


def _sites_view(row: RaSitesEvent, names: Mapping[str, str]) -> dict:
    local = _wib(row.started_at)
    return {
        "id": row.id,
        **_date_parts(local),
        "values": {
            "ref_no": row.ref_no,
            "hazard": row.hazard_name or names.get(row.hazard_code),
            "type": EVENT_LABELS.get(row.type),
            "status": (row.status or "").capitalize() or None,
            "started_at": _iso(local),
            "closed_at": _iso(_wib(row.closed_at)),
            "description": row.description,
            "magnitude": float(row.magnitude) if row.magnitude is not None else None,
        },
    }


# --- reading a tab -------------------------------------------------------------------------------


def _source(tab: str, filters: Filters, places: list[Place]) -> Source:
    settings = admin_config.settings()
    names = _hazard_names()
    if tab == "bnpb":
        buildings = _bnpb_buildings(places)
        types = _bnpb_event_types()
        return Source(
            model=RaPastDisaster,
            date_column=RaPastDisaster.occurred_at,
            utc=False,
            search=(
                RaPastDisaster.regency,
                RaPastDisaster.province,
                RaPastDisaster.kind,
                RaPastDisaster.category,
            ),
            sort_columns={
                "occurred_at": RaPastDisaster.occurred_at,
                "event_share": RaPastDisaster.event_share,
                **{
                    column.key: getattr(RaPastDisaster, column.key)
                    for column in COLUMNS["bnpb"]
                    if column.kind == "number" and hasattr(RaPastDisaster, column.key)
                },
            },
            conditions=lambda f: _bnpb_conditions(f, buildings, places),
            view=lambda row: _bnpb_view(row, types),
            near=lambda row, _all: [
                (place, None) for place in buildings.get(row.regency_key or "", [])
            ],
            extra_order=(RaPastDisaster.id.desc(),),
        )
    if tab == "earthquakes":
        code = bmkg.earthquake_hazard_code()
        return Source(
            model=RaEarthquake,
            date_column=RaEarthquake.occurred_at,
            utc=True,
            search=(RaEarthquake.region, RaEarthquake.felt),
            sort_columns={
                "occurred_at": RaEarthquake.occurred_at,
                "magnitude": RaEarthquake.magnitude,
                "depth_km": RaEarthquake.depth_km,
            },
            conditions=lambda f: [db.false()] if f.hazard and f.hazard != code else [],
            view=_quake_view,
            near=lambda row, scope: _within(
                row.latitude, row.longitude, bmkg.alert_radius_km(row.magnitude), scope
            ),
            extra_order=(RaEarthquake.id.desc(),),
        )
    if tab == "weather":
        return Source(
            model=RaWeatherWarning,
            date_column=RaWeatherWarning.effective_at,
            utc=True,
            search=(
                RaWeatherWarning.event,
                RaWeatherWarning.headline,
                RaWeatherWarning.description,
                RaWeatherWarning.province,
            ),
            sort_columns={
                "effective_at": RaWeatherWarning.effective_at,
                "expires_at": RaWeatherWarning.expires_at,
            },
            conditions=lambda f: (
                [db.false()] if f.hazard and f.hazard != settings.weather_hazard else []
            ),
            view=_weather_view,
            near=lambda row, scope: [
                (place, None)
                for place in scope
                if place.lat is not None
                and place.lng is not None
                and weather.covers(row, place.lat, place.lng)
            ],
            source_url=lambda row: row.infographic_url,
            extra_order=(RaWeatherWarning.id.desc(),),
        )
    if tab == "gdacs":
        hazards = gdacs.hazards_of(settings)
        radius = float(settings.gdacs_radius_km)
        return Source(
            model=RaGdacsEvent,
            date_column=RaGdacsEvent.from_at,
            utc=True,
            search=(
                RaGdacsEvent.name,
                RaGdacsEvent.description,
                RaGdacsEvent.country,
                RaGdacsEvent.severity,
            ),
            sort_columns={"from_at": RaGdacsEvent.from_at, "to_at": RaGdacsEvent.to_at},
            conditions=lambda f: (
                [
                    RaGdacsEvent.event_type.in_(
                        [kind for kind, code in hazards.items() if code == f.hazard] or [""]
                    )
                ]
                if f.hazard
                else []
            ),
            view=lambda row: _gdacs_view(row, names, hazards),
            near=lambda row, scope: _within(row.latitude, row.longitude, radius, scope),
            source_url=lambda row: row.report_url,
            extra_order=(RaGdacsEvent.id.desc(),),
        )
    if tab == "fires":
        by_id = {place.id: place for place in places}
        scope = _scope(places, filters)
        cities = dict(db.session.execute(db.select(RaLocation.id, RaLocation.city)).all())
        return Source(
            model=RaFirmsDaily,
            date_column=RaFirmsDaily.day,
            utc=False,
            search=(),
            sort_columns={"day": RaFirmsDaily.day, "count": RaFirmsDaily.count},
            conditions=lambda f: [
                *([db.false()] if f.hazard and f.hazard != settings.firms_hazard else []),
                *(
                    [RaFirmsDaily.location_id.in_([p.id for p in scope] or [0])]
                    if scope is not None
                    else []
                ),
                *(
                    [
                        RaFirmsDaily.location_id.in_(
                            [
                                p.id
                                for p in places
                                if f.q.lower() in f"{p.name} {p.code or ''} {p.city or ''}".lower()
                            ]
                            or [0]
                        )
                    ]
                    if f.q
                    else []
                ),
            ],
            view=lambda row: _fire_view(row, by_id, cities),
            near=lambda row, _scope: [],
            extra_order=(RaFirmsDaily.location_id,),
        )
    return Source(
        model=RaSitesEvent,
        date_column=RaSitesEvent.started_at,
        utc=True,
        search=(RaSitesEvent.ref_no, RaSitesEvent.hazard_name, RaSitesEvent.description),
        sort_columns={"started_at": RaSitesEvent.started_at, "closed_at": RaSitesEvent.closed_at},
        conditions=lambda f: [RaSitesEvent.hazard_code == f.hazard] if f.hazard else [],
        view=lambda row: _sites_view(row, names),
        near=_sites_near,
        source_url=lambda row: row.url,
        extra_order=(RaSitesEvent.id.desc(),),
    )


def _sites_near(row: RaSitesEvent, scope: list[Place]) -> list[tuple[Place, float | None]]:
    allowed = {place.id: place for place in scope}
    found = [
        (allowed[link.location_id], float(link.distance_km))
        for link in row.locations
        if link.location_id in allowed
    ]
    return sorted(found, key=lambda item: (item[1] or 0, item[0].name))


def _query(source: Source, filters: Filters):
    conditions = [
        *_search(source.search, filters.q),
        *source.conditions(filters),
    ]
    if source.model is not RaPastDisaster:
        conditions += _year_conditions(source.date_column, filters, source.utc)
    statement = db.select(source.model).where(*conditions)
    if filters.sort and filters.sort in source.sort_columns:
        column = source.sort_columns[filters.sort]
        key = column.asc() if filters.order == "asc" else column.desc()
        # An empty value last either way.
        statement = statement.order_by(column.is_(None), key, source.date_column.desc())
    else:
        statement = statement.order_by(source.date_column.desc())
    return statement.order_by(*source.extra_order)


def _uses_places(tab: str) -> bool:
    """Whether the place filters are applied by the buildings nearby (not in SQL)."""
    return tab in ("earthquakes", "weather", "gdacs", "sites")


def _matching(tab: str, filters: Filters, side: Side):
    """The rows the filters match, in order, with each row's buildings nearby: a generator of
    (row, nearby), and how many there are when it is known without reading them all."""
    places = _places(side)
    source = _source(tab, filters, places)
    statement = _query(source, filters)
    scope = _scope(places, filters) if _uses_places(tab) else None
    return places, source, statement, scope


def page(tab: str, filters: Filters, side: Side, number: int = 1, size: int = PAGE_SIZE) -> dict:
    """One page of a tab's records, with how many the filters match."""
    places, source, statement, scope = _matching(tab, filters, side)
    if scope is None:
        total = db.session.scalar(
            db.select(db.func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = db.session.scalars(statement.limit(size).offset((number - 1) * size)).all()
        picked = [(row, source.near(row, places)) for row in rows]
    else:
        # A place filter on a point source: the rows with a building of that place nearby.
        matched = []
        for row in db.session.scalars(statement):
            near = source.near(row, scope)
            if near:
                matched.append(row)
        total = len(matched)
        picked = [
            (row, source.near(row, places)) for row in matched[(number - 1) * size : number * size]
        ]
    return {
        "tab": tab,
        "name": TAB_NAMES[tab],
        "columns": [column.view() for column in COLUMNS[tab] if not column.export_only],
        "items": [_item(tab, source, row, near) for row, near in picked],
        "total": total,
        "page": number,
        "page_size": size,
        "pages": -(-total // size),
    }


def _item(tab: str, source: Source, row, near: list) -> dict:
    view = source.view(row)
    return {
        **view,
        "nearby": None if tab == "fires" else len(near),
        "source_url": source.source_url(row),
    }


def _one(tab: str, record_id: str):
    model = _source(tab, Filters(), []).model
    if tab == "fires":
        raise ValidationFailed({"id": "A fire day is already one building."})
    key: Any = record_id if model in (RaPastDisaster, RaWeatherWarning) else None
    if key is None:
        if not re.fullmatch(r"\d{1,12}", record_id):
            raise ValidationFailed({"id": "Not a record of this tab."})
        key = int(record_id)
    row = db.session.get(model, key)
    if row is None:
        raise ValidationFailed({"id": "This record is no longer kept. Reload the page."})
    return row


def buildings(tab: str, record_id: str, side: Side) -> dict:
    """The buildings near one record, nearest first: the "Buildings near this …" modal."""
    places = _places(side)
    source = _source(tab, Filters(), places)
    row = _one(tab, record_id)
    return {
        "items": [
            {
                "id": place.id,
                "code": place.code,
                "name": place.name,
                "city": place.city,
                "distance_km": km,
            }
            for place, km in source.near(row, places)
        ]
    }


def options(side: Side) -> dict:
    """What the filters offer: provinces and regencies or cities (BNPB's names and the
    buildings'), the buildings, the years kept, and per tab its hazards (and BNPB's types)."""
    places = _places(side)
    provinces = {(p.province or "").strip() for p in places}
    cities = {(p.city or "").strip() for p in places}
    provinces |= set(db.session.scalars(db.select(RaPastDisaster.province).distinct()).all())
    cities |= set(db.session.scalars(db.select(RaPastDisaster.regency).distinct()).all())
    years: set[int] = set(db.session.scalars(db.select(RaPastDisaster.year).distinct()).all())
    for column in (
        RaEarthquake.occurred_at,
        RaWeatherWarning.effective_at,
        RaGdacsEvent.from_at,
        RaSitesEvent.started_at,
    ):
        first, last = db.session.execute(db.select(db.func.min(column), db.func.max(column))).one()
        if first and last:
            years |= set(range((first + LOCAL_OFFSET).year, (last + LOCAL_OFFSET).year + 1))
    first, last = db.session.execute(
        db.select(db.func.min(RaFirmsDaily.day), db.func.max(RaFirmsDaily.day))
    ).one()
    if first and last:
        years |= set(range(first.year, last.year + 1))
    return {
        "tabs": [{"value": tab, "label": TAB_NAMES[tab]} for tab in TABS],
        "provinces": _distinct(provinces),
        "cities": _distinct(cities),
        "buildings": [
            {"value": p.id, "label": f"{p.code} · {p.name}" if p.code else p.name, "city": p.city}
            for p in places
        ],
        "years": sorted(years, reverse=True),
        "hazards": {tab: hazard_options(tab) for tab in TABS},
        "hazard_types": sorted(
            db.session.scalars(
                db.select(RaPastDisaster.category)
                .where(RaPastDisaster.category.is_not(None), RaPastDisaster.category != "")
                .distinct()
            ).all()
        ),
    }


def _distinct(values: Iterable[str | None]) -> list[str]:
    """One spelling per name (letter case and "Kota"/"Kab." ignored), A to Z."""
    found: dict[str, str] = {}
    for value in values:
        text = (value or "").strip()
        key = dibi.regency_key(text)
        if text and key and key not in found:
            found[key] = text
    return sorted(found.values(), key=str.lower)


# --- the download --------------------------------------------------------------------------------


def export_name(tab: str, today: date) -> str:
    return f"{TAB_NAMES[tab]} - {today.isoformat()}.xlsx"


def _cell(sheet, value) -> WriteOnlyCell:
    if isinstance(value, str):
        cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value) or None)
        excel_text_cell(cell)
        return cell
    return WriteOnlyCell(sheet, value=value)


def _export_value(column: Column, values: Mapping[str, Any]):
    value = values.get(column.key)
    if value is None:
        return None
    if column.kind == "yesno":
        return "Yes" if value else "No"
    if column.kind == "level":
        return " · ".join(part for part in (value.get("label"), value.get("severity")) if part)
    if column.kind in ("datetime", "date"):
        return str(value).replace("T", " ")
    return value


def export(tab: str, filters: Filters, side: Side) -> IO[bytes]:
    """Every row the filters match (not only one page), in the table's order, with every column
    (ungrouped), as an Excel file written to a temporary file. 422 past EXPORT_LIMIT rows."""
    places, source, statement, scope = _matching(tab, filters, side)
    if scope is None:
        total = db.session.scalar(
            db.select(db.func.count()).select_from(statement.order_by(None).subquery())
        )
        if total > EXPORT_LIMIT:
            raise ValidationFailed(
                {
                    "export": f"The download would have {total:,} rows, and one holds at most "
                    f"{EXPORT_LIMIT:,}. Narrow the filters, for example to fewer years."
                }
            )
        rows: Iterable = db.session.scalars(statement)
    else:
        rows = [row for row in db.session.scalars(statement) if source.near(row, scope)]
    columns = COLUMNS[tab]
    headings = ["Year", "Month", *(column.label for column in columns)]
    if tab != "fires":
        headings.append("Buildings nearby")
    headings.append("Source")
    book = Workbook(write_only=True)
    sheet = book.create_sheet(TAB_NAMES[tab][:31])
    sheet.freeze_panes = "C2"
    for index, heading in enumerate(headings, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = max(12, min(len(heading) + 4, 40))
    header = [WriteOnlyCell(sheet, value=heading) for heading in headings]
    for cell in header:
        cell.font = Font(bold=True)
    sheet.append(header)
    for row in rows:
        item = _item(tab, source, row, source.near(row, places))
        values = item["values"]
        line = [
            _cell(sheet, item["year"]),
            _cell(sheet, item["month_name"]),
            *(_cell(sheet, _export_value(column, values)) for column in columns),
        ]
        if tab != "fires":
            line.append(_cell(sheet, item["nearby"]))
        line.append(_cell(sheet, item["source_url"]))
        sheet.append(line)
    file = tempfile.TemporaryFile()  # noqa: SIM115 (closed by send_file once sent)
    book.save(file)
    file.seek(0)
    return file
