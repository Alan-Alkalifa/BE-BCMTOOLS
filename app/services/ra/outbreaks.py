"""WHO's Disease Outbreak News about the country (who.int), to suggest the epidemic hazard's
Historical of occurrence rating (H11 by default, RaSettings.who_hazard).

WHO publishes its outbreak news as an OData feed, GET /api/news/diseaseoutbreaknews, with
$filter, $select, $orderby, $top and $skip. Each item names its countries by WHO's ids
(regionscountries). An item counts for the country when it carries the country's id
(WHO_DON_COUNTRY_ID, Indonesia's by default) or names the country in its title.

- `flask ra sync-outbreaks` reads it now. `flask ra run-reminders` (every 30 minutes) reads it
  once a day (`sync_if_due`), and after a failure again after RETRY_AFTER.
- A read replaces every row (ra_outbreak_news). The country has a few hundred items at most.
- `view()` counts the items of the window (the last RaSettings.dibi_years years, like DIBI) and
  gives the rating of the workbook's Historical of occurrence scale.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from flask import current_app

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaOutbreakNews, User
from ..admin import audit
from . import admin_config
from .dibi import historical_rating, year_range

DEFAULT_BASE_URL = "https://www.who.int"
FEED = "/api/news/diseaseoutbreaknews"
ITEM_URL = "https://www.who.int/emergencies/disease-outbreak-news/item/"
SOURCE = "WHO Disease Outbreak News"
SOURCE_URL = "https://www.who.int/emergencies/disease-outbreak-news"
REPORT = 20
REPORT_YEARS_LIMIT = 200
PAGE = 100
EVERY = timedelta(days=1)
RETRY_AFTER = timedelta(hours=6)
TIMEOUT = 60
USER_AGENT = "BCM Tools (RA outbreak news)"
LATEST = 5
MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ),
        start=1,
    )
}

# Every item about the country, as the feed answers them.
Feeder = Callable[[], list[dict]]


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | date | None) -> str | None:
    if moment is None:
        return None
    return f"{moment.isoformat()}Z" if isinstance(moment, datetime) else moment.isoformat()


def _country() -> tuple[str, str]:
    config = current_app.config
    return config.get("WHO_DON_COUNTRY", "Indonesia"), config.get("WHO_DON_COUNTRY_ID", "")


# --- reading the feed ------------------------------------------------------------------------


def query(country: str, country_id: str, skip: int = 0) -> str:
    """The feed's query for one page of the country's items."""
    name = country.replace("'", "''")
    terms = [f"contains(Title,'{name}')"]
    if re.fullmatch(r"[0-9a-fA-F-]{36}", country_id or ""):
        terms.insert(0, f"regionscountries/any(x:x eq {country_id})")
    params = {
        "$filter": " or ".join(terms),
        "$select": "Title,DonId,UrlName,PublicationDate",
        "$orderby": "PublicationDate desc",
        "$top": str(PAGE),
        "$skip": str(skip),
    }
    return urllib.parse.urlencode(params, quote_via=urllib.parse.quote, safe="$,'():/")


def http_feeder(base_url: str | None = None, timeout: int = TIMEOUT) -> Feeder:
    base = (base_url or current_app.config.get("WHO_DON_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("WHO_DON_BASE_URL must be an https:// address.")
    country, country_id = _country()

    def read() -> list[dict]:
        items: list[dict] = []
        while True:
            request = urllib.request.Request(  # noqa: S310 (https only, checked above)
                f"{base}{FEED}?{query(country, country_id, len(items))}",
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                    page = json.loads(response.read().decode("utf-8")).get("value") or []
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:300]
                raise RuntimeError(f"HTTP {error.code} from WHO. {detail}") from None
            items.extend(page)
            if len(page) < PAGE or len(items) >= 5000:
                return items

    return read


def _published(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def occurred_on(item: dict) -> date | None:
    """The date the item is about. WHO republished its older items in 2024, so the publication
    date of "2004DON137" or "2012_08_10b-en" is 2024. Their names carry the real date or year."""
    published = _published(item.get("PublicationDate"))
    name = str(item.get("UrlName") or "")
    don = str(item.get("DonId") or "")
    found = re.match(r"(\d{4})_(\d{2})_(\d{2})", name)
    if found:
        try:
            return date(*map(int, found.groups()))
        except ValueError:
            pass
    found = re.search(r"(\d{1,2})-([a-z]+)-(\d{4})", name.lower())
    if found and found.group(2) in MONTHS:
        try:
            return date(int(found.group(3)), MONTHS[found.group(2)], int(found.group(1)))
        except ValueError:
            pass
    found = re.match(r"((?:19|20)\d{2})", don) or re.match(r"((?:19|20)\d{2})", name)
    if found:
        year = int(found.group(1))
        if published is None or published.year != year:
            return date(year, 1, 1)
    return published.date() if published else None


def to_row(item: dict, at: datetime) -> RaOutbreakNews | None:
    name = str(item.get("UrlName") or "").strip()
    on = occurred_on(item)
    if not name or on is None:
        return None
    return RaOutbreakNews(
        id=name[:128],
        don_id=(str(item.get("DonId") or "").strip() or None),
        title=str(item.get("Title") or name)[:500],
        occurred_on=on,
        published_at=_published(item.get("PublicationDate")),
        synced_at=at,
    )


def sync(feeder: Feeder | None = None, at: datetime | None = None) -> int:
    """Read the country's items and keep them in place of the last read. A failed read keeps
    what was read before and says why."""
    at = at or now()
    settings = admin_config.settings()
    settings.who_tried_at = at
    try:
        items = (feeder or http_feeder())()
        rows = {}
        for item in items:
            row = to_row(item, at)
            if row is not None:
                rows[row.id] = row
        if items and not rows:
            raise RuntimeError(f"{len(items)} items came back but none could be read.")
    except Exception as error:  # noqa: BLE001 (any failure is reported)
        db.session.rollback()
        settings = admin_config.settings()
        settings.who_tried_at = at
        settings.who_error = str(error)[:500]
        db.session.commit()
        raise
    db.session.execute(db.delete(RaOutbreakNews))
    db.session.add_all(rows.values())
    settings.who_synced_at = at
    settings.who_error = None
    db.session.commit()
    return len(rows)


def is_due(settings, at: datetime) -> bool:
    if not settings.who_enabled:
        return False
    if settings.who_error and settings.who_tried_at and at - settings.who_tried_at < RETRY_AFTER:
        return False
    return settings.who_synced_at is None or at - settings.who_synced_at >= EVERY


def sync_if_due(feeder: Feeder | None = None, at: datetime | None = None) -> int | None:
    """The scheduled read: once a day while switched on (and WHO_DON_SCHEDULED, off in tests)."""
    at = at or now()
    if feeder is None and not current_app.config.get("WHO_DON_SCHEDULED", True):
        return None
    if not is_due(admin_config.settings(), at):
        return None
    return sync(feeder, at)


# --- the hazard page's suggestion --------------------------------------------------------------


def view(
    at: datetime | None = None, from_year: int | None = None, to_year: int | None = None
) -> dict:
    """The country's outbreak news over the review years, for the hazard RaSettings.who_hazard."""
    at = at or now()
    settings = admin_config.settings()
    from_year, to_year, start, end = year_range(from_year, to_year, at)
    country, _id = _country()
    rows = db.session.scalars(
        db.select(RaOutbreakNews)
        .where(
            RaOutbreakNews.occurred_on >= start.date(),
            RaOutbreakNews.occurred_on <= end.date(),
        )
        .order_by(RaOutbreakNews.occurred_on.desc(), RaOutbreakNews.id)
    ).all()
    return {
        "hazard_code": settings.who_hazard,
        "enabled": bool(settings.who_enabled),
        "synced_at": _iso(settings.who_synced_at),
        "country": country,
        "years": to_year - from_year + 1,
        "from_year": from_year,
        "to_year": to_year,
        "from": start.date().isoformat(),
        "to": end.date().isoformat(),
        "events": len(rows),
        "rating": historical_rating(len(rows)),
        "items": [
            {"title": row.title, "on": _iso(row.occurred_on), "url": f"{ITEM_URL}{row.id}"}
            for row in rows[:LATEST]
        ],
    }


# --- the building map's report ------------------------------------------------------------------


def report(limit: int = REPORT, from_year: int | None = None, to_year: int | None = None) -> dict:
    """The country's outbreak news, newest first, for the building map's WHO tab: the latest
    `limit`, or every item of the years asked for (at most REPORT_YEARS_LIMIT)."""
    settings = admin_config.settings()
    country, _id = _country()
    statement = db.select(RaOutbreakNews)
    filtered = from_year is not None or to_year is not None
    if from_year is not None:
        statement = statement.where(RaOutbreakNews.occurred_on >= date(from_year, 1, 1))
    if to_year is not None:
        statement = statement.where(RaOutbreakNews.occurred_on <= date(to_year, 12, 31))
    matching = db.session.scalar(db.select(db.func.count()).select_from(statement.subquery()))
    rows = db.session.scalars(
        statement.order_by(RaOutbreakNews.occurred_on.desc(), RaOutbreakNews.id).limit(
            REPORT_YEARS_LIMIT if filtered else limit
        )
    ).all()
    first, last = db.session.execute(
        db.select(db.func.min(RaOutbreakNews.occurred_on), db.func.max(RaOutbreakNews.occurred_on))
    ).one()
    return {
        "enabled": bool(settings.who_enabled),
        "synced_at": _iso(settings.who_synced_at),
        "error": settings.who_error,
        "country": country,
        "hazard_code": settings.who_hazard,
        "total": db.session.scalar(db.select(db.func.count(RaOutbreakNews.id))),
        "matching": matching,
        "from_year": from_year,
        "to_year": to_year,
        "first_year": first.year if first else None,
        "last_year": last.year if last else None,
        "items": [
            {
                "id": row.id,
                "don_id": row.don_id,
                "title": row.title,
                "on": _iso(row.occurred_on),
                "url": f"{ITEM_URL}{row.id}",
            }
            for row in rows
        ],
        "source": SOURCE,
        "source_url": SOURCE_URL,
    }


# --- RA configuration > API settings --------------------------------------------------------


def status_view(settings=None) -> dict:
    settings = settings or admin_config.settings()
    country, _id = _country()
    count, first, last = db.session.execute(
        db.select(
            db.func.count(RaOutbreakNews.id),
            db.func.min(RaOutbreakNews.occurred_on),
            db.func.max(RaOutbreakNews.occurred_on),
        )
    ).one()
    return {
        "enabled": bool(settings.who_enabled),
        "hazard_code": settings.who_hazard,
        "country": country,
        "synced_at": _iso(settings.who_synced_at),
        "tried_at": _iso(settings.who_tried_at),
        "error": settings.who_error,
        "rows": count,
        "first": _iso(first),
        "last": _iso(last),
        "source": f"{current_app.config.get('WHO_DON_BASE_URL') or DEFAULT_BASE_URL}{FEED}",
    }


def set_settings(data, actor: User | None, known_codes: set[str]) -> dict:
    """Switch the daily read on or off, and the hazard the news counts for."""
    if "hazard_code" in data.model_fields_set and data.hazard_code not in known_codes:
        raise ValidationFailed({"hazard_code": f"{data.hazard_code} is not an RA hazard."})
    row = admin_config.settings()
    before = status_view(row)
    row.who_enabled = data.enabled
    # Master hazard keeps the link now: a client that sends none leaves it as it is.
    if "hazard_code" in data.model_fields_set:
        row.who_hazard = data.hazard_code
    row.updated_by = actor
    db.session.flush()
    after = status_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in ("enabled", "hazard_code")
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.outbreak_settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return after
