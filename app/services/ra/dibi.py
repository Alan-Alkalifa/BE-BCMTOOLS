"""Past disasters from BNPB's DIBI (Data Informasi Bencana Indonesia, dibi.bnpb.go.id), to suggest
an RA hazard's Historical of occurrence rating.

DIBI is an Apache Superset dashboard open to anonymous users, without an official API. Its
Tabular tab (dashboard 2, chart 51, "Tabel dampak kejadian bencana") lists one row per disaster.
This reads it the way the dashboard does, POST /api/v1/chart/data with a query naming the
dashboard and the chart, one year at a time (the chart answers at most 50 000 rows). A year DIBI
doesn't answer in time is read again month by month (read_year).

- `flask ra sync-dibi` reads it now. `flask ra run-reminders` (every 30 minutes) also calls
  `sync_if_due`, which reads it every RaSettings.dibi_every_days days (7 by default) and, after a
  failure, tries again after RETRY_AFTER.
- A sync reads the current and the previous year, and every year of the window (the last
  RaSettings.dibi_years years, 10 like the workbook's scale) not read yet. Each year read
  replaces that year's rows (ra_past_disasters).
- `history(location)` counts a building's disasters per hazard over the window. The building's
  city is matched to DIBI's kabupaten (regency_key). A DIBI category counts for the hazard
  RaSettings.dibi_hazards maps it to (DEFAULT_HAZARDS until BCM changes it in Sites configuration >
  Past disasters). The count gives the rating of the workbook's Historical of occurrence scale
  (historical_rating).
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Container
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.cookiejar import CookieJar
from pathlib import Path

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation, RaPastDisaster, User
from ..admin import audit
from . import admin_config

DEFAULT_BASE_URL = "https://dibi.bnpb.go.id"
DASHBOARD_ID = 2
CHART_ID = 51
ROW_LIMIT = 50000
RETRY_AFTER = timedelta(hours=6)
TIMEOUT = 180
USER_AGENT = "BCM Tools (RA past disasters)"

logger = logging.getLogger(__name__)
# Every column of DIBI's table chart (dashboard 2, chart 51, as its form lists them on
# 2026-12-15), by DIBI's column name -> the RaPastDisaster field it fills. The chart answers with
# the display names of LABELS, renamed back by chart_columns; its Excel and CSV downloads use the
# same display names. `id_kab_bps` is the name an older chart used for the regency code.
FIELDS = {
    "id": "id",
    "dt": "occurred_at",
    "minggu": "week",
    "bulan": "month",
    "tahun": "year",
    "id_provinsi_sdi": "province_code",
    "provinsi": "province",
    "id_kab_sdi": "regency_code",
    "id_kab_bps": "regency_code",
    "kabupaten": "regency",
    "id_tipe_bencana": "kind_code",
    "jenis_bencana": "kind",
    "kategori_bencana": "category",
    "is_bencana": "is_disaster",
    "jumlah_kejadian": "event_share",
    "meninggal": "deaths",
    "hilang": "missing",
    "luka_sakit": "injured",
    "menderita_mengungsi": "displaced",
    "rumah_rusak_berat": "houses_heavy",
    "rumah_rusak_sedang": "houses_moderate",
    "rumah_rusak_ringan": "houses_light",
    "rumah_terendam": "houses_flooded",
    "pendidikan_rusak": "schools_damaged",
    "rumah_ibadat_rusak": "worship_damaged",
    "fasyankes_rusak": "health_damaged",
    "kantor_rusak": "offices_damaged",
    "jembatan_rusak": "bridges_damaged",
}
# The counts kept as whole numbers (DIBI name -> field).
COUNTS = {
    name: field
    for name, field in FIELDS.items()
    if field
    in (
        "deaths",
        "missing",
        "injured",
        "displaced",
        "houses_heavy",
        "houses_moderate",
        "houses_light",
        "houses_flooded",
        "schools_damaged",
        "worship_damaged",
        "health_damaged",
        "offices_damaged",
        "bridges_damaged",
    )
}
HOUSE_COLUMNS = ("rumah_rusak_berat", "rumah_rusak_sedang", "rumah_rusak_ringan")
# DIBI's display names (lower case), as the chart's answer and its downloads label the columns,
# -> DIBI's column name.
LABELS = {
    "tanggal / waktu kejadian": "dt",
    "minggu": "minggu",
    "bulan": "bulan",
    "tahun": "tahun",
    "kode provinsi": "id_provinsi_sdi",
    "provinsi": "provinsi",
    "kode kabupaten": "id_kab_sdi",
    "kabupaten": "kabupaten",
    "kode jenis kejadian": "id_tipe_bencana",
    "nama kejadian": "jenis_bencana",
    "jenis bencana": "kategori_bencana",
    "jumlah kejadian": "jumlah_kejadian",
    "meninggal": "meninggal",
    "hilang": "hilang",
    "luka / sakit": "luka_sakit",
    "menderita / mengungsi": "menderita_mengungsi",
    "rumah rusak berat": "rumah_rusak_berat",
    "rumah rusak sedang": "rumah_rusak_sedang",
    "rumah rusak ringan": "rumah_rusak_ringan",
    "rumah terendam": "rumah_terendam",
    "satuan pendidikan rusak": "pendidikan_rusak",
    "rumah ibadat rusak": "rumah_ibadat_rusak",
    "fasilitas pelayanan kesehatan rusak": "fasyankes_rusak",
    "kantor rusak": "kantor_rusak",
    "jembatan rusak": "jembatan_rusak",
}
IMPORT_CHUNK = 1000
# Which DIBI category counts for which RA hazard, until BCM sets it (by category_key). The
# others (forest and land fires, tidal waves and abrasion, drought) count for none.
DEFAULT_HAZARDS = {
    "banjir": "H01",
    "banjir bandang": "H01",
    "longsor": "H02",
    "tanah longsor": "H02",
    "gempa bumi": "H03",
    "gempabumi": "H03",
    "tsunami": "H04",
    "puting beliung": "H05",
    "cuaca ekstrem": "H06",
    "erupsi gunung api": "H08",
    "letusan gunung api": "H08",
}
# The workbook's Historical of occurrence scale (RA configuration > Guides), times in the past
# 10 years: once 1, 2 to 5 times 2, 6 to 9 times 3, 10 to 14 times 4, 15 or more 5.
HISTORICAL_SCALE = ((15, 5), (10, 4), (6, 3), (2, 2), (1, 1))

# One year's rows, as DIBI's table chart returns them.
Feeder = Callable[[int], list[dict]]


@dataclass
class SyncResult:
    years: list[int] = field(default_factory=list)
    rows: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --- names -----------------------------------------------------------------------------------


def category_key(name: str | None) -> str:
    return " ".join((name or "").lower().split())


def regency_key(name: str | None) -> str:
    """A regency or city name as buildings and DIBI are matched. "Kota Adm. Jakarta Selatan",
    "KOTA ADMINISTRASI JAKARTA SELATAN" and "Kota Jakarta Selatan" are one city, "Kabupaten
    Bogor", "Kab. Bogor" and "Bogor" one regency (and "Kota Bogor" another)."""
    text = " ".join(re.sub(r"[^\w\s]", " ", (name or "").lower()).split())
    text = re.sub(r"^(kabupaten|kab)\s+", "", text)
    text = re.sub(r"^kota\s+(administrasi|adm)\s+", "kota ", text)
    return text


# --- reading DIBI ----------------------------------------------------------------------------


def _base_url() -> str:
    return (current_app.config.get("DIBI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def http_feeder(base_url: str | None = None, timeout: int | None = None) -> Feeder:
    """Reads DIBI's table chart as the dashboard does: the dashboard page (session cookie), a
    CSRF token when Superset hands one out, then POST /api/v1/chart/data per year."""
    base = (base_url or _base_url()).rstrip("/")
    seconds = timeout or current_app.config.get("DIBI_TIMEOUT_SECONDS", TIMEOUT)
    if not base.startswith("https://"):
        raise ValueError("DIBI_BASE_URL must be an https:// address.")
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": f"{base}/superset/dashboard/{DASHBOARD_ID}/",
        "Accept": "application/json",
    }
    state: dict = {}

    def call(path: str, payload: dict | None = None) -> dict | None:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(  # noqa: S310 (https only, checked above)
            f"{base}{path}",
            data=data,
            headers={**headers, **({"Content-Type": "application/json"} if data else {})},
            method="POST" if data else "GET",
        )
        try:
            with opener.open(request, timeout=seconds) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"HTTP {error.code} on {path}. {detail}") from None
        return json.loads(body) if body.strip().startswith(("{", "[")) else None

    def setup() -> None:
        call(f"/superset/dashboard/{DASHBOARD_ID}/")
        try:
            token = call("/api/v1/security/csrf_token/") or {}
            if token.get("result"):
                headers["X-CSRFToken"] = token["result"]
        except RuntimeError:
            pass  # anonymous visitors may get none
        charts = call(f"/api/v1/dashboard/{DASHBOARD_ID}/charts") or {}
        chart = next(row for row in charts.get("result", []) if row["id"] == CHART_ID)
        form = chart.get("form_data") or {}
        ds_id, ds_type = str(form.get("datasource", "1__table")).split("__")
        state["datasource"] = {"id": int(ds_id), "type": ds_type}
        state["columns"], state["names"] = chart_columns(form.get("all_columns"))

    def query(window: str) -> list[dict]:
        if not state:
            setup()
        datasource = state["datasource"]
        payload = {
            "datasource": datasource,
            "force": False,
            "queries": [
                {
                    "columns": state["columns"],
                    "filters": [{"col": "dt", "op": "TEMPORAL_RANGE", "val": window}],
                    "extras": {"having": "", "where": ""},
                    "orderby": [["dt", True]],
                    "row_limit": ROW_LIMIT,
                    "row_offset": 0,
                    "url_params": {},
                    "custom_params": {},
                    "custom_form_data": {},
                }
            ],
            "form_data": {
                "datasource": f"{datasource['id']}__{datasource['type']}",
                "viz_type": "table",
                "query_mode": "raw",
                "slice_id": CHART_ID,
                "dashboardId": DASHBOARD_ID,
                "all_columns": state["columns"],
                "row_limit": ROW_LIMIT,
                "time_range": window,
            },
            "result_format": "json",
            "result_type": "full",
        }
        answer = call("/api/v1/chart/data", payload) or {}
        rows = answer["result"][0].get("data") or []
        return [rename(row, state["names"]) for row in rows]

    def read(year: int) -> list[dict]:
        return read_year(year, query)

    return read


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def read_year(year: int, query: Callable[[str], list[dict]]) -> list[dict]:
    """One year's rows. DIBI answers a whole year in one query, but a busy DIBI can take longer
    than DIBI_TIMEOUT_SECONDS for it ("timed out"). Then the year is read month by month, each a
    small query tried twice, so one slow answer doesn't lose the year. A month that still fails
    fails the year, which keeps what was read before."""
    try:
        return query(f"{year}-01-01 : {year + 1}-01-01")
    except Exception:  # noqa: BLE001 (any failure: read it in smaller parts)
        logger.info("DIBI didn't answer %s in one query: reading it month by month.", year)
    rows: list[dict] = []
    for month in range(1, 13):
        end = f"{year + 1}-01-01" if month == 12 else f"{year}-{month + 1:02d}-01"
        window = f"{year}-{month:02d}-01 : {end}"
        try:
            rows += query(window)
        except Exception:  # noqa: BLE001 (tried once more)
            try:
                rows += query(window)
            except Exception as error:  # noqa: BLE001 (reported with the month)
                raise RuntimeError(f"{MONTHS[month - 1]}, {str(error)[:200]}") from None
    return rows


def chart_columns(offered) -> tuple[list, dict[str, str]]:
    """The columns to ask for, as the chart itself lists them, and its labels' column names.

    DIBI's table chart names most of its columns with a display label, as SQL columns
    ({"label": "Kabupaten", "sqlExpression": "kabupaten", ...}), and the others by name. Asking
    only for plain names gets those few (id, is_bencana, menderita_mengungsi), so every column
    is asked for as the chart has it, and the answer's labels are renamed back."""
    if not offered:
        return [name for name in FIELDS if name != "id_kab_bps"], {}
    columns, names = [], {}
    for item in offered:
        columns.append(item)
        if isinstance(item, dict):
            label = str(item.get("label") or "").strip()
            expression = str(item.get("sqlExpression") or item.get("column_name") or "").strip()
            if label and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", expression):
                names[label] = expression.lower()
    return columns, names


def rename(row: dict, names: dict[str, str]) -> dict:
    """A row with the chart's labels renamed to their columns (normalise reads the rest)."""
    return {names.get(key, key): value for key, value in row.items()}


def folder_feeder(folder: str | Path) -> Feeder:
    """Reads `<year>.json` from a folder (tests, offline): a list of rows, or DIBI's answer."""
    root = Path(folder)

    def read(year: int) -> list[dict]:
        path = root / f"{year}.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data["result"][0].get("data") or []
        return data

    return read


def _number(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _moment(value) -> datetime | None:
    """Superset sends a time as epoch milliseconds or as text, a download as a date cell."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, microsecond=0)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC).replace(tzinfo=None)
    text = str(value).strip().replace("T", " ").rstrip("Z")
    for pattern in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ):
        try:
            return datetime.strptime(text[: len(pattern) + 2], pattern)
        except ValueError:
            continue
    return None


def _flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value) if value is not None else True


def normalise(record: dict) -> dict:
    """DIBI's column names whether it sends them or its display names ("Kabupaten",
    "Tanggal / Waktu Kejadian")."""
    named = {}
    for key, value in record.items():
        text = str(key or "").strip()
        named[LABELS.get(text.lower(), text.lower())] = value
    return named


def _code(value) -> str | None:
    """A code as text ("21.04", 1040): a whole number without its ".0"."""
    if value in (None, ""):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()[:16] or None


def _share(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.0001")) if value not in (None, "") else None
    except (InvalidOperation, ValueError):
        return None


def _plain(value):
    """A value of the record as JSON keeps it (a date from a download as ISO text)."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def to_row(record: dict, at: datetime) -> RaPastDisaster | None:
    """A DIBI record as a row, every column of the chart typed (FIELDS) and the record itself as
    BNPB sent it (source_row), or None without an id or a date."""
    original = {str(key): _plain(value) for key, value in record.items()}
    record = normalise(record)
    occurred = _moment(record.get("dt"))
    if not record.get("id") or occurred is None:
        return None
    counts = {field: _number(record.get(name)) for name, field in COUNTS.items()}
    houses = [counts[FIELDS[name]] for name in HOUSE_COLUMNS]
    regency = record.get("kabupaten")
    month = _number(record.get("bulan"))
    return RaPastDisaster(
        id=str(record["id"])[:64],
        occurred_at=occurred,
        year=occurred.year,
        province=record.get("provinsi"),
        regency=regency,
        regency_code=_code(record.get("id_kab_sdi") or record.get("id_kab_bps")),
        regency_key=regency_key(regency) or None,
        province_code=_code(record.get("id_provinsi_sdi")),
        kind_code=_code(record.get("id_tipe_bencana")),
        kind=record.get("jenis_bencana"),
        category=record.get("kategori_bencana"),
        is_disaster=_flag(record.get("is_bencana")),
        # One row is one occurrence in the regency: BNPB splits a disaster over several
        # regencies into fractions (0.5, 0.25) for its national totals, kept as event_share.
        events=max(1, _number(record.get("jumlah_kejadian")) or 0),
        event_share=_share(record.get("jumlah_kejadian")),
        week=_number(record.get("minggu")),
        month=month if month and 1 <= month <= 12 else occurred.month,
        # The three house damage counts' total, as the Historical card reads it.
        houses_damaged=sum(value for value in houses if value) if any(houses) else None,
        **counts,
        source_row=original,
        synced_at=at,
    )


# --- sync ------------------------------------------------------------------------------------


def _years_to_read(window: int, today: date) -> list[int]:
    """The current and the previous year, and the window's years without a row yet."""
    first = today.year - window + 1
    held = set(
        db.session.scalars(
            db.select(RaPastDisaster.year).where(RaPastDisaster.year >= first).distinct()
        )
    )
    years = {today.year, today.year - 1} | {
        year for year in range(first, today.year) if year not in held
    }
    return sorted(year for year in years if year >= first)


def window_years(today: date | None = None) -> list[int]:
    """Every year of the window (RaSettings.dibi_years, up to this year), oldest first: what
    `flask ra sync-dibi --all-years` reads again."""
    today = today or now().date()
    window = admin_config.settings().dibi_years
    return list(range(today.year - window + 1, today.year + 1))


def _replace_year(year: int, records: list[dict], at: datetime) -> int:
    rows = {}
    for record in records:
        row = to_row(record, at)
        if row is not None and row.year == year:
            rows[row.id] = row
    if records and not rows:
        # Something came back, but not in a shape this reads: say so rather than keep nothing.
        columns = ", ".join(sorted(str(key) for key in records[0])[:15])
        raise RuntimeError(
            f"{len(records)} records came back but none could be read (columns {columns})."
        )
    db.session.execute(db.delete(RaPastDisaster).where(RaPastDisaster.year == year))
    db.session.add_all(rows.values())
    db.session.commit()
    return len(rows)


def sync(
    feeder: Feeder | None = None, at: datetime | None = None, years: list[int] | None = None
) -> SyncResult:
    """Read DIBI (every year to read, or `years`) and keep it. A year that can't be read keeps
    what was read before."""
    at = at or now()
    settings = admin_config.settings()
    feeder = feeder or http_feeder()
    result = SyncResult(years=years or _years_to_read(settings.dibi_years, at.date()))
    read = 0
    for index, year in enumerate(result.years):
        try:
            result.rows += _replace_year(year, feeder(year), at)
            read += 1
        except Exception as error:  # noqa: BLE001 (any failure is reported, the others go on)
            db.session.rollback()
            result.errors.append(f"{year}: {str(error)[:300]}")
            if not read:
                # DIBI is down or refuses: don't wait on it once per year.
                rest = result.years[index + 1 :]
                if rest:
                    result.errors.append(f"{', '.join(map(str, rest))}: not tried.")
                break
    settings = admin_config.settings()
    settings.dibi_tried_at = at
    settings.dibi_error = "\n".join(result.errors) or None
    if read:
        settings.dibi_synced_at = at
    db.session.commit()
    return result


def read_file(name: str, content: bytes) -> list[dict]:
    """The records of a DIBI download (Excel, its first sheet, or CSV) as dicts by header."""
    if name.lower().endswith((".xlsx", ".xlsm")):
        from io import BytesIO

        import openpyxl

        book = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
        rows = book.worksheets[0].iter_rows(values_only=True)
        header = [str(cell or "").strip() for cell in next(rows, ())]
        return [
            dict(zip(header, row, strict=False))
            for row in rows
            if any(cell is not None for cell in row)
        ]
    if name.lower().endswith(".csv"):
        import csv
        from io import StringIO

        text = content.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        return list(csv.DictReader(StringIO(text), dialect=dialect))
    raise ValidationFailed({"file": "Upload DIBI's download as an Excel (.xlsx) or CSV file."})


def import_records(
    records: list[dict], actor: User | None = None, at: datetime | None = None
) -> dict:
    """Keep a DIBI download's records (Sites configuration > Past disasters > Import), by id: a
    record already kept is replaced, and nothing else is removed (a download can be partial)."""
    at = at or now()
    rows = {}
    for record in records:
        row = to_row(record, at)
        if row is not None:
            rows[row.id] = row
    if records and not rows:
        columns = ", ".join(sorted(str(key) for key in records[0])[:15])
        raise ValidationFailed(
            {"file": f"No DIBI record could be read. Its columns are {columns}."}
        )
    ids = list(rows)
    table = RaPastDisaster.__table__
    names = [column.name for column in table.columns]
    for start in range(0, len(ids), IMPORT_CHUNK):
        chunk = ids[start : start + IMPORT_CHUNK]
        db.session.execute(db.delete(RaPastDisaster).where(RaPastDisaster.id.in_(chunk)))
        db.session.execute(
            table.insert(), [{name: getattr(rows[key], name) for name in names} for key in chunk]
        )
    settings = admin_config.settings()
    settings.dibi_synced_at = settings.dibi_synced_at or at
    years = sorted({row.year for row in rows.values()})
    result = {
        "read": len(records),
        "kept": len(rows),
        "skipped": len(records) - len(rows),
        "years": years,
    }
    audit.record("ra.dibi_imported", actor, target=settings, detail=result)
    db.session.commit()
    return result


def is_due(settings, at: datetime) -> bool:
    if not settings.dibi_enabled:
        return False
    if settings.dibi_tried_at and at - settings.dibi_tried_at < RETRY_AFTER:
        return False
    synced = settings.dibi_synced_at
    return synced is None or at - synced >= timedelta(days=settings.dibi_every_days)


def sync_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> SyncResult | None:
    """The scheduled read: only when DIBI is switched on and a read is due (and DIBI_SCHEDULED,
    off in tests)."""
    at = at or now()
    if feeder is None and not current_app.config.get("DIBI_SCHEDULED", True):
        return None
    if not is_due(admin_config.settings(), at):
        return None
    return sync(feeder, at)


# --- the hazard page's suggestion --------------------------------------------------------------


def hazard_map(settings=None) -> dict[str, str]:
    """DIBI category (category_key) -> RA hazard code."""
    settings = settings or admin_config.settings()
    stored = settings.dibi_hazards
    if stored is None:
        return dict(DEFAULT_HAZARDS)
    return {category_key(name): code for name, code in stored.items() if code}


def historical_rating(times: int) -> int | None:
    """The workbook's Historical of occurrence rating for so many times in the past 10 years,
    None when it never happened."""
    return next((rating for least, rating in HISTORICAL_SCALE if times >= least), None)


def city_keys(city: str | None) -> tuple[str, ...]:
    """The regency_keys a building's city can be, the likeliest first: "Jakarta Selatan" also
    matches DIBI's "Kota Adm. Jakarta Selatan", and "Kabupaten Kepulauan Seribu" (the region
    list's name) DIBI's "Kab. Adm. Kepulauan Seribu"."""
    key = regency_key(city)
    if not key:
        return ()
    return (key, f"kota {key}", f"adm {key}", f"administrasi {key}")


def regency_of(city: str | None, held: Container[str]) -> str | None:
    """The regency (regency_key) among `held` that a building's city is, or None."""
    return next((key for key in city_keys(city) if key in held), None)


def match(location: RaLocation) -> str | None:
    """The DIBI regency (regency_key) the building's city is, or None."""
    keys = city_keys(location.city)
    if not keys:
        return None
    held = set(
        db.session.scalars(
            db.select(RaPastDisaster.regency_key)
            .where(RaPastDisaster.regency_key.in_(keys))
            .distinct()
        )
    )
    return regency_of(location.city, held)


def year_range(
    from_year: int | None = None, to_year: int | None = None, at: datetime | None = None
) -> tuple[int, int, datetime, datetime]:
    """The review years, both included, and the moments they start and end (the end not after
    `at`). Without them: the last RaSettings.dibi_years years, this one included."""
    at = at or now()
    to_year = min(to_year or at.year, at.year)
    if from_year is None:
        from_year = to_year - admin_config.settings().dibi_years + 1
    from_year = min(from_year, to_year)
    end = min(datetime(to_year, 12, 31, 23, 59, 59), at)
    return from_year, to_year, datetime(from_year, 1, 1), end


def history(
    location: RaLocation,
    at: datetime | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
) -> dict:
    """The building's disasters per hazard over the review years (the last dibi_years years
    without them), with the rating of the workbook's scale."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    key = match(location)
    held = db.session.scalar(db.select(db.func.min(RaPastDisaster.year)))
    view = {
        "enabled": bool(settings.dibi_enabled),
        "synced_at": _iso(settings.dibi_synced_at),
        "city": location.city,
        "years": to_year - from_year + 1,
        "from_year": from_year,
        "to_year": to_year,
        "from": start.date().isoformat(),
        "to": end.date().isoformat(),
        "held_from": held,
        "regency": None,
        "province": None,
        "hazards": {},
    }
    if key is None:
        return view
    rows = db.session.scalars(
        db.select(RaPastDisaster).where(
            RaPastDisaster.regency_key == key,
            RaPastDisaster.is_disaster.is_(True),
            RaPastDisaster.occurred_at >= start,
            RaPastDisaster.occurred_at <= end,
        )
    ).all()
    sample = db.session.scalars(
        db.select(RaPastDisaster).where(RaPastDisaster.regency_key == key).limit(1)
    ).first()
    view["regency"], view["province"] = sample.regency, sample.province
    hazards = hazard_map(settings)
    counted: dict[str, dict] = {}
    for row in rows:
        code = hazards.get(category_key(row.category))
        if code is None:
            continue
        item = counted.setdefault(code, {"events": 0, "last": None, "kinds": set()})
        item["events"] += row.events or 1
        item["last"] = max(item["last"] or row.occurred_at, row.occurred_at)
        if row.kind:
            item["kinds"].add(row.kind)
    view["hazards"] = {
        code: {
            "events": item["events"],
            "rating": historical_rating(item["events"]),
            "last": _iso(item["last"]),
            "kinds": sorted(item["kinds"]),
        }
        for code, item in counted.items()
    }
    return view


# --- Sites configuration > Past disasters --------------------------------------------------------


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat()}Z" if moment else None


def status_view(settings=None) -> dict:
    settings = settings or admin_config.settings()
    hazards = hazard_map(settings)
    categories = db.session.execute(
        db.select(RaPastDisaster.category, db.func.count(RaPastDisaster.id))
        .group_by(RaPastDisaster.category)
        .order_by(RaPastDisaster.category)
    ).all()
    first, last = db.session.execute(
        db.select(db.func.min(RaPastDisaster.occurred_at), db.func.max(RaPastDisaster.occurred_at))
    ).one()
    seen = {category_key(name) for name, _count in categories}
    return {
        "enabled": bool(settings.dibi_enabled),
        "every_days": settings.dibi_every_days,
        "years": settings.dibi_years,
        "synced_at": _iso(settings.dibi_synced_at),
        "tried_at": _iso(settings.dibi_tried_at),
        "error": settings.dibi_error,
        "rows": sum(count for _name, count in categories),
        "first": _iso(first),
        "last": _iso(last),
        # Every DIBI category read, and those of the mapping not read (yet), with their hazard.
        "categories": [
            {"category": name, "rows": count, "hazard_code": hazards.get(category_key(name))}
            for name, count in categories
            if name
        ]
        + [
            {"category": name, "rows": 0, "hazard_code": code}
            for name, code in sorted(hazards.items())
            if name not in seen
        ],
        "source": _base_url(),
    }


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """Switch the scheduled read on or off, how often, how many years, and the hazard of each
    DIBI category (None: counts for no hazard)."""
    errors = {}
    if not 1 <= data.every_days <= 90:
        errors["every_days"] = "Use 1 to 90 days."
    if not 1 <= data.years <= 30:
        errors["years"] = "Use 1 to 30 years."
    bad = sorted({code for code in data.hazards.values() if code and code not in known_codes})
    if bad:
        errors["hazards"] = f"Not RA hazards: {', '.join(bad)}."
    if errors:
        raise ValidationFailed(errors)
    row = admin_config.settings()
    before = status_view(row)
    row.dibi_enabled = data.enabled
    row.dibi_every_days = data.every_days
    row.dibi_years = data.years
    # Master hazard keeps the links now: a client that sends none leaves them as they are.
    if "hazards" in data.model_fields_set:
        row.dibi_hazards = {category_key(name): code for name, code in data.hazards.items()}
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "every_days", "years")
        if before[key] != after[key]
    }
    mapping_before = {item["category"]: item["hazard_code"] for item in before["categories"]}
    mapping_after = {item["category"]: item["hazard_code"] for item in after["categories"]}
    if mapping_before != mapping_after:
        changed["hazards"] = {
            name: {"from": mapping_before.get(name), "to": mapping_after.get(name)}
            for name in sorted(set(mapping_before) | set(mapping_after))
            if mapping_before.get(name) != mapping_after.get(name)
        }
    if changed:
        audit.record("ra.dibi_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after
