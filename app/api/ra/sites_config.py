"""Administration > Sites configuration: the live settings of the Sites menu, not versioned.
Whether each hazard is a disaster or an incident, BMKG's earthquakes, the past disasters
(BNPB's DIBI, WHO's outbreak news, OpenAQ's air quality, BMKG's weather early warnings, GDELT's
disaster news) and the nearby emergency places from OpenStreetMap.
Read with sites.config.view, changed with sites.config.manage."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...schemas.ra import (
    AirQualitySettingsIn,
    BmkgSettingsIn,
    DibiSettingsIn,
    FirmsSettingsIn,
    GdacsSettingsIn,
    GdeltSettingsIn,
    HazardTypesIn,
    MediacloudSettingsIn,
    NearbyEmergencySettingsIn,
    OutbreakSettingsIn,
    WaqiSettingsIn,
    WeatherSettingsIn,
)
from ...services.ra import (
    admin_config,
    air_quality,
    bmkg,
    crisis,
    dibi,
    firms,
    gdacs,
    gdelt,
    mediacloud,
    nearby,
    outbreaks,
    waqi,
    weather,
)
from .. import api_bp
from .common import body

BASE = "/admin/sites-config"
VIEW, MANAGE = "sites.config.view", "sites.config.manage"


# --- BMKG earthquakes -------------------------------------------------------------------------


@api_bp.get(f"{BASE}/bmkg")
@require_permission(VIEW)
def sites_config_bmkg():
    """Earthquakes from BMKG: on or off, the minimum magnitude, the alert radius, the last poll."""
    return jsonify(bmkg.status_view(admin_config.settings()))


@api_bp.put(f"{BASE}/bmkg")
@require_permission(MANAGE)
def sites_config_set_bmkg():
    row = bmkg.set_settings(body(BmkgSettingsIn), current_user())
    return jsonify(bmkg.status_view(row))


# --- past disasters (BNPB's DIBI) -------------------------------------------------------------


@api_bp.get(f"{BASE}/dibi")
@require_permission(VIEW)
def sites_config_dibi():
    """Past disasters from DIBI: on or off, how often, the window, the last read, the rows and
    the RA hazard of each DIBI category."""
    return jsonify(dibi.status_view())


@api_bp.put(f"{BASE}/dibi")
@require_permission(MANAGE)
def sites_config_set_dibi():
    known = set(crisis.hazards())
    return jsonify(dibi.set_settings(body(DibiSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/dibi/import")
@require_permission(MANAGE)
def sites_config_import_dibi():
    """Keep the records of a DIBI download (Excel or CSV, as dibi.bnpb.go.id's Tabular tab
    downloads it), for when the server can't read DIBI itself."""
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ValidationFailed({"file": "Choose DIBI's download (Excel or CSV)."})
    records = dibi.read_file(upload.filename, upload.read())
    result = dibi.import_records(records, current_user())
    return jsonify({**result, "status": dibi.status_view()})


@api_bp.post(f"{BASE}/dibi/read")
@require_permission(MANAGE)
def sites_config_read_dibi():
    """Read DIBI at the scheduler's next run (within 30 minutes), whatever the interval."""
    row = admin_config.settings()
    row.dibi_synced_at = row.dibi_tried_at = None
    db.session.commit()
    return jsonify(dibi.status_view(row))


@api_bp.get(f"{BASE}/outbreaks")
@require_permission(VIEW)
def sites_config_outbreaks():
    """WHO's outbreak news: on or off, the hazard it counts for, the last read and the items."""
    return jsonify(outbreaks.status_view())


@api_bp.put(f"{BASE}/outbreaks")
@require_permission(MANAGE)
def sites_config_set_outbreaks():
    known = set(crisis.hazards())
    return jsonify(outbreaks.set_settings(body(OutbreakSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/outbreaks/read")
@require_permission(MANAGE)
def sites_config_read_outbreaks():
    """Read WHO's outbreak news now (a few seconds). A failure shows in the answer's error."""
    try:
        outbreaks.sync()
    except Exception:  # noqa: BLE001, S110 (kept in who_error, shown by the status)
        pass
    return jsonify(outbreaks.status_view())


@api_bp.get(f"{BASE}/air-quality")
@require_permission(VIEW)
def sites_config_air_quality():
    """OpenAQ: on or off, whether a key is set, the hazard, the threshold, the buildings read."""
    return jsonify(air_quality.status_view())


@api_bp.put(f"{BASE}/air-quality")
@require_permission(MANAGE)
def sites_config_set_air_quality():
    known = set(crisis.hazards())
    return jsonify(air_quality.set_settings(body(AirQualitySettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/air-quality/read")
@require_permission(MANAGE)
def sites_config_read_air_quality():
    """Read every building again over the scheduler's next runs (PER_RUN buildings a run)."""
    return jsonify(air_quality.read_again())


@api_bp.get(f"{BASE}/weather")
@require_permission(VIEW)
def sites_config_weather():
    """BMKG's weather early warnings: on or off, the hazard their history counts for, the last
    poll and the warnings kept."""
    return jsonify(weather.status_view())


@api_bp.put(f"{BASE}/weather")
@require_permission(MANAGE)
def sites_config_set_weather():
    known = set(crisis.hazards())
    return jsonify(weather.set_settings(body(WeatherSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/weather/read")
@require_permission(MANAGE)
def sites_config_read_weather():
    """Read BMKG's weather warnings at the next earthquake poll (within 2 minutes)."""
    return jsonify(weather.read_now())


@api_bp.get(f"{BASE}/waqi")
@require_permission(VIEW)
def sites_config_waqi():
    """WAQI's air quality stations: the area around a station and the AQI from which a building
    inside it is affected, and whether the server has a token."""
    return jsonify(waqi.settings_view())


@api_bp.put(f"{BASE}/waqi")
@require_permission(MANAGE)
def sites_config_set_waqi():
    return jsonify(waqi.set_settings(body(WaqiSettingsIn), current_user()))


@api_bp.get(f"{BASE}/gdelt")
@require_permission(VIEW)
def sites_config_gdelt():
    """GDELT's disaster news: on or off, the radius, how often a city is read, the themes (map)
    and keywords (history) per hazard, the last reads and what is kept."""
    return jsonify(gdelt.status_view())


@api_bp.put(f"{BASE}/gdelt")
@require_permission(MANAGE)
def sites_config_set_gdelt():
    known = set(crisis.hazards())
    return jsonify(gdelt.set_settings(body(GdeltSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/gdelt/read")
@require_permission(MANAGE)
def sites_config_read_gdelt():
    """Read the map at the next earthquake poll (within 2 minutes) and every city's history
    again over the scheduler's next runs."""
    return jsonify(gdelt.read_now())


@api_bp.get(f"{BASE}/mediacloud")
@require_permission(VIEW)
def sites_config_mediacloud():
    """Media Cloud's news archive: on or off (and whether the server has a key), the interval,
    the collections, the incident hazards searched, the strict query and the history's
    progress."""
    return jsonify(mediacloud.status_view())


@api_bp.put(f"{BASE}/mediacloud")
@require_permission(MANAGE)
def sites_config_set_mediacloud():
    return jsonify(mediacloud.set_settings(body(MediacloudSettingsIn), current_user()))


@api_bp.get(f"{BASE}/mediacloud/collections")
@require_permission(VIEW)
def sites_config_mediacloud_collections():
    """Media Cloud's online news collections whose name has `?q=` (2 letters at least), read
    from its directory with the server's key: id, name, number of sources."""
    if not mediacloud.configured():
        raise ValidationFailed({"q": "The server has no Media Cloud key."})
    try:
        items = mediacloud.search_collections(request.args.get("q") or "")
    except RuntimeError as error:
        return jsonify(error="bad_gateway", message=str(error)), 502
    return jsonify({"items": items})


@api_bp.post(f"{BASE}/mediacloud/read")
@require_permission(MANAGE)
def sites_config_read_mediacloud():
    """Read every city and incident hazard again over the next runs."""
    return jsonify(mediacloud.read_now())


@api_bp.get(f"{BASE}/firms")
@require_permission(VIEW)
def sites_config_firms():
    """NASA FIRMS's fire hotspots: on or off (and whether the server has a MAP_KEY), the radius,
    the hazard, the map's sources, the confidence, how often a building is read, the last reads
    and what is kept."""
    return jsonify(firms.status_view())


@api_bp.put(f"{BASE}/firms")
@require_permission(MANAGE)
def sites_config_set_firms():
    known = set(crisis.hazards())
    return jsonify(firms.set_settings(body(FirmsSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/firms/read")
@require_permission(MANAGE)
def sites_config_read_firms():
    """Read the map at the next earthquake poll (within 2 minutes); buildings that failed are
    tried again at the next history run."""
    return jsonify(firms.read_now())


@api_bp.get(f"{BASE}/gdacs")
@require_permission(VIEW)
def sites_config_gdacs():
    """GDACS's disaster alerts: on or off, the radius, the hazard per event type, the last
    reads and how far back the alerts are kept."""
    return jsonify(gdacs.status_view())


@api_bp.put(f"{BASE}/gdacs")
@require_permission(MANAGE)
def sites_config_set_gdacs():
    known = set(crisis.hazards())
    return jsonify(gdacs.set_settings(body(GdacsSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/gdacs/read")
@require_permission(MANAGE)
def sites_config_read_gdacs():
    """Read the map at the next earthquake poll (within 2 minutes)."""
    return jsonify(gdacs.read_now())


# --- nearby emergency places (OpenStreetMap) ---------------------------------------------------


@api_bp.get(f"{BASE}/nearby-emergency")
@require_permission(VIEW)
def sites_config_nearby_emergency():
    """The nearby hospitals, police and fire stations from OpenStreetMap: on or off, the radius,
    the places per kind and today's calls against the daily limit."""
    return jsonify(nearby.settings_view())


@api_bp.put(f"{BASE}/nearby-emergency")
@require_permission(MANAGE)
def sites_config_set_nearby_emergency():
    return jsonify(nearby.set_settings(body(NearbyEmergencySettingsIn), current_user()))


# --- disaster or incident per hazard -----------------------------------------------------------


@api_bp.put(f"{BASE}/hazard-types")
@require_permission(MANAGE)
def sites_config_set_hazard_types():
    """Whether each hazard sent is a disaster or an incident: its crises then show in that menu.
    Read with GET /api/ra/hazard-types."""
    return jsonify(types=crisis.set_hazard_types(body(HazardTypesIn), current_user()))
