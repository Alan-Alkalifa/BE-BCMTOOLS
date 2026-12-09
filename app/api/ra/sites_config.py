"""Administration > Sites configuration: the live settings of the Sites menu, not versioned.
Whether each hazard is a disaster or an incident, and BMKG's earthquakes.
Read with sites.config.view, changed with sites.config.manage.

Sites configuration is closed: it keeps only these two. Don't add routes or settings to it. New
live settings go to RA configuration as a live tab (api/ra/live_sources.py is an example), or to
the page they belong to. The past disasters and the emergency places moved there; their old
/api/admin/sites-config/* paths are deprecated aliases kept in api/ra/live_sources.py."""

from __future__ import annotations

from flask import jsonify

from ...auth import current_user, require_permission
from ...schemas.ra import BmkgSettingsIn, HazardTypesIn
from ...services.ra import admin_config, bmkg, crisis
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


# --- disaster or incident per hazard -----------------------------------------------------------


@api_bp.put(f"{BASE}/hazard-types")
@require_permission(MANAGE)
def sites_config_set_hazard_types():
    """Whether each hazard sent is a disaster or an incident: its events then show in that menu.
    Read with GET /api/ra/hazard-types."""
    return jsonify(types=crisis.set_hazard_types(body(HazardTypesIn), current_user()))
