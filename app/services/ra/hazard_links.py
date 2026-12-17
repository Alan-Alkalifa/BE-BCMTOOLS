"""RA configuration > Hazards and guides > Data sources: which records of each outside source
count as which RA hazard.

The links are live (not part of a version) and kept where each source reads them (RaSettings):
`dibi_hazards` (BNPB category), `gdacs_hazards` (GDACS event type), `weather_hazard` and
`quake_hazard` (BMKG's two feeds), `firms_hazard` (NASA FIRMS), `who_hazard` (WHO's outbreak
news) and `openaq_hazard` (OpenAQ's air quality). A BNPB category or a GDACS event type counts
as one hazard or none; every feed always counts as one.
"""

from __future__ import annotations

from datetime import datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAirDaily,
    RaEarthquake,
    RaFirmsDaily,
    RaGdacsEvent,
    RaOutbreakNews,
    RaPastDisaster,
    RaSettings,
    RaWeatherWarning,
    User,
)
from ..admin import audit
from ..scca.workdays import LOCAL_OFFSET
from . import admin_config, bmkg, crisis, dibi, gdacs

# GDACS's event types as BCM staff name them.
GDACS_NAMES = {
    "EQ": "Earthquakes",
    "TC": "Tropical cyclones",
    "FL": "Floods",
    "VO": "Volcanoes",
    "DR": "Droughts",
    "WF": "Wildfires",
}
# The feeds, which always count as exactly one hazard: source -> value -> name.
FEEDS = {
    "bmkg": {"quake": "Earthquakes", "weather": "Weather warnings"},
    "firms": {"fires": "Fires"},
    "who": {"news": "Outbreak news"},
    "openaq": {"air": "Air quality"},
}
SOURCES = ("bnpb", "gdacs", *FEEDS)


def _bnpb_names(settings: RaSettings) -> dict[str, str]:
    """BNPB's categories by key, named as BNPB stores them: every category kept, the defaults'
    and those already linked."""
    names: dict[str, str] = {}
    stored = db.session.scalars(db.select(RaPastDisaster.category).distinct()).all()
    for name in sorted(name for name in stored if name):
        names.setdefault(dibi.category_key(name), name)
    for key in (*dibi.DEFAULT_HAZARDS, *dibi.hazard_map(settings)):
        names.setdefault(key, key.capitalize())
    return dict(sorted(names.items(), key=lambda item: item[1].casefold()))


def _names(settings: RaSettings) -> dict[str, dict[str, str]]:
    """Per source, every value that can count as a hazard: value -> name."""
    return {"bnpb": _bnpb_names(settings), "gdacs": GDACS_NAMES, **FEEDS}


def _current(settings: RaSettings) -> dict[str, dict[str, str]]:
    """Per source, value -> the hazard it counts as now."""
    return {
        "bnpb": dibi.hazard_map(settings),
        "gdacs": {kind: code for kind, code in gdacs.hazards_of(settings).items() if code},
        "bmkg": {"quake": bmkg.earthquake_hazard_code(), "weather": settings.weather_hazard},
        "firms": {"fires": settings.firms_hazard},
        "who": {"news": settings.who_hazard},
        "openaq": {"air": settings.openaq_hazard},
    }


def _day(value) -> str | None:
    """A stored date or UTC time as the WIB date people see."""
    if isinstance(value, datetime):
        value = (value + LOCAL_OFFSET).date()
    return value.isoformat() if value else None


def _count(model, column) -> tuple[int, str | None]:
    total, last = db.session.execute(
        db.select(db.func.count(), db.func.max(column)).select_from(model)
    ).one()
    return total, _day(last)


def _kept() -> dict[str, dict[str, tuple[int, str | None]]]:
    """Per source and value, how many records BCM Tools has stored and the newest one's date."""
    bnpb: dict[str, tuple[int, datetime | None]] = {}
    for name, total, last in db.session.execute(
        db.select(
            RaPastDisaster.category, db.func.count(), db.func.max(RaPastDisaster.occurred_at)
        ).group_by(RaPastDisaster.category)
    ):
        if not name:
            continue
        key = dibi.category_key(name)
        held, newest = bnpb.get(key, (0, None))
        bnpb[key] = (held + total, max(filter(None, (newest, last)), default=None))
    alerts = db.session.execute(
        db.select(
            RaGdacsEvent.event_type, db.func.count(), db.func.max(RaGdacsEvent.from_at)
        ).group_by(RaGdacsEvent.event_type)
    )
    return {
        # DIBI's times are already local.
        "bnpb": {
            key: (total, last.date().isoformat() if last else None)
            for key, (total, last) in bnpb.items()
        },
        "gdacs": {kind: (total, _day(last)) for kind, total, last in alerts},
        "bmkg": {
            "quake": _count(RaEarthquake, RaEarthquake.occurred_at),
            "weather": _count(RaWeatherWarning, RaWeatherWarning.effective_at),
        },
        # One per building and day.
        "firms": {"fires": _count(RaFirmsDaily, RaFirmsDaily.day)},
        "who": {"news": _count(RaOutbreakNews, RaOutbreakNews.occurred_on)},
        "openaq": {"air": _count(RaAirDaily, RaAirDaily.day)},
    }


def view() -> dict:
    """Every source with its values (the hazard each counts as, or none, and what is stored of
    it), and the hazards to pick from."""
    settings = admin_config.settings()
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    current, kept, names = _current(settings), _kept(), _names(settings)
    return {
        "hazards": [
            {"code": code, "name": hazard.short_name or hazard.name, "type": types[code]}
            for code, hazard in known.items()
        ],
        "sources": {
            source: [
                {
                    "value": value,
                    "label": label,
                    # A hazard no longer in the configuration counts as not picked.
                    "hazard_code": code if (code := current[source].get(value)) in known else None,
                    "records": kept[source].get(value, (0, None))[0],
                    "last": kept[source].get(value, (0, None))[1],
                }
                for value, label in names[source].items()
            ]
            for source in SOURCES
        },
    }


def save(links: dict[str, list[dict]], actor: User | None) -> dict:
    """The rows of every source at once: a BNPB category or GDACS event type left out counts as
    no hazard. One transaction, audited with what changed per source."""
    known = crisis.hazards()
    settings = admin_config.settings()
    current, names = _current(settings), _names(settings)
    wanted: dict[str, dict[str, str]] = {}
    for source in SOURCES:
        rows = {row["value"]: row["hazard_code"] for row in links[source]}
        if len(rows) != len(links[source]) or set(rows) - set(names[source]):
            raise ValidationFailed({source: "Each one can be listed once, from the list."})
        if set(rows.values()) - set(known):
            raise ValidationFailed({source: "Pick a hazard from the list."})
        if source in FEEDS and set(rows) != set(FEEDS[source]):
            raise ValidationFailed({source: "Pick a hazard for every row."})
        wanted[source] = rows

    def hazard(code: str) -> str:
        return known[code].short_name or known[code].name if code in known else code

    changed: dict[str, dict] = {}
    for source in SOURCES:
        before, after = current[source], wanted[source]
        if before == after:
            continue
        label = names[source]
        changed[source] = {
            "added": [f"{label[v]}: {hazard(after[v])}" for v in sorted(set(after) - set(before))],
            "removed": [
                f"{label.get(v, v)}: {hazard(before[v])}" for v in sorted(set(before) - set(after))
            ],
            "changed": [
                f"{label[v]}: {hazard(before[v])} to {hazard(after[v])}"
                for v in sorted(set(before) & set(after))
                if before[v] != after[v]
            ],
        }
    if not changed:
        return view()
    if "bnpb" in changed:
        settings.dibi_hazards = dict(sorted(wanted["bnpb"].items()))
    if "gdacs" in changed:
        types = dict(sorted(wanted["gdacs"].items()))
        settings.gdacs_hazards = None if types == gdacs.DEFAULT_HAZARDS else types
    if "bmkg" in changed:
        settings.weather_hazard = wanted["bmkg"]["weather"]
        # Kept empty, the hazard named for earthquakes counts.
        if wanted["bmkg"]["quake"] != current["bmkg"]["quake"]:
            settings.quake_hazard = wanted["bmkg"]["quake"]
    if "firms" in changed:
        settings.firms_hazard = wanted["firms"]["fires"]
    if "who" in changed:
        settings.who_hazard = wanted["who"]["news"]
    if "openaq" in changed:
        settings.openaq_hazard = wanted["openaq"]["air"]
    settings.updated_by = actor
    audit.record("ra.hazard_links_updated", actor, detail={"changed": changed})
    db.session.commit()
    return view()
