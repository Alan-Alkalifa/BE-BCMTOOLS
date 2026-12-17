"""Master data > Master hazard: which records of each outside source count as each RA hazard.

The links are kept where each source reads them (RaSettings): `dibi_hazards` (BNPB category),
`gdacs_hazards` (GDACS event type), `weather_hazard` and `quake_hazard` (BMKG's two feeds),
`firms_hazard` (NASA FIRMS), `who_hazard` (WHO's outbreak news) and `openaq_hazard` (OpenAQ's
air quality). A value counts as one hazard at most, so picking one that another hazard has moves
it. Every feed (all but BNPB's categories and GDACS's types) always counts as some hazard.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaPastDisaster, RaSettings, User
from ..admin import audit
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
BMKG_NAMES = {"weather": "Weather warnings", "quake": "Earthquakes"}
FIRMS_NAMES = {"fires": "Fires"}
WHO_NAMES = {"news": "Outbreak news"}
OPENAQ_NAMES = {"air": "Air quality"}
SOURCES = ("bnpb", "gdacs", "bmkg", "firms", "who", "openaq")
# The feeds that always belong to exactly one hazard.
SINGLE = {
    "weather": "Weather warnings",
    "quake": "Earthquakes from BMKG",
    "fires": "Fires",
    "news": "Outbreak news",
    "air": "Air quality",
}


def _bnpb_names(settings: RaSettings) -> dict[str, str]:
    """BNPB's categories by key, named as BNPB stores them: every category kept, and those the
    links name before any record of them was read."""
    names: dict[str, str] = {}
    stored = db.session.scalars(db.select(RaPastDisaster.category).distinct()).all()
    for name in sorted(name for name in stored if name):
        names.setdefault(dibi.category_key(name), name)
    for key in (*dibi.DEFAULT_HAZARDS, *dibi.hazard_map(settings)):
        names.setdefault(key, key.capitalize())
    return dict(sorted(names.items(), key=lambda item: item[1].casefold()))


def _current(settings: RaSettings) -> dict[str, dict[str, str]]:
    """Per source, value -> hazard code."""
    return {
        "bnpb": dibi.hazard_map(settings),
        "gdacs": {kind: code for kind, code in gdacs.hazards_of(settings).items() if code},
        "bmkg": {"weather": settings.weather_hazard, "quake": bmkg.earthquake_hazard_code()},
        "firms": {"fires": settings.firms_hazard},
        "who": {"news": settings.who_hazard},
        "openaq": {"air": settings.openaq_hazard},
    }


def _options(settings: RaSettings) -> dict[str, dict[str, str]]:
    return {
        "bnpb": _bnpb_names(settings),
        "gdacs": GDACS_NAMES,
        "bmkg": BMKG_NAMES,
        "firms": FIRMS_NAMES,
        "who": WHO_NAMES,
        "openaq": OPENAQ_NAMES,
    }


def view() -> dict:
    """Every hazard with its type, group and what counts as it per source, and each source's
    values to pick from."""
    settings = admin_config.settings()
    known = crisis.hazards()
    types = crisis.hazard_types(known)
    current = _current(settings)
    options = _options(settings)
    return {
        "hazards": [
            {
                "code": code,
                "name": hazard.short_name or hazard.name,
                "group": hazard.category.name,
                "type": types[code],
                **{
                    source: [
                        value for value in options[source] if current[source].get(value) == code
                    ]
                    for source in SOURCES
                },
            }
            for code, hazard in known.items()
        ],
        "options": {
            source: [{"value": value, "label": label} for value, label in values.items()]
            for source, values in options.items()
        },
    }


def save(code: str, links: dict[str, list[str]], actor: User | None) -> dict:
    """What counts as hazard `code` from now on, per source; a value picked from another hazard
    moves here. One transaction, audited with what was added and removed."""
    known = crisis.hazards()
    if code not in known:
        raise ValidationFailed({"hazard": "This hazard isn't in the RA configuration."})
    settings = admin_config.settings()
    current = _current(settings)
    options = _options(settings)
    changed: dict[str, dict] = {}
    for source in SOURCES:
        picked = set(links[source])
        unknown = sorted(picked - set(options[source]))
        if unknown:
            raise ValidationFailed({source: "Choose from the list."})
        held = {value for value, owner in current[source].items() if owner == code}
        added, removed = picked - held, (held & set(options[source])) - picked
        for value in sorted(removed & set(SINGLE)):
            raise ValidationFailed(
                {
                    source: f"{SINGLE[value]} must count as one hazard. To move it, pick it on"
                    " the other hazard."
                }
            )
        if added or removed:
            names = options[source]
            changed[source] = {
                "added": [names[value] for value in sorted(added)],
                "removed": [names[value] for value in sorted(removed)],
                "moved_from": {
                    names[value]: current[source][value]
                    for value in sorted(added)
                    if current[source].get(value)
                },
            }
        for value in removed:
            del current[source][value]
        for value in added:
            current[source][value] = code
    if not changed:
        return view()
    if "bnpb" in changed:
        settings.dibi_hazards = dict(sorted(current["bnpb"].items()))
    if "gdacs" in changed:
        types = dict(sorted(current["gdacs"].items()))
        settings.gdacs_hazards = None if types == gdacs.DEFAULT_HAZARDS else types
    if "bmkg" in changed:
        added_names = changed["bmkg"]["added"]
        if BMKG_NAMES["weather"] in added_names:
            settings.weather_hazard = code
        if BMKG_NAMES["quake"] in added_names:
            settings.quake_hazard = code
    if "firms" in changed:
        settings.firms_hazard = code
    if "who" in changed:
        settings.who_hazard = code
    if "openaq" in changed:
        settings.openaq_hazard = code
    settings.updated_by = actor
    audit.record(
        "ra.hazard_links_updated",
        actor,
        detail={"hazard": code, "name": known[code].short_name, "changed": changed},
    )
    db.session.commit()
    return view()
