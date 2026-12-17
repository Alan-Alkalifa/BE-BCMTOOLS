"""Administration > RA configuration > Past disasters and Emergency places: the live settings of
the sources that help rate an RA's hazards (BNPB's DIBI, WHO's outbreak news, OpenAQ's air
quality, BMKG's weather early warnings, WAQI's stations, GDELT's disaster news, Media Cloud's
archive, NASA FIRMS's fire hotspots, GDACS's alerts) and of the nearby emergency places of a
building's contacts. Not versioned, the same for RA and RA Branch.

Served under /api/admin/ra-config/*: read with ra.config.view, changed with ra.config.manage.
They were Sites configuration's tabs, so the old /api/admin/sites-config/* paths stay as
deprecated aliases of the same handlers (a frontend deployed before the move still calls them):
the aliases accept sites.config.* or ra.config.*, and say so in a Deprecation header. Remove
them once no deployed frontend uses them. BMKG's earthquakes and the disaster or incident per
hazard stay in api/ra/sites_config.py."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps

from flask import jsonify, make_response, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...schemas.ra import (
    AirQualitySettingsIn,
    DibiSettingsIn,
    FirmsSettingsIn,
    GdacsSettingsIn,
    GdeltSettingsIn,
    HazardLinksIn,
    MediacloudSettingsIn,
    NearbyEmergencySettingsIn,
    OutbreakSettingsIn,
    SitesEventsSettingsIn,
    WaqiSettingsIn,
    WeatherSettingsIn,
)
from ...services.ra import (
    admin_config,
    air_quality,
    crisis,
    dibi,
    dibi_records,
    emergency_places,
    firms,
    gdacs,
    gdelt,
    hazard_links,
    mediacloud,
    nearby,
    outbreaks,
    sites_events,
    waqi,
    weather,
)
from ...services.scca.workdays import LOCAL_OFFSET
from .. import api_bp
from .common import body

BASE = "/admin/ra-config"
DEPRECATED_BASE = "/admin/sites-config"
VIEW, MANAGE = "ra.config.view", "ra.config.manage"
SITES_VIEW, SITES_MANAGE = "sites.config.view", "sites.config.manage"


def live_source(method: str, suffix: str, *, manage: bool = False, alias: bool = True):
    """Serve one handler at `/admin/ra-config/<suffix>` (ra.config.view, or ra.config.manage
    for a change) and at the deprecated `/admin/sites-config/<suffix>` (either the RA or the
    Sites configuration permission). Both go through require_permission, so sign-in, the
    permission and, for a change, the CSRF check apply to each. A new source passes
    `alias=False`: it never had an old path, so it gets no deprecated one."""

    def decorator(view: Callable):
        def deprecated(*args, **kwargs):
            response = make_response(view(*args, **kwargs))
            response.headers["Deprecation"] = "true"
            response.headers["Link"] = (
                f'<{request.path.replace(DEPRECATED_BASE, BASE, 1)}>; rel="successor-version"'
            )
            return response

        wraps(view)(deprecated)
        new_codes = (MANAGE,) if manage else (VIEW,)
        old_codes = (MANAGE, SITES_MANAGE) if manage else (VIEW, SITES_VIEW)
        api_bp.add_url_rule(
            f"{BASE}/{suffix}",
            endpoint=view.__name__,
            view_func=require_permission(*new_codes)(view),
            methods=[method.upper()],
        )
        if alias:
            api_bp.add_url_rule(
                f"{DEPRECATED_BASE}/{suffix}",
                endpoint=f"{view.__name__}_deprecated",
                view_func=require_permission(*old_codes)(deprecated),
                methods=[method.upper()],
            )
        return view

    return decorator


# --- Master data > Master hazard ---------------------------------------------------------------


@live_source("get", "hazard-links", alias=False)
def ra_live_hazard_links():
    """Every hazard with its type, group and what counts as it per source, and each source's
    values to pick from."""
    return jsonify(hazard_links.view())


@live_source("put", "hazard-links/<code>", manage=True, alias=False)
def ra_live_set_hazard_links(code: str):
    """What counts as one hazard; a value of another hazard moves here."""
    return jsonify(hazard_links.save(code, body(HazardLinksIn).model_dump(), current_user()))


# --- past disasters (BNPB's DIBI) -------------------------------------------------------------


@live_source("get", "dibi")
def ra_live_dibi():
    """Past disasters from DIBI: on or off, how often, the window, the last read, the rows and
    the RA hazard of each DIBI category."""
    return jsonify(dibi.status_view())


@live_source("put", "dibi", manage=True)
def ra_live_set_dibi():
    known = set(crisis.hazards())
    return jsonify(dibi.set_settings(body(DibiSettingsIn), current_user(), known))


@live_source("post", "dibi/import", manage=True)
def ra_live_import_dibi():
    """Keep the records of a DIBI download (Excel or CSV, as dibi.bnpb.go.id's Tabular tab
    downloads it), for when the server can't read DIBI itself."""
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ValidationFailed({"file": "Choose DIBI's download (Excel or CSV)."})
    records = dibi.read_file(upload.filename, upload.read())
    result = dibi.import_records(records, current_user())
    return jsonify({**result, "status": dibi.status_view()})


@live_source("post", "dibi/read", manage=True)
def ra_live_read_dibi():
    """Read DIBI at the scheduler's next run (within 30 minutes), whatever the interval."""
    row = admin_config.settings()
    row.dibi_synced_at = row.dibi_tried_at = None
    db.session.commit()
    return jsonify(dibi.status_view(row))


@live_source("get", "dibi/records", alias=False)
def ra_live_dibi_records():
    """The stored DIBI records by area, one page of the table: `?page=&page_size=`, the search
    `?q=`, the filters `?event_type=&hazard_type=&hazard=&year=&affected=` and `?sort=&order=`
    (services/ra/dibi_records.py)."""
    query = dibi_records.parse(request.args)
    number, size = dibi_records.page_args(request.args)
    return jsonify(dibi_records.page(query, number, size))


@live_source("get", "dibi/records/area", alias=False)
def ra_live_dibi_record_area():
    """What happened in one area (`?area_key=`, under the same search and filters), grouped by
    hazard and year, and the area's buildings."""
    query = dibi_records.parse(request.args)
    return jsonify(dibi_records.area(request.args.get("area_key"), query))


@live_source("get", "dibi/records/filters", alias=False)
def ra_live_dibi_record_filters():
    """What the table's filters offer: the stored values, as they are."""
    return jsonify(dibi_records.options())


@live_source("get", "dibi/records/export", alias=False)
def ra_live_export_dibi_records():
    """Every area the search and filters match, and its records, as Excel."""
    file = dibi_records.export(dibi_records.parse(request.args))
    return send_file(
        file,
        mimetype=dibi_records.XLSX_MIMETYPE,
        as_attachment=True,
        download_name=f"dibi-records-{dibi.now() + LOCAL_OFFSET:%Y-%m-%d}.xlsx",
    )


@live_source("get", "outbreaks")
def ra_live_outbreaks():
    """WHO's outbreak news: on or off, the hazard it counts for, the last read and the items."""
    return jsonify(outbreaks.status_view())


@live_source("put", "outbreaks", manage=True)
def ra_live_set_outbreaks():
    known = set(crisis.hazards())
    return jsonify(outbreaks.set_settings(body(OutbreakSettingsIn), current_user(), known))


@live_source("post", "outbreaks/read", manage=True)
def ra_live_read_outbreaks():
    """Read WHO's outbreak news now (a few seconds). A failure shows in the answer's error."""
    try:
        outbreaks.sync()
    except Exception:  # noqa: BLE001, S110 (kept in who_error, shown by the status)
        pass
    return jsonify(outbreaks.status_view())


@live_source("get", "air-quality")
def ra_live_air_quality():
    """OpenAQ: on or off, whether a key is set, the hazard, the threshold, the buildings read."""
    return jsonify(air_quality.status_view())


@live_source("put", "air-quality", manage=True)
def ra_live_set_air_quality():
    known = set(crisis.hazards())
    return jsonify(air_quality.set_settings(body(AirQualitySettingsIn), current_user(), known))


@live_source("post", "air-quality/read", manage=True)
def ra_live_read_air_quality():
    """Read every building again over the scheduler's next runs (PER_RUN buildings a run)."""
    return jsonify(air_quality.read_again())


@live_source("get", "weather")
def ra_live_weather():
    """BMKG's weather early warnings: on or off, the hazard their history counts for, the last
    poll and the warnings kept."""
    return jsonify(weather.status_view())


@live_source("put", "weather", manage=True)
def ra_live_set_weather():
    known = set(crisis.hazards())
    return jsonify(weather.set_settings(body(WeatherSettingsIn), current_user(), known))


@live_source("post", "weather/read", manage=True)
def ra_live_read_weather():
    """Read BMKG's weather warnings at the next earthquake poll (within 2 minutes)."""
    return jsonify(weather.read_now())


@live_source("get", "waqi")
def ra_live_waqi():
    """WAQI's air quality stations: the area around a station and the AQI from which a building
    inside it is affected, and whether the server has a token."""
    return jsonify(waqi.settings_view())


@live_source("put", "waqi", manage=True)
def ra_live_set_waqi():
    return jsonify(waqi.set_settings(body(WaqiSettingsIn), current_user()))


@live_source("get", "gdelt")
def ra_live_gdelt():
    """GDELT's disaster news: on or off, the radius, how often a city is read, the themes (map)
    and keywords (history) per hazard, the last reads and what is kept."""
    return jsonify(gdelt.status_view())


@live_source("put", "gdelt", manage=True)
def ra_live_set_gdelt():
    known = set(crisis.hazards())
    return jsonify(gdelt.set_settings(body(GdeltSettingsIn), current_user(), known))


@live_source("post", "gdelt/read", manage=True)
def ra_live_read_gdelt():
    """Read the map at the next earthquake poll (within 2 minutes) and every city's history
    again over the scheduler's next runs."""
    return jsonify(gdelt.read_now())


@live_source("get", "mediacloud")
def ra_live_mediacloud():
    """Media Cloud's news archive: on or off (and whether the server has a key), the interval,
    the collections, the incident hazards searched, the strict query and the history's
    progress."""
    return jsonify(mediacloud.status_view())


@live_source("put", "mediacloud", manage=True)
def ra_live_set_mediacloud():
    return jsonify(mediacloud.set_settings(body(MediacloudSettingsIn), current_user()))


@live_source("get", "mediacloud/collections")
def ra_live_mediacloud_collections():
    """Media Cloud's online news collections whose name has `?q=` (2 letters at least), read
    from its directory with the server's key: id, name, number of sources."""
    if not mediacloud.has_key():
        raise ValidationFailed({"q": "The server has no Media Cloud key."})
    try:
        items = mediacloud.search_collections(request.args.get("q") or "")
    except RuntimeError:
        return jsonify(error="bad_gateway", message="Failed to fetch Media Cloud collections."), 502
    return jsonify({"items": items})


@live_source("post", "mediacloud/read", manage=True)
def ra_live_read_mediacloud():
    """Read every city and incident hazard again over the next runs."""
    return jsonify(mediacloud.read_now())


@live_source("get", "firms")
def ra_live_firms():
    """NASA FIRMS's fire hotspots: on or off (and whether the server has a MAP_KEY), the radius,
    the hazard, the map's sources, the confidence, how often a building is read, the last reads
    and what is kept."""
    return jsonify(firms.status_view())


@live_source("put", "firms", manage=True)
def ra_live_set_firms():
    known = set(crisis.hazards())
    return jsonify(firms.set_settings(body(FirmsSettingsIn), current_user(), known))


@live_source("post", "firms/read", manage=True)
def ra_live_read_firms():
    """Read the map at the next earthquake poll (within 2 minutes); buildings that failed are
    tried again at the next history run."""
    return jsonify(firms.read_now())


@live_source("get", "gdacs")
def ra_live_gdacs():
    """GDACS's disaster alerts: on or off, the radius, the hazard per event type, the last
    reads and how far back the alerts are kept."""
    return jsonify(gdacs.status_view())


@live_source("put", "gdacs", manage=True)
def ra_live_set_gdacs():
    known = set(crisis.hazards())
    return jsonify(gdacs.set_settings(body(GdacsSettingsIn), current_user(), known))


@live_source("post", "gdacs/read", manage=True)
def ra_live_read_gdacs():
    """Read the map at the next earthquake poll (within 2 minutes)."""
    return jsonify(gdacs.read_now())


# --- disasters and incidents from the Sites app -------------------------------------------------


@live_source("get", "sites-events", alias=False)
def ra_live_sites_events():
    """The disasters and incidents read from the Sites app: on or off, every how many minutes,
    the last read and error, and how many are stored."""
    return jsonify(sites_events.status_view())


@live_source("put", "sites-events", manage=True, alias=False)
def ra_live_set_sites_events():
    return jsonify(sites_events.set_settings(body(SitesEventsSettingsIn), current_user()))


@live_source("post", "sites-events/read", manage=True, alias=False)
def ra_live_read_sites_events():
    """Read everything at the next reminders run (within 30 minutes)."""
    return jsonify(sites_events.read_next_run())


# --- nearby emergency places (Geoapify, or OpenStreetMap) --------------------------------------


@live_source("get", "nearby-emergency")
def ra_live_nearby_emergency():
    """The nearby hospitals, police and fire stations from OpenStreetMap: on or off, the radius,
    the places per kind and today's calls against the daily limit."""
    return jsonify(nearby.settings_view())


@live_source("put", "nearby-emergency", manage=True)
def ra_live_set_nearby_emergency():
    return jsonify(nearby.set_settings(body(NearbyEmergencySettingsIn), current_user()))


@live_source("post", "nearby-emergency/read-now", manage=True, alias=False)
def ra_live_read_emergency_places():
    """Mark every city due: the night read (or an urgent run) reads them in order."""
    return jsonify(emergency_places.read_now(current_user()))
