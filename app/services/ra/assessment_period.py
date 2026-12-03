"""RA configuration > Assessment period: when New building and Annual review RAs can be started.

The BCM administrator opens a period (for example October to December). Outside it nobody can
start a New building or an Annual review RA: they wait for the next open period. A Structural
change can always be started, RAs already started (drafts, returned, in sign-off) go on, and
the renewal due date does not change. Per module (RA head office, RA Branch); the branch can use
the head office's setting. Off by default, so nothing changes until an administrator turns it on.

The open time is set one of two ways:
- Dates: one or more periods, each a first and a last day (included), the same every year
  ("repeat every year": only day and month count, so 1 Dec to 31 Jan works) or exactly those
  dates, once. Periods that touch or overlap are one.
- Quarters: Q1 (Jan to Mar), Q2 (Apr to Jun), Q3 (Jul to Sep), Q4 (Oct to Dec), every year.
Dates are WIB calendar days.

`status()` answers whether a module is open on a day, until when and when it next opens;
`ensure_open()` is what every place that starts an RA calls (assessments.create and update, the
import, Start renewal and Generate annual review).
"""

from __future__ import annotations

import calendar
from datetime import date

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import User
from ..admin import audit
from ..scca.workdays import local_today
from . import admin_config

KINDS = ("head_office", "branch")
MODES = ("dates", "quarters")
# The reasons the period limits. A Structural change is never limited.
LIMITED_REASONS = ("new_building", "annual_review")
LIMITED_WORDS = "New building and Annual review"
QUARTERS = {
    1: ((1, 1), (3, 31)),
    2: ((4, 1), (6, 30)),
    3: ((7, 1), (9, 30)),
    4: ((10, 1), (12, 31)),
}
QUARTER_LABELS = {
    1: "Q1 (Jan to Mar)",
    2: "Q2 (Apr to Jun)",
    3: "Q3 (Jul to Sep)",
    4: "Q4 (Oct to Dec)",
}
# How many years ahead the next open periods are looked for.
HORIZON_YEARS = 5
UPCOMING = 3
MAX_PERIODS = 12


def today() -> date:
    """ "Now" for the period: today in WIB. Tests replace it with a fixed day."""
    return local_today()


def fmt(day: date) -> str:
    """31 Dec 2026."""
    return f"{day.day} {day:%b %Y}"


# --- the stored setting ------------------------------------------------------------------------


def _day(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _periods(raw: dict) -> list[dict]:
    """The saved date periods. A setting saved while there could be only one has `start_date` and
    `end_date` of its own: it is read as one period."""
    saved = raw.get("periods")
    if saved is None:
        saved = [raw] if raw.get("start_date") or raw.get("end_date") else []
    return [
        {"start_date": _day(item.get("start_date")), "end_date": _day(item.get("end_date"))}
        for item in saved
        if isinstance(item, dict)
    ]


def _dated(periods: list[dict]) -> list[tuple[date, date]]:
    """The periods that say both days."""
    return [
        (item["start_date"], item["end_date"])
        for item in periods
        if item["start_date"] is not None and item["end_date"] is not None
    ]


def _rule(raw: dict | None) -> dict:
    """One module's setting with its defaults: off, Dates, repeating every year, all quarters."""
    raw = raw or {}
    quarters = sorted({q for q in raw.get("quarters") or [] if q in QUARTERS}) or list(QUARTERS)
    return {
        "limit": bool(raw.get("limit")),
        "mode": raw.get("mode") if raw.get("mode") in MODES else "dates",
        "periods": _periods(raw),
        "repeat_yearly": raw.get("repeat_yearly", True) is not False,
        "quarters": quarters,
    }


def stored(kind: str) -> dict:
    """The setting saved for `kind` (the branch's also says whether it follows the head office)."""
    saved = admin_config.settings().assessment_period or {}
    rule = _rule(saved.get(kind))
    if kind == "branch":
        rule["same_as_head_office"] = (saved.get("branch") or {}).get(
            "same_as_head_office", True
        ) is not False
    return rule


def effective(kind: str) -> tuple[str, dict]:
    """The module whose setting applies to `kind`, and that setting."""
    own = stored(kind)
    if kind == "branch" and own["same_as_head_office"]:
        return "head_office", stored("head_office")
    return kind, own


def _complete(rule: dict) -> bool:
    """A limit that is on and says when. An unfinished one limits nothing (validation stops it
    from being saved)."""
    if not rule["limit"]:
        return False
    if rule["mode"] == "quarters":
        return bool(rule["quarters"])
    return bool(_dated(rule["periods"]))


# --- when it is open ---------------------------------------------------------------------------


def _clamp(year: int, month: int, day: int) -> date:
    """29 Feb in a year that has none is 28 Feb."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _merge(spans: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """Periods that touch are one (Q4 then Q1 is one period, 1 Oct to 31 Mar)."""
    merged: list[tuple[date, date]] = []
    for start, end in sorted(spans):
        # A difference of days: a last day of 31 Dec 9999 has no day after it.
        if merged and (start - merged[-1][1]).days <= 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def windows(rule: dict, first_year: int, last_year: int) -> list[tuple[date, date]]:
    """The open periods that start in `first_year` to `last_year`, as (first day, last day)."""
    spans: list[tuple[date, date]] = []
    if rule["mode"] == "quarters":
        for year in range(first_year, last_year + 1):
            for quarter in rule["quarters"]:
                (start_month, start_day), (end_month, end_day) = QUARTERS[quarter]
                spans.append((date(year, start_month, start_day), date(year, end_month, end_day)))
    elif rule["repeat_yearly"]:
        for start, end in _dated(rule["periods"]):
            # Only day and month count; an end before the start is in the next year.
            crosses = (end.month, end.day) < (start.month, start.day)
            for year in range(first_year, last_year + 1):
                spans.append(
                    (
                        _clamp(year, start.month, start.day),
                        _clamp(year + 1 if crosses else year, end.month, end.day),
                    )
                )
    else:
        spans.extend(_dated(rule["periods"]))
    return _merge(spans)


def _span(start: date, end: date) -> dict:
    return {"start": start.isoformat(), "end": end.isoformat()}


def status(kind: str, on: date | None = None, rule: dict | None = None) -> dict:
    """Whether RAs of `kind` can be started on `on` (today): `open`, `until` (the last open day
    of the period it is in), `next_opens` and `next_until` (the next period), and the next three
    periods that have not ended (`upcoming`). `limited` is False when no limit applies. `rule`
    asks about a setting that is not saved (the preview of what is being typed)."""
    on = on or today()
    source, saved = effective(kind)
    rule = saved if rule is None else rule
    answer = {
        "limited": False,
        "open": True,
        "until": None,
        "next_opens": None,
        "next_until": None,
        "upcoming": [],
        "source": source,
    }
    if not _complete(rule):
        return answer
    spans = windows(rule, on.year - 1, on.year + HORIZON_YEARS)
    current = next(((s, e) for s, e in spans if s <= on <= e), None)
    ahead = [(s, e) for s, e in spans if s > on]
    answer["limited"] = True
    answer["open"] = current is not None
    # A period that runs to the end of the years looked at never closes (every quarter ticked,
    # or dates that cover the whole year): no end date to show.
    forever = current is not None and current[1] >= date(on.year + HORIZON_YEARS, 12, 31)
    answer["until"] = current[1] if current and not forever else None
    answer["next_opens"] = ahead[0][0] if ahead else None
    answer["next_until"] = ahead[0][1] if ahead else None
    answer["upcoming"] = [_span(s, e) for s, e in spans if e >= on][:UPCOMING]
    return answer


def sentence(state: dict) -> str:
    """The preview under the settings: "Open now until 31 Dec 2026" and so on."""
    if not state["limited"]:
        return "No limit: RAs can be started at any time."
    if state["open"]:
        return f"Open now until {fmt(state['until'])}" if state["until"] else "Open now"
    if state["next_opens"] is None:
        return "Closed now. It isn't open again yet."
    return f"Closed now. Opens on {fmt(state['next_opens'])} (until {fmt(state['next_until'])})"


def closed_message(state: dict) -> str:
    """Why a New building or an Annual review can't be started (the 409's text)."""
    opens = (
        f"It opens on {fmt(state['next_opens'])}."
        if state["next_opens"] is not None
        else "It isn't open again yet."
    )
    return f"The assessment period for {LIMITED_WORDS} is closed. {opens}"


def page_line(state: dict) -> str | None:
    """The line above the Manage list; None when there is no limit."""
    if not state["limited"]:
        return None
    if state["open"]:
        if state["until"] is None:
            return "The assessment period is open."
        return f"The assessment period is open until {fmt(state['until'])}."
    if state["next_opens"] is None:
        return f"The assessment period is closed. {LIMITED_WORDS} aren't open again yet."
    return f"The assessment period is closed. {LIMITED_WORDS} open on {fmt(state['next_opens'])}."


def page_view(kind: str) -> dict:
    """What the RA pages need (GET /api/ra/assessment-period): the state, the sentence for a
    disabled reason ("Opens on 1 Oct 2026") and the line above Manage."""
    state = status(kind)
    closed = state["limited"] and not state["open"]
    return {
        "kind": kind,
        **_state_view(state),
        "line": page_line(state),
        "message": closed_message(state) if closed else None,
        "reason_note": (
            (
                f"Opens on {fmt(state['next_opens'])}"
                if state["next_opens"]
                else "Not open again yet"
            )
            if closed
            else None
        ),
        "limited_reasons": list(LIMITED_REASONS),
    }


def _state_view(state: dict) -> dict:
    return {
        "limited": state["limited"],
        "open": state["open"],
        "until": state["until"].isoformat() if state["until"] else None,
        "next_opens": state["next_opens"].isoformat() if state["next_opens"] else None,
        "next_until": state["next_until"].isoformat() if state["next_until"] else None,
        "upcoming": state["upcoming"],
    }


def is_open(kind: str, reason: str | None, on: date | None = None) -> bool:
    """False only for a New building or an Annual review while the period is closed."""
    if reason not in LIMITED_REASONS:
        return True
    return status(kind, on)["open"]


def ensure_open(kind: str, reason: str | None, on: date | None = None) -> None:
    """409 when `reason` is New building or Annual review and the period of `kind` is closed.
    Called by every place that starts such an RA."""
    if reason not in LIMITED_REASONS:
        return
    state = status(kind, on)
    if not state["open"]:
        raise Conflict(closed_message(state))


# --- RA configuration > Assessment period ------------------------------------------------------


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _periods_view(periods: list[dict]) -> list[dict]:
    return [
        {"start_date": _iso(item["start_date"]), "end_date": _iso(item["end_date"])}
        for item in periods
    ]


def _stored_view(rule: dict) -> dict:
    return {
        "limit": rule["limit"],
        "mode": rule["mode"],
        "periods": _periods_view(rule["periods"]),
        "repeat_yearly": rule["repeat_yearly"],
        "quarters": rule["quarters"],
    }


def settings_view(kind: str) -> dict:
    """The setting of `kind` for the tab: what is saved, the module whose setting applies (the
    branch may use the head office's), and the preview with the next open periods."""
    own = stored(kind)
    source, _rule_in_use = effective(kind)
    row = admin_config.settings()
    first = _periods_view(own["periods"][:1])
    view = {
        "kind": kind,
        **_stored_view(own),
        # The first period on its own, for a frontend that knows only one.
        "start_date": first[0]["start_date"] if first else None,
        "end_date": first[0]["end_date"] if first else None,
        "effective_kind": source,
        "preview": {**_state_view(status(kind)), "text": sentence(status(kind))},
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "updated_by": row.updated_by.name if row.updated_by else None,
    }
    if kind == "branch":
        view["same_as_head_office"] = own["same_as_head_office"]
    return view


def validate(values: dict, kind: str) -> dict:
    """The setting to save, or 422 with a message per field. Nothing is asked while the limit is
    off (the choice is still kept)."""
    errors: dict[str, str] = {}
    mode = values.get("mode")
    if mode not in MODES:
        errors["mode"] = "Choose Dates or Quarters."
    quarters = sorted({q for q in values.get("quarters") or []})
    # A frontend that knows only one period sends `start_date` and `end_date` instead.
    single = values.get("periods") is None
    periods = values.get("periods") or []
    if single and (values.get("start_date") or values.get("end_date")):
        periods = [{"start_date": values.get("start_date"), "end_date": values.get("end_date")}]
    if len(periods) > MAX_PERIODS:
        errors["periods"] = f"At most {MAX_PERIODS} periods."
    if any(q not in QUARTERS for q in quarters):
        errors["quarters"] = "Use quarters 1 to 4."
    follows = kind == "branch" and values.get("same_as_head_office") is not False
    if values.get("limit") and not follows and not errors:
        if mode == "quarters" and not quarters:
            errors["quarters"] = "Tick at least one quarter."
        if mode == "dates":
            if not periods and not single:
                errors["periods"] = "Add at least one period."
            for index, item in enumerate(periods or ([{}] if single else [])):
                # The error names the field that was sent.
                prefix = "" if single else f"periods.{index}."
                start, end = item.get("start_date"), item.get("end_date")
                if start is None:
                    errors[f"{prefix}start_date"] = "Pick the first day."
                if end is None:
                    errors[f"{prefix}end_date"] = "Pick the last day."
                if start is not None and end is not None and end < start:
                    errors[f"{prefix}end_date"] = "The last day can't be before the first day."
    if errors:
        raise ValidationFailed(errors)
    saved = {
        "limit": bool(values.get("limit")),
        "mode": mode,
        # An untouched row (no day picked) is not kept.
        "periods": _periods_view(
            [
                {"start_date": item.get("start_date"), "end_date": item.get("end_date")}
                for item in periods
                if item.get("start_date") or item.get("end_date")
            ]
        ),
        "repeat_yearly": values.get("repeat_yearly") is not False,
        "quarters": quarters or list(QUARTERS),
    }
    if kind == "branch":
        saved["same_as_head_office"] = values.get("same_as_head_office") is not False
    return saved


def preview(kind: str, values: dict) -> dict:
    """What the setting being typed would say today, with nothing saved: the same checks as a
    save (422 with a message per field), then the state and its sentence."""
    saved = validate(values, kind)
    follows = kind == "branch" and saved["same_as_head_office"]
    rule = stored("head_office") if follows else _rule(saved)
    state = status(kind, rule=rule)
    return {**_state_view(state), "text": sentence(state)}


def set_settings(kind: str, values: dict, actor: User | None) -> dict:
    """Save `kind`'s setting (RA configuration > Assessment period), audited as
    ra.assessment_period_updated with what changed."""
    saved = validate(values, kind)
    row = admin_config.settings()
    before = _stored_view(stored(kind))
    if kind == "branch":
        before["same_as_head_office"] = stored("branch")["same_as_head_office"]
    whole = dict(row.assessment_period or {})
    whole[kind] = saved
    # Assigned as a new object so the JSON column notices the change.
    row.assessment_period = whole
    row.updated_by = actor
    db.session.flush()
    after = {key: saved[key] for key in before}
    changed = {
        key: {"from": before[key], "to": after[key]} for key in after if before[key] != after[key]
    }
    if changed:
        audit.record(
            "ra.assessment_period_updated",
            actor,
            target=row,
            detail={"kind": kind, "changed": changed},
        )
    db.session.commit()
    return settings_view(kind)
