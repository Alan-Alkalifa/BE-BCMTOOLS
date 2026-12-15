"""Master data > Historical data: every disaster record BCM Tools keeps, one source per tab
(services/ra/historical.py), for reading, filtering and downloading. Read with ra.config.view."""

from __future__ import annotations

from flask import jsonify, request, send_file

from ...auth import require_permission
from ...services.ra import historical
from ...services.scca.workdays import LOCAL_OFFSET
from .. import api_bp

BASE = "/ra/historical-data"
VIEW = "ra.config.view"


@api_bp.get(f"{BASE}/filters")
@require_permission(VIEW)
def ra_historical_filters():
    """What the filters offer: the tabs, provinces, regencies or cities, buildings, years, the
    hazards of each tab (only those whose type of event is Disaster) and BNPB's hazard types."""
    return jsonify(historical.options())


@api_bp.get(f"{BASE}/<tab>")
@require_permission(VIEW)
def ra_historical_page(tab: str):
    """One page of a tab's records (`?page=&page_size=`), filtered (`?q=&hazard=&province=&city=
    &building=&year_from=&year_to=`, BNPB also `&event_type=&hazard_type=&nearby=with|without`)
    and sorted (`?sort=&order=`, newest first by default), with the tab's columns."""
    tab = historical.tab_arg(tab)
    filters = historical.parse(tab, request.args)
    number, size = historical.page_args(request.args)
    return jsonify(historical.page(tab, filters, number, size))


@api_bp.get(f"{BASE}/<tab>/export")
@require_permission(VIEW)
def ra_historical_export(tab: str):
    """Every row the filters match, every column, as Excel: "<Tab name> - <date>.xlsx"."""
    tab = historical.tab_arg(tab)
    file = historical.export(tab, historical.parse(tab, request.args))
    today = (historical.crisis.now() + LOCAL_OFFSET).date()
    return send_file(
        file,
        mimetype=historical.XLSX_MIMETYPE,
        as_attachment=True,
        download_name=historical.export_name(tab, today),
    )


@api_bp.get(f"{BASE}/<tab>/<record_id>/buildings")
@require_permission(VIEW)
def ra_historical_buildings(tab: str, record_id: str):
    """The buildings near one record, nearest first (Building, City, Distance)."""
    return jsonify(historical.buildings(historical.tab_arg(tab), record_id[:64]))
