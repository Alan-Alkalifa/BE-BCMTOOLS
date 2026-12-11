"""The hazard rating form's Historical card: what each outside source recorded for one hazard
around one building over the review years, one row per month (BCM Sites: one row per event),
and the same as an Excel file with a sheet per source.

Every source reads only what it already stores (no table or column of its own); a column the
source doesn't keep is left out, and a stored value is given as it is: nothing is translated or
mapped, and an empty value stays empty.

A source has a section when it is switched on in RA configuration and linked to the hazard (the
same conditions as the past-disaster suggestion in services/ra/dibi.py and its siblings). The
sections come in SOURCE_ORDER. Each is one function that reuses the source's own selection of
rows (the same radius, regency, city and hazard as its `view`), so the counts agree with the
suggestion.

Every row has its `year` (a number) and `month` (1-12) as two columns, Year then Month (BCM
Sites: from the event's start, before its exact Started), and the rows come newest first: by
year, then month (Sites: then the newest start). The client shows the month by name ("March"),
and so does the Excel file, whose header row is in capitals.
"""

from __future__ import annotations

import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import IO, Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font

from ...extensions import db
from ...models import (
    RaAirDaily,
    RaAirQuality,
    RaFirmsDaily,
    RaFirmsRead,
    RaGdacsEvent,
    RaGdeltArticle,
    RaGdeltDaily,
    RaGdeltRead,
    RaLocation,
    RaMediacloudDaily,
    RaMediacloudHazardRead,
    RaMediacloudStory,
    RaOutbreakNews,
    RaPastDisaster,
    RaWeatherWarning,
)
from ..sanitize import excel_text_cell
from . import (
    admin_config,
    air_quality,
    crisis,
    dibi,
    dibi_records,
    firms,
    formula,
    gdacs,
    gdelt,
    mediacloud,
    sites_events,
    weather,
)

XLSX_MIMETYPE = dibi_records.XLSX_MIMETYPE
MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
NO_COORDINATES = "The building has no coordinates, so this source can't be matched to it."

# (key, name) of every source, in the order the card and the Excel file show them.
SOURCE_ORDER = (
    ("dibi", "BNPB DIBI"),
    ("sites", "BCM Sites"),
    ("gdacs", "GDACS"),
    ("firms", "NASA FIRMS"),
    ("weather", "BMKG weather warnings"),
    ("who", "WHO outbreak news"),
    ("openaq", "OpenAQ"),
    ("mediacloud", "Media Cloud"),
    ("gdelt", "GDELT"),
)


@dataclass
class Context:
    """The hazard, the building and the review years every section reads over."""

    location: RaLocation
    code: str
    from_year: int
    to_year: int
    start: datetime
    end: datetime
    settings: Any


def _column(key: str, label: str, kind: str = "text") -> dict:
    """A column. `kind`: text, year (a number shown as it is), month (1-12, shown by name),
    datetime, number, link (the cell is a headline; its address is the row's `<key>_url`)."""
    return {"key": key, "label": label, "type": kind}


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def month_of(moment: datetime | date) -> tuple[int, int]:
    """The (year, month) a moment falls in: how every source groups its rows."""
    return moment.year, moment.month


# The Year and Month columns every section has (BCM Sites: first, before Started).
YEAR_MONTH = [_column("year", "Year", "year"), _column("month", "Month", "month")]


def _year_month(month: tuple[int, int]) -> dict[str, int]:
    return {"year": month[0], "month": month[1]}


def _section(
    read_at: datetime | None,
    error: str | None,
    columns: list[dict],
    rows: list[dict],
    total: int | float,
) -> dict:
    return {
        "read_at": _iso(read_at),
        "error": error or None,
        "total": total,
        "columns": columns,
        "rows": rows,
    }


def _newest_first(rows: list[dict]) -> list[dict]:
    """The default order: newest year first, then newest month (stable, so the rows of one
    month keep the order they came in)."""
    return sorted(rows, key=lambda row: (row["year"], row["month"]), reverse=True)


# --- the sections --------------------------------------------------------------------------------


def _dibi(ctx: Context) -> dict | None:
    """BNPB's records in the building's regency, per month of `occurred_at`, type of hazard and
    name of hazard, as RA configuration > Past disasters groups them (one record is one
    occurrence)."""
    settings = ctx.settings
    mapped = dibi.hazard_map(settings)
    if not settings.dibi_enabled or ctx.code not in mapped.values():
        return None
    columns = [
        _column("event_type", "Type of event"),
        _column("hazard_type", "Type of hazard"),
        _column("hazard", "Name of hazard"),
        _column("area", "Area"),
        *YEAR_MONTH,
        _column("times", "Times", "number"),
    ]
    error = settings.dibi_error
    key = dibi.match(ctx.location)
    if key is None:
        city = ctx.location.city or "not filled in"
        note = f"No DIBI regency matches this building's city ({city})."
        return _section(settings.dibi_synced_at, error or note, columns, [], 0)
    types = dibi_records._event_types()
    rows = db.session.scalars(
        db.select(RaPastDisaster).where(
            RaPastDisaster.regency_key == key,
            RaPastDisaster.is_disaster.is_(True),
            RaPastDisaster.occurred_at >= ctx.start,
            RaPastDisaster.occurred_at <= ctx.end,
        )
    ).all()
    counted: dict[tuple, dict] = {}
    for row in rows:
        if mapped.get(dibi.category_key(row.category)) != ctx.code:
            continue
        month = month_of(row.occurred_at)
        group = (month, row.category, row.kind, row.regency, row.province)
        item = counted.setdefault(
            group,
            {
                "event_type": dibi_records.EVENT_LABELS.get(
                    types.get(dibi.category_key(row.category), ""), ""
                ),
                "hazard_type": row.category or "",
                "hazard": row.kind or "",
                "area": dibi_records.area_label(row.regency, row.province),
                **_year_month(month),
                "times": 0,
            },
        )
        item["times"] += 1
    shown = _newest_first(
        sorted(counted.values(), key=lambda r: (r["hazard_type"], r["hazard"]), reverse=True)
    )
    return _section(settings.dibi_synced_at, error, columns, shown, sum(r["times"] for r in shown))


def _sites(ctx: Context) -> dict | None:
    """The Sites events that affected the building, one row per event (the same list as the
    suggestion, services/ra/sites_events.py)."""
    settings = ctx.settings
    if not settings.sites_events_enabled:
        return None
    version = formula.active_version(ctx.location.kind)
    if version is None or ctx.code not in {hazard.code for hazard in version.hazards}:
        return None
    columns = [
        *YEAR_MONTH,
        _column("ref_no", "Reference", "link"),
        _column("started_at", "Started", "datetime"),
        _column("status", "Status"),
        _column("radius_km", "Radius", "number"),
        _column("distance_km", "Distance", "number"),
        _column("description", "Description"),
    ]
    found = sites_events.view(
        ctx.location, from_year=ctx.from_year, to_year=ctx.to_year, at=ctx.end
    )["hazards"].get(ctx.code)
    rows: list[dict[str, Any]] = []
    for item in found["items"] if found else []:
        started = str(item["started_at"] or "")
        rows.append(
            {
                "year": int(started[:4]) if started[:4].isdigit() else None,
                "month": int(started[5:7]) if started[5:7].isdigit() else None,
                "ref_no": item["ref_no"],
                "ref_no_url": item["url"],
                "event_id": item["event_id"],
                "type": item["type"],
                "magnitude": item["magnitude"],
                "started_at": item["started_at"],
                "status": "Closed" if item["status"] == "closed" else "Open",
                "closed_at": item["closed_at"],
                "radius_km": item["radius_km"],
                "distance_km": item["distance_km"],
                "description": item["description"],
            }
        )
    # Newest year, month and start first; an event without a start goes last.
    rows.sort(
        key=lambda row: (row["year"] or 0, row["month"] or 0, str(row["started_at"] or "")),
        reverse=True,
    )
    return _section(
        settings.sites_events_read_at, settings.sites_events_error, columns, rows, len(rows)
    )


def _gdacs(ctx: Context) -> dict | None:
    """The alerts within the radius of the building, per month the alert began."""
    settings = ctx.settings
    kinds = [
        kind
        for kind, hazard in gdacs.hazards_of(settings).items()
        if hazard == ctx.code and kind in gdacs.types_of(settings)
    ]
    if not settings.gdacs_enabled or not kinds:
        return None
    columns = [
        *YEAR_MONTH,
        _column("alerts", "Alerts", "number"),
        _column("highest", "Highest alert level"),
        _column("nearest_km", "Nearest distance", "number"),
    ]
    read_at, error = settings.gdacs_polled_at, settings.gdacs_poll_error
    where = crisis.pin(ctx.location)
    if where is None:
        return _section(read_at, error or NO_COORDINATES, columns, [], 0)
    radius_m = float(settings.gdacs_radius_km) * 1000
    reach = radius_m / 111_320 * 1.05
    events = db.session.scalars(
        db.select(RaGdacsEvent).where(
            RaGdacsEvent.from_at <= ctx.end,
            RaGdacsEvent.to_at >= ctx.start,
            RaGdacsEvent.latitude.between(where[0] - reach, where[0] + reach),
            RaGdacsEvent.event_type.in_(kinds),
        )
    ).all()
    months: dict[tuple[int, int], list[tuple[str, float]]] = defaultdict(list)
    for event in events:
        meters = crisis.distance_m(
            where[0], where[1], float(event.latitude), float(event.longitude)
        )
        if meters <= radius_m:
            months[month_of(max(event.from_at, ctx.start))].append((event.alert_level, meters))
    rows: list[dict[str, Any]] = [
        {
            **_year_month(month),
            "alerts": len(found),
            "highest": max((level for level, _m in found), key=gdacs.LEVELS.index),
            "nearest_km": round(min(m for _l, m in found) / 1000, 1),
        }
        for month, found in months.items()
    ]
    return _section(read_at, error, columns, _newest_first(rows), sum(r["alerts"] for r in rows))


def _firms(ctx: Context) -> dict | None:
    """The days with fire hotspots within the radius of the building, per month."""
    settings = ctx.settings
    if not (settings.firms_enabled and firms.configured()) or settings.firms_hazard != ctx.code:
        return None
    columns = [
        *YEAR_MONTH,
        _column("days", "Days with hotspots", "number"),
        _column("hotspots", "Hotspots", "number"),
    ]
    read = db.session.get(RaFirmsRead, ctx.location.id)
    read_at = read.read_at if read else None
    error = (read.error if read else None) or settings.firms_poll_error
    if crisis.pin(ctx.location) is None:
        return _section(read_at, error or NO_COORDINATES, columns, [], 0)
    days = db.session.scalars(
        db.select(RaFirmsDaily).where(
            RaFirmsDaily.location_id == ctx.location.id,
            RaFirmsDaily.day >= ctx.start.date(),
            RaFirmsDaily.day <= ctx.end.date(),
        )
    ).all()
    months: dict[tuple[int, int], list[RaFirmsDaily]] = defaultdict(list)
    for day in days:
        months[month_of(day.day)].append(day)
    rows: list[dict[str, Any]] = [
        {**_year_month(month), "days": len(found), "hotspots": sum(d.count for d in found)}
        for month, found in months.items()
    ]
    return _section(read_at, error, columns, _newest_first(rows), sum(r["hotspots"] for r in rows))


def _weather(ctx: Context) -> dict | None:
    """BMKG's warnings over the building, per month they took effect."""
    settings = ctx.settings
    if not settings.weather_enabled or settings.weather_hazard != ctx.code:
        return None
    columns = [
        *YEAR_MONTH,
        _column("warnings", "Warnings", "number"),
        _column("types", "Warning types"),
    ]
    read_at, error = settings.weather_polled_at, settings.weather_poll_error
    where = crisis.pin(ctx.location)
    if where is None:
        return _section(read_at, error or NO_COORDINATES, columns, [], 0)
    point = Decimal(str(where[0])), Decimal(str(where[1]))
    found = db.session.scalars(
        db.select(RaWeatherWarning).where(
            RaWeatherWarning.min_lat <= point[0],
            RaWeatherWarning.max_lat >= point[0],
            RaWeatherWarning.min_lon <= point[1],
            RaWeatherWarning.max_lon >= point[1],
            RaWeatherWarning.effective_at >= ctx.start,
            RaWeatherWarning.effective_at <= ctx.end,
        )
    ).all()
    months: dict[tuple[int, int], list[RaWeatherWarning]] = defaultdict(list)
    for warning in found:
        if weather.covers(warning, *where):
            months[month_of(warning.effective_at)].append(warning)
    rows: list[dict[str, Any]] = [
        {
            **_year_month(month),
            "warnings": len(warned),
            "types": ", ".join(sorted({w.event for w in warned if w.event})),
        }
        for month, warned in months.items()
    ]
    return _section(read_at, error, columns, _newest_first(rows), sum(r["warnings"] for r in rows))


def _who(ctx: Context) -> dict | None:
    """The country's WHO outbreak news, per month of the date the item is about. WHO's items
    are kept with their title only, so there is no disease column."""
    settings = ctx.settings
    if not settings.who_enabled or settings.who_hazard != ctx.code:
        return None
    columns = [*YEAR_MONTH, _column("items", "News items", "number")]
    items = db.session.scalars(
        db.select(RaOutbreakNews).where(
            RaOutbreakNews.occurred_on >= ctx.start.date(),
            RaOutbreakNews.occurred_on <= ctx.end.date(),
        )
    ).all()
    months: dict[tuple[int, int], int] = defaultdict(int)
    for item in items:
        months[month_of(item.occurred_on)] += 1
    rows = [{**_year_month(month), "items": count} for month, count in months.items()]
    return _section(
        settings.who_synced_at, settings.who_error, columns, _newest_first(rows), len(items)
    )


def _openaq(ctx: Context) -> dict | None:
    """The days PM2.5 was measured at the station nearest the building, per month."""
    settings = ctx.settings
    if not (settings.openaq_enabled and air_quality.configured()):
        return None
    if settings.openaq_hazard != ctx.code:
        return None
    columns = [
        *YEAR_MONTH,
        _column("days_above", "Days above the threshold", "number"),
        _column("highest", "Highest daily PM2.5", "number"),
    ]
    row = db.session.get(RaAirQuality, ctx.location.id)
    if row is None or row.threshold is None:
        note = None if crisis.pin(ctx.location) else NO_COORDINATES
        return _section(None, settings.openaq_error or note, columns, [], 0)
    error = row.error or settings.openaq_error
    if row.sensor_id is None:
        return _section(row.read_at, error, columns, [], 0)
    threshold = float(row.threshold)
    days = db.session.execute(
        db.select(RaAirDaily.day, RaAirDaily.value).where(
            RaAirDaily.sensor_id == row.sensor_id,
            RaAirDaily.day >= ctx.start.date(),
            RaAirDaily.day <= ctx.end.date(),
        )
    ).all()
    months: dict[tuple[int, int], list[float]] = defaultdict(list)
    for day, value in days:
        months[month_of(day)].append(float(value))
    rows: list[dict[str, Any]] = [
        {
            **_year_month(month),
            "days_above": sum(1 for value in values if value > threshold),
            "highest": max(values),
        }
        for month, values in months.items()
    ]
    return _section(
        row.read_at, error, columns, _newest_first(rows), sum(r["days_above"] for r in rows)
    )


def _headlines(counts_label: str, key: str) -> list[dict]:
    return [
        *YEAR_MONTH,
        _column(key, counts_label, "number"),
        _column("headline", "Latest headline", "link"),
    ]


def _mediacloud(ctx: Context) -> dict | None:
    """The stories whose headline names the hazard and the building's city, per month, with the
    latest headline kept for the month (Media Cloud keeps the latest 20 stories only)."""
    settings = ctx.settings
    if not (settings.mediacloud_enabled and mediacloud.configured()):
        return None
    if ctx.code not in mediacloud.incident_keywords(settings):
        return None
    columns = _headlines("Stories", "stories")
    read = db.session.get(RaMediacloudHazardRead, ctx.code)
    read_at = read.read_at if read else None
    error = (read.error if read else None) or settings.mediacloud_history_error
    city = gdelt.city_key(ctx.location.city)
    if not city:
        return _section(read_at, error, columns, [], 0)
    days = db.session.execute(
        db.select(RaMediacloudDaily.day, RaMediacloudDaily.count).where(
            RaMediacloudDaily.city_key == city,
            RaMediacloudDaily.hazard_code == ctx.code,
            RaMediacloudDaily.day >= ctx.start.date(),
            RaMediacloudDaily.day <= ctx.end.date(),
        )
    ).all()
    stories = db.session.scalars(
        db.select(RaMediacloudStory)
        .where(
            RaMediacloudStory.city_key == city,
            RaMediacloudStory.hazard_code == ctx.code,
            RaMediacloudStory.published_on >= ctx.start.date(),
            RaMediacloudStory.published_on <= ctx.end.date(),
        )
        .order_by(RaMediacloudStory.published_on.desc(), RaMediacloudStory.id.desc())
    ).all()
    latest: dict[tuple[int, int], RaMediacloudStory] = {}
    for story in stories:
        latest.setdefault(month_of(story.published_on), story)
    return _count_rows(read_at, error, columns, days, latest, "stories")


def _gdelt(ctx: Context) -> dict | None:
    """The Indonesian news articles about the hazard in the building's city, per month, with the
    latest article kept for the month (GDELT keeps the latest 20 articles only)."""
    settings = ctx.settings
    if not settings.gdelt_enabled or not gdelt.keywords_of(settings).get(ctx.code):
        return None
    columns = _headlines("Articles", "articles")
    city = gdelt.city_key(ctx.location.city)
    read = (
        db.session.get(RaGdeltRead, {"city_key": city, "hazard_code": ctx.code}) if city else None
    )
    read_at = read.read_at if read else None
    error = (read.error if read else None) or settings.gdelt_history_error
    if not city:
        return _section(read_at, error, columns, [], 0)
    days = db.session.execute(
        db.select(RaGdeltDaily.day, RaGdeltDaily.count).where(
            RaGdeltDaily.city_key == city,
            RaGdeltDaily.hazard_code == ctx.code,
            RaGdeltDaily.day >= ctx.start.date(),
            RaGdeltDaily.day <= ctx.end.date(),
        )
    ).all()
    articles = db.session.scalars(
        db.select(RaGdeltArticle)
        .where(
            RaGdeltArticle.city_key == city,
            RaGdeltArticle.hazard_code == ctx.code,
            RaGdeltArticle.seen_at >= ctx.start,
            RaGdeltArticle.seen_at <= ctx.end,
        )
        .order_by(RaGdeltArticle.seen_at.desc(), RaGdeltArticle.id.desc())
    ).all()
    latest: dict[tuple[int, int], RaGdeltArticle] = {}
    for article in articles:
        latest.setdefault(month_of(article.seen_at), article)
    return _count_rows(read_at, error, columns, days, latest, "articles")


def _count_rows(read_at, error, columns, days, latest: dict, key: str) -> dict:
    """The months of a daily count, each with its latest kept headline (empty when the month's
    stories and articles are no longer kept)."""
    months: dict[tuple[int, int], int] = defaultdict(int)
    for day, count in days:
        months[month_of(day)] += count
    rows: list[dict[str, Any]] = []
    for month, count in months.items():
        kept = latest.get(month)
        rows.append(
            {
                **_year_month(month),
                key: count,
                "headline": (kept.title or kept.url) if kept else "",
                "headline_url": kept.url if kept else None,
            }
        )
    return _section(read_at, error, columns, _newest_first(rows), sum(r[key] for r in rows))


BUILDERS: dict[str, Callable[[Context], dict | None]] = {
    "dibi": _dibi,
    "sites": _sites,
    "gdacs": _gdacs,
    "firms": _firms,
    "weather": _weather,
    "who": _who,
    "openaq": _openaq,
    "mediacloud": _mediacloud,
    "gdelt": _gdelt,
}


def records(
    location: RaLocation,
    code: str,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> dict:
    """The sections of one hazard around one building over the review years (the last dibi_years
    years without them): `{from_year, to_year, sources: [{key, name, read_at, error, total,
    columns, rows}]}`. A source switched off or not linked to the hazard is left out."""
    settings = admin_config.settings()
    from_year, to_year, start, end = dibi.year_range(from_year, to_year, at)
    ctx = Context(location, code, from_year, to_year, start, end, settings)
    sources = []
    for key, name in SOURCE_ORDER:
        section = BUILDERS[key](ctx)
        if section is not None:
            sources.append({"key": key, "name": name, **section})
    return {"from_year": from_year, "to_year": to_year, "sources": sources}


# --- the download --------------------------------------------------------------------------------


def _text_cell(sheet, value: str) -> WriteOnlyCell:
    """The value as a text cell, never a formula. Excel can't hold control characters."""
    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value) or None)
    excel_text_cell(cell)
    return cell


def _cell(sheet, column: dict, row: dict):
    value = row.get(column["key"])
    if value is None or value == "":
        return None
    if column["type"] in ("number", "year"):
        return value
    if column["type"] == "month":
        return _text_cell(sheet, MONTH_NAMES[int(value) - 1])
    if column["type"] == "datetime":
        return _text_cell(sheet, str(value).replace("T", " ").removesuffix("Z")[:16])
    return _text_cell(sheet, str(value))


def export_name(location: RaLocation, code: str, from_year: int, to_year: int) -> str:
    """`<ref no> <hazard code> past occurrences <from>-<to>.xlsx`; the ref no is the building's
    code (its id when it has none)."""
    ref = (location.code or f"building-{location.id}").strip()
    return f"{ref} {code} past occurrences {from_year}-{to_year}.xlsx"


def export(
    location: RaLocation,
    code: str,
    from_year: int | None = None,
    to_year: int | None = None,
    at: datetime | None = None,
) -> tuple[IO[bytes], str]:
    """The card as an Excel file: a sheet per source, with the same columns and rows in the same
    default order (all of them, not a page), the header row in capitals; a source without rows
    has its header only. Written row by row to a
    temporary file. Returns the file and its name."""
    found = records(location, code, from_year, to_year, at)
    book = Workbook(write_only=True)
    for source in found["sources"]:
        sheet = book.create_sheet(source["name"])
        sheet.freeze_panes = "A2"
        header = [
            WriteOnlyCell(sheet, value=column["label"].upper()) for column in source["columns"]
        ]
        for cell in header:
            cell.font = Font(bold=True)
        sheet.append(header)
        for row in source["rows"]:
            sheet.append([_cell(sheet, column, row) for column in source["columns"]])
    if not found["sources"]:
        book.create_sheet("Past occurrences")
    file = tempfile.TemporaryFile()  # noqa: SIM115 (closed by send_file once sent)
    book.save(file)
    file.seek(0)
    return file, export_name(location, code, found["from_year"], found["to_year"])
