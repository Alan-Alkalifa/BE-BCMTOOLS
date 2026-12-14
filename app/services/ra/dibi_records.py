"""RA configuration > Past disasters: the stored DIBI records (ra_past_disasters) by area,
searched, filtered, sorted, counted and paged in the database, each area opened to what happened
there, and the whole result downloaded as Excel.

Every value is given exactly as it is stored from BNPB: nothing is translated, trimmed, mapped or
replaced, and an empty value stays empty.

- Area: DIBI's "Kabupaten" (`regency`), with the province (`province`) next to it. One row per
  regency_key and stored regency and province.
- Times happened: the area's stored records the search and filters match. One record is one
  occurrence in its regency (as dibi.py counts it). The stored `events` is not shown: the import
  rounds BNPB's "Jumlah Kejadian" and keeps at least 1, so BNPB's fractions are not kept.
- Affected buildings: the buildings and branches in service whose city is the area's regency, as
  the past-disaster suggestion matches them (dibi.regency_of). The search and filters don't
  change which buildings an area has.
- Inside an area, per Type of Hazard (DIBI's "Jenis Bencana", `category`), Name of Hazard
  (DIBI's "Nama Kejadian", `kind`), Year and Month (both of `occurred_at`, as `year` is), how
  many records: the newest year and month first. Type of Event, which BNPB doesn't
  have, is the Disaster or incident setting of the hazard the category is mapped to
  (dibi.hazard_map), else empty.
"""

from __future__ import annotations

import base64
import binascii
import calendar
import json
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from typing import IO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation, RaPastDisaster
from ...models.ra import CRISIS_TYPES
from ..sanitize import excel_text_cell
from . import crisis, dibi

AREA_HEADINGS = ("Area", "Times happened", "Affected buildings")
AREA_WIDTHS = (48, 18, 20)
RECORD_HEADINGS = (
    "Area",
    "Type of event",
    "Type of hazard",
    "Name of hazard",
    "Year",
    "Month",
    "Times",
)
RECORD_WIDTHS = (48, 16, 32, 34, 8, 12, 8)
# The month of a record, 1 to 12, from when it happened (the same moment as its year).
MONTH = db.extract("month", RaPastDisaster.occurred_at)
EVENT_LABELS = {"disaster": "Disaster", "incident": "Incident"}
# Sort -> the direction it starts in: the most first, names A to Z.
SORTS = {"area": "asc", "times": "desc", "affected_buildings": "desc"}
ORDERS = ("asc", "desc")
AFFECTED = ("with", "without")
PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
SEARCH_LENGTH = 200
# One download's rows in the Records sheet: written in a few seconds, well inside the server's
# request timeout.
EXPORT_LIMIT = 100_000
XLSX_MIMETYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# What makes an area: the key buildings are matched by, and the names as stored.
AREA_COLUMNS = (RaPastDisaster.regency_key, RaPastDisaster.regency, RaPastDisaster.province)


@dataclass(frozen=True)
class Query:
    """What the table shows: the search, the filters (a stored value each, None: any) and the
    order of the areas."""

    q: str | None = None
    event_type: str | None = None
    hazard_type: str | None = None
    hazard: str | None = None
    # The first and last year, both included.
    years: tuple[int, int] | None = None
    # "with" or "without" affected buildings.
    affected: str | None = None
    sort: str = "times"
    order: str = "desc"


def parse(args: Mapping[str, str]) -> Query:
    """The query string as a Query (422 on a value it can't be). The filters' values are matched
    as sent, spaces included, since BNPB's stored values may have them."""
    errors = {}
    event_type = args.get("event_type") or None
    if event_type is not None and event_type not in CRISIS_TYPES:
        errors["event_type"] = "Use disaster or incident."
    years = None
    year = (args.get("year") or "").strip()
    if year:
        found = re.fullmatch(r"(\d{4})(?:-(\d{4}))?", year)
        if not found:
            errors["year"] = "Use a year (2025) or a range of years (2020-2025)."
        else:
            years = (int(found[1]), int(found[2] or found[1]))
            if years[0] > years[1]:
                errors["year"] = "The first year can't be after the last."
    affected = args.get("affected") or None
    if affected is not None and affected not in AFFECTED:
        errors["affected"] = "Use with or without."
    sort = args.get("sort") or "times"
    if sort not in SORTS:
        errors["sort"] = f"Sort by one of {', '.join(SORTS)}."
    order = args.get("order") or SORTS.get(sort, "asc")
    if order not in ORDERS:
        errors["order"] = "Use asc or desc."
    if errors:
        raise ValidationFailed(errors)
    return Query(
        q=(args.get("q") or "").strip()[:SEARCH_LENGTH] or None,
        event_type=event_type,
        hazard_type=args.get("hazard_type") or None,
        hazard=args.get("hazard") or None,
        years=years,
        affected=affected,
        sort=sort,
        order=order,
    )


def page_args(args: Mapping[str, str]) -> tuple[int, int]:
    """`?page=` (from 1) and `?page_size=` (1 to MAX_PAGE_SIZE)."""
    errors = {}
    found = {}
    for name, default, most, message in (
        ("page", 1, 10_000_000, "Use a page number from 1."),
        ("page_size", PAGE_SIZE, MAX_PAGE_SIZE, f"Use 1 to {MAX_PAGE_SIZE} areas a page."),
    ):
        text = args.get(name) or str(default)
        if not re.fullmatch(r"\d{1,8}", text) or not 1 <= int(text) <= most:
            errors[name] = message
        else:
            found[name] = int(text)
    if errors:
        raise ValidationFailed(errors)
    return found["page"], found["page_size"]


# --- areas and their buildings -------------------------------------------------------------------


def area_label(regency: str | None, province: str | None) -> str:
    return ", ".join(value for value in (regency, province) if value)


def area_key(regency_key: str | None, regency: str | None, province: str | None) -> str:
    """An area's key in the address of its records: its three stored values, as base64url."""
    values = json.dumps([regency_key, regency, province], separators=(",", ":"))
    return base64.urlsafe_b64encode(values.encode()).decode().rstrip("=")


def _area_values(key: str | None) -> list[str | None]:
    try:
        if not key or len(key) > 4000:
            raise ValueError
        values = json.loads(base64.urlsafe_b64decode(key + "=" * (-len(key) % 4)))
        if not (
            isinstance(values, list)
            and len(values) == len(AREA_COLUMNS)
            and all(value is None or isinstance(value, str) for value in values)
        ):
            raise ValueError
    except (ValueError, binascii.Error, RecursionError):
        raise ValidationFailed({"area_key": "Not an area of the table."}) from None
    return values


def buildings_by_regency() -> dict[str, list[dict]]:
    """The buildings and branches in service of each regency (regency_key) that has records,
    matched by their city as the past-disaster suggestion does (dibi.regency_of): one read of
    the regencies and one of the buildings."""
    held = set(
        db.session.scalars(
            db.select(RaPastDisaster.regency_key)
            .where(RaPastDisaster.regency_key.is_not(None))
            .distinct()
        )
    )
    rows = db.session.execute(
        db.select(RaLocation.id, RaLocation.code, RaLocation.name, RaLocation.kind, RaLocation.city)
        .where(RaLocation.in_service, RaLocation.deleted_at.is_(None))
        .order_by(RaLocation.kind.desc(), RaLocation.name, RaLocation.id)
    )
    found: dict[str, list[dict]] = {}
    for row in rows:
        key = dibi.regency_of(row.city, held)
        if key:
            found.setdefault(key, []).append(
                {
                    "id": row.id,
                    "code": row.code,
                    "name": row.name,
                    "kind": row.kind,
                    "city": row.city,
                }
            )
    return found


# --- Type of Event -------------------------------------------------------------------------------


def _event_types() -> dict[str, str]:
    """DIBI category (dibi.category_key) -> the type of the hazard it is mapped to, for the
    categories mapped to a hazard. Read live, so the Disaster or incident setting and the mapping
    show at once."""
    types = crisis.hazard_types()
    return {name: types[code] for name, code in dibi.hazard_map().items() if code in types}


def _stored(column) -> list[str]:
    """The column's stored values, as they are, without the empty one."""
    return list(
        db.session.scalars(
            db.select(column).where(column.is_not(None), column != "").distinct().order_by(column)
        )
    )


def _categories_of(event_type: str, types: dict[str, str]) -> list[str]:
    """The stored categories whose Type of Event is `event_type`."""
    return [
        name
        for name in _stored(RaPastDisaster.category)
        if types.get(dibi.category_key(name)) == event_type
    ]


# --- the query -----------------------------------------------------------------------------------


def _area(regency=RaPastDisaster.regency, province=RaPastDisaster.province):
    """The Area as the table shows it: the regency, then the province, whichever are stored."""
    regency = db.func.coalesce(regency, "")
    province = db.func.coalesce(province, "")
    return db.case(
        (regency == "", province),
        (province == "", regency),
        else_=regency.concat(", ").concat(province),
    )


def _conditions(query: Query, types: dict[str, str], buildings: Mapping[str, list]) -> list:
    """What a record must be to be counted: applied before any grouping."""
    found = []
    if query.q:
        found.append(
            db.or_(
                column.icontains(query.q, autoescape=True)
                for column in (_area(), RaPastDisaster.kind, RaPastDisaster.category)
            )
        )
    if query.event_type:
        found.append(RaPastDisaster.category.in_(_categories_of(query.event_type, types)))
    if query.hazard_type:
        found.append(RaPastDisaster.category == query.hazard_type)
    if query.hazard:
        found.append(RaPastDisaster.kind == query.hazard)
    if query.years:
        found.append(RaPastDisaster.year.between(*query.years))
    if query.affected == "with":
        found.append(RaPastDisaster.regency_key.in_(list(buildings)))
    elif query.affected == "without":
        found.append(
            db.or_(
                RaPastDisaster.regency_key.is_(None),
                RaPastDisaster.regency_key.not_in(list(buildings)),
            )
        )
    return found


def _areas(query: Query, types: dict[str, str], buildings: Mapping[str, list]):
    """One row per area, with how many of its records match."""
    return (
        db.select(*AREA_COLUMNS, db.func.count().label("times"))
        .where(*_conditions(query, types, buildings))
        .group_by(*AREA_COLUMNS)
        .subquery()
    )


def _ordered(areas, query: Query, buildings: Mapping[str, list]):
    """The areas in the chosen order, then by Area."""
    label = _area(areas.c.regency, areas.c.province)
    if query.sort == "area":
        key = label
    elif query.sort == "times":
        key = areas.c.times
    else:
        counts = {regency: len(rows) for regency, rows in buildings.items()}
        # Without a building anywhere every area has none: any expression that is always 0 (a
        # bare 0 in ORDER BY would mean a column's position).
        key = db.case(counts, value=areas.c.regency_key, else_=0) if counts else areas.c.times * 0
    directed = key.asc() if query.order == "asc" else key.desc()
    return db.select(areas).order_by(directed, label.asc(), areas.c.regency_key.asc())


def _area_item(row, buildings: Mapping[str, list]) -> dict:
    return {
        "area_key": area_key(row.regency_key, row.regency, row.province),
        "area": area_label(row.regency, row.province),
        "times": row.times,
        "affected_buildings": len(buildings.get(row.regency_key, ())),
    }


def page(query: Query, number: int = 1, size: int = PAGE_SIZE) -> dict:
    """One page of areas, with how many areas and records the search and filters match."""
    types, buildings = _event_types(), buildings_by_regency()
    areas = _areas(query, types, buildings)
    total_areas, total_events = db.session.execute(
        db.select(db.func.count(), db.func.coalesce(db.func.sum(areas.c.times), 0)).select_from(
            areas
        )
    ).one()
    rows = db.session.execute(
        _ordered(areas, query, buildings).limit(size).offset((number - 1) * size)
    ).all()
    return {
        "items": [_area_item(row, buildings) for row in rows],
        "total_areas": total_areas,
        "total_events": int(total_events),
        "page": number,
        "page_size": size,
        "pages": -(-total_areas // size),
    }


def _record(row, types: dict[str, str]) -> dict:
    return {
        "event_type": types.get(dibi.category_key(row.category), ""),
        "hazard_type": row.category or "",
        "hazard": row.kind or "",
        "year": row.year,
        "month": int(row.month),
        "times": row.times,
    }


def month_name(month: int) -> str:
    """1 is "January": the month as people read it (English, as the rest of the page)."""
    return calendar.month_name[month]


def _grouped_records(columns, conditions):
    """The records per hazard, year and month (and the area's `columns`): the newest year
    first, then the newest month, then by type and name of hazard."""
    month = MONTH.label("month")
    groups = (RaPastDisaster.category, RaPastDisaster.kind, RaPastDisaster.year)
    return (
        db.select(*columns, *groups, month, db.func.count().label("times"))
        .where(*conditions)
        .group_by(*columns, *groups, MONTH)
        .order_by(
            RaPastDisaster.year.desc(), MONTH.desc(), RaPastDisaster.category, RaPastDisaster.kind
        )
    )


def area(key: str | None, query: Query) -> dict:
    """What happened in one area under the search and filters, grouped, and its buildings."""
    values = _area_values(key)
    types, buildings = _event_types(), buildings_by_regency()
    here = [
        column.is_(None) if value is None else column == value
        for column, value in zip(AREA_COLUMNS, values, strict=True)
    ]
    rows = db.session.execute(
        _grouped_records((), [*here, *_conditions(query, types, buildings)])
    ).all()
    records = [_record(row, types) for row in rows]
    return {
        "area_key": key,
        "area": area_label(values[1], values[2]),
        "times": sum(item["times"] for item in records),
        "records": records,
        "buildings": buildings.get(values[0] or "", []),
    }


def options() -> dict:
    """What each filter offers: the stored values, as they are."""
    return {
        "event_types": list(CRISIS_TYPES),
        "hazard_types": _stored(RaPastDisaster.category),
        "hazards": _stored(RaPastDisaster.kind),
        "years": list(
            db.session.scalars(
                db.select(RaPastDisaster.year).distinct().order_by(RaPastDisaster.year.desc())
            )
        ),
    }


# --- the download --------------------------------------------------------------------------------


def _text_cell(sheet, value: str) -> WriteOnlyCell:
    """The value as a text cell, never a formula. Excel can't hold control characters."""
    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value) or None)
    excel_text_cell(cell)
    return cell


def _sheet(book: Workbook, title: str, headings, widths):
    sheet = book.create_sheet(title)
    sheet.freeze_panes = "A2"
    for letter, width in zip("ABCDEFG", widths, strict=False):
        sheet.column_dimensions[letter].width = width
    header = [WriteOnlyCell(sheet, value=heading) for heading in headings]
    for cell in header:
        cell.font = Font(bold=True)
    sheet.append(header)
    return sheet


def _same_area(row) -> tuple:
    """An area's row in either query. MySQL may give a group's name in another letter case."""
    return tuple(value.lower() if value else value for value in row[: len(AREA_COLUMNS)])


def export(query: Query) -> IO[bytes]:
    """Every area the search and filters match (not only one page), in the table's order, and
    under "Records" what happened in each, as an Excel file. Written row by row to a temporary
    file; 422 when the records sheet would pass EXPORT_LIMIT rows."""
    types, buildings = _event_types(), buildings_by_regency()
    conditions = _conditions(query, types, buildings)
    grouped = _grouped_records(AREA_COLUMNS, conditions)
    total = db.session.scalar(
        db.select(db.func.count()).select_from(grouped.order_by(None).subquery())
    )
    if total > EXPORT_LIMIT:
        raise ValidationFailed(
            {
                "export": f"The Records sheet would have {total:,} rows, and one download holds "
                f"at most {EXPORT_LIMIT:,}. Narrow the search or the filters, for example to "
                "fewer years."
            }
        )
    areas = db.session.execute(_ordered(_areas(query, types, buildings), query, buildings)).all()
    records = list(db.session.execute(grouped).all())
    # Each area's records together, in the areas' order; the newest year and month first within
    # one (the sort is stable).
    place = {_same_area(row): index for index, row in enumerate(areas)}
    records.sort(key=lambda row: place.get(_same_area(row), len(place)))

    book = Workbook(write_only=True)
    sheet = _sheet(book, "Areas", AREA_HEADINGS, AREA_WIDTHS)
    for row in areas:
        item = _area_item(row, buildings)
        sheet.append(
            [_text_cell(sheet, item["area"]), item["times"], item["affected_buildings"] or None]
        )
    sheet = _sheet(book, "Records", RECORD_HEADINGS, RECORD_WIDTHS)
    for row in records:
        item = _record(row, types)
        sheet.append(
            [
                _text_cell(sheet, area_label(row.regency, row.province)),
                _text_cell(sheet, EVENT_LABELS.get(item["event_type"], "")),
                _text_cell(sheet, item["hazard_type"]),
                _text_cell(sheet, item["hazard"]),
                item["year"],
                _text_cell(sheet, month_name(item["month"])),
                item["times"],
            ]
        )
    file = tempfile.TemporaryFile()  # noqa: SIM115 (closed by send_file once sent)
    book.save(file)
    file.seek(0)
    return file
