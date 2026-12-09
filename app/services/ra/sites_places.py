"""The Sites admin's corrections of the emergency places, pulled back from SPAPM's Sites app.

The Sites app answers `GET {SITES_URL}/api/integrations/bcmtools/emergency-places` to the shared
key (SITES_PULL_KEY, by default SITES_SYNC_KEY) sent as `X-Sites-Sync-Key`: the places its admin
filled in or corrected, matched by BCM Tools' id (what services/ra/emergency_places.py exports).

- **Which edit wins.** A place's admin columns are replaced only when the Sites edit's
  `admin_updated_at` is newer than the one stored; an older or equal one is ignored. What is
  applied keeps Sites' `admin_updated_at`, `admin_source` and `verified_by_name` as sent, so it is
  never taken for a new edit made here.
- **Reading.** `flask ra run-reminders` reads when due (every 30 minutes, SITES_EMERGENCY_PLACES_
  SCHEDULED, off in tests): what changed since the last good read, and everything once a day.
  Until the Sites app has the endpoint (404) the reason is only kept in the status.
"""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.request import Request, urlopen

from flask import current_app

from ...extensions import db
from ...models import RaEmergencyPlace
from ..sanitize import clean_text
from . import admin_config, fetch
from .emergency_places import FIELD_LIMITS, SOURCES, STATUSES
from .sites_events import KEY_HEADER, OVERLAP, Unusable, base_url, pull_key

PATH = "/api/integrations/bcmtools/emergency-places"
USER_AGENT = "BCM-Tools/1.0 (emergency places from Sites)"
PAGE_SIZE = 500
MAX_PAGES = 100
MAX_BYTES = 8 * 1024 * 1024
RUN_SECONDS = 120
EVERY = timedelta(minutes=30)
FULL_EVERY = timedelta(days=1)
ERROR_LIMIT = 500
NOT_YET = "The Sites app doesn't offer the emergency places yet."


@dataclass
class SyncResult:
    full: bool = False
    pages: int = 0
    read: int = 0
    applied: int = 0
    ignored: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(moment: datetime | None) -> str | None:
    return f"{moment.isoformat(timespec='seconds')}Z" if moment else None


def configured() -> bool:
    return bool(base_url() and pull_key())


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return clean_text(value)[:limit].strip() or None


def _line(value, limit: int) -> str | None:
    text = _text(value, limit)
    return " ".join(text.split()) if text else None


def page_url(page: int, since: datetime | None) -> str:
    """The address of one page, made only from SITES_URL and our own values."""
    base = base_url()
    local = current_app.config.get("APP_ENV") in ("local", "test", "testing")
    if not base.startswith("https://") and not (local and base.startswith("http://")):
        raise fetch.Failed("SITES_URL must start with https://", retry=False)
    params: dict[str, str | int] = {"page": page, "page_size": PAGE_SIZE}
    if since is not None:
        params["updated_since"] = f"{since.replace(microsecond=0).isoformat()}Z"
    return f"{base}{PATH}?{urllib.parse.urlencode(params)}"


def _read_page(url: str, seconds: float) -> dict:
    request = Request(  # noqa: S310 (https, or http on a local machine: page_url checks it)
        url,
        headers={
            KEY_HEADER: pull_key(),
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "ngrok-skip-browser-warning": "1",
        },
    )
    return fetch.read_json(urlopen, request, seconds, MAX_BYTES)


def apply(items: list, at: datetime, result: SyncResult) -> None:
    """Take each Sites edit that is newer than the one stored, by BCM Tools' id."""
    for item in items:
        result.read += 1
        place_id = item.get("id") if isinstance(item, dict) else None
        sent = _moment(item.get("admin_updated_at")) if isinstance(item, dict) else None
        if not isinstance(place_id, int) or isinstance(place_id, bool) or sent is None:
            result.skipped += 1
            continue
        row = db.session.get(RaEmergencyPlace, place_id)
        if row is None:
            result.skipped += 1
            continue
        if row.admin_updated_at is not None and sent <= row.admin_updated_at:
            result.ignored += 1
            continue
        status = item.get("status")
        row.name = _line(item.get("name"), FIELD_LIMITS["name"])
        row.address = _text(item.get("address"), FIELD_LIMITS["address"])
        row.phone = _line(item.get("phone"), FIELD_LIMITS["phone"])
        row.notes = _text(item.get("notes"), FIELD_LIMITS["notes"])
        row.status = status if status in STATUSES else None
        row.verified_by_name = _line(item.get("verified_by_name"), FIELD_LIMITS["by"])
        row.verified_at = _moment(item.get("verified_at"))
        row.admin_updated_at = sent
        source = item.get("admin_source")
        row.admin_source = source if source in SOURCES else "sites"
        row.updated_at = at
        result.applied += 1


def sync(full: bool = False, at: datetime | None = None) -> SyncResult:
    """Read the Sites app now: what changed since the last good read, or everything (`full`, or
    when it was never read)."""
    at = at or now()
    settings = admin_config.settings()
    since = None if full else settings.sites_places_read_at
    full = since is None
    result = SyncResult(full=full)
    settings.sites_places_tried_at = at
    db.session.commit()
    quiet = False
    if not configured():
        result.errors.append("Set SITES_URL and the shared key (SITES_PULL_KEY or SITES_SYNC_KEY).")
    else:
        deadline = time.monotonic() + RUN_SECONDS
        try:
            page: int | None = 1
            while page is not None:
                if result.pages >= MAX_PAGES:
                    raise Unusable(f"more than {MAX_PAGES} pages")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise fetch.Failed("the read took too long")
                timeout = float(current_app.config.get("SITES_TIMEOUT_SECONDS", 20))
                answer = _read_page(
                    page_url(page, since - OVERLAP if since else None), min(timeout, left)
                )
                result.pages += 1
                items = answer.get("items")
                if not isinstance(items, list):
                    raise Unusable("the answer has no items")
                apply(items, at, result)
                following = answer.get("next")
                if following is None:
                    page = None
                elif isinstance(following, int) and following == page + 1:
                    page = following
                else:
                    raise Unusable("the answer's next page isn't the one after")
            db.session.commit()
        except fetch.Refused as error:
            db.session.rollback()
            result.errors.append(f"The Sites app refused the key ({error}).")
        except (fetch.Failed, Unusable) as error:
            db.session.rollback()
            if str(error) == "HTTP 404":
                result.errors.append(NOT_YET)
                quiet = True
            else:
                result.errors.append(f"The Sites app couldn't be read: {error}.")
        except Exception as error:  # noqa: BLE001 (e.g. a value the database refuses)
            db.session.rollback()
            current_app.logger.exception("Sites emergency places: unexpected error")
            result.errors.append(f"The Sites app couldn't be read: {type(error).__name__}.")
    settings = admin_config.settings()
    settings.sites_places_tried_at = at
    if not result.errors:
        settings.sites_places_read_at = at
        if full:
            settings.sites_places_full_at = at
    settings.sites_places_error = "\n".join(result.errors)[:ERROR_LIMIT] or None
    db.session.commit()
    if result.errors and not quiet:
        current_app.logger.warning("Sites emergency places not read: %s", result.errors[0])
    return result


def sync_if_due(at: datetime | None = None, scheduled: bool | None = None) -> SyncResult | None:
    """The scheduled read: when switched on, configured and 30 minutes after the last try; a
    full read once a day."""
    at = at or now()
    on = (
        current_app.config.get("SITES_EMERGENCY_PLACES_SCHEDULED", True)
        if scheduled is None
        else scheduled
    )
    if not on or not configured():
        return None
    settings = admin_config.settings()
    tried = settings.sites_places_tried_at
    if tried is not None and at - tried < EVERY:
        return None
    full_at = settings.sites_places_full_at
    return sync(full=full_at is None or at - full_at >= FULL_EVERY, at=at)


def summary(result: SyncResult) -> str:
    if result.errors:
        return f"Sites emergency places not read: {result.errors[0]}"
    kind = "Full read" if result.full else "Changes"
    return (
        f"{kind}: {result.applied} places updated from Sites, {result.ignored} older edits "
        f"ignored, {result.skipped} unknown ({result.pages} pages)."
    )


def status_view(settings=None) -> dict:
    settings = settings or admin_config.settings()
    return {
        "configured": configured(),
        "read_at": _iso(settings.sites_places_read_at),
        "full_at": _iso(settings.sites_places_full_at),
        "tried_at": _iso(settings.sites_places_tried_at),
        "error": settings.sites_places_error,
    }
