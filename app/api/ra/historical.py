"""RA HO and RA Branch > Historical data: every disaster record BCM Tools keeps, one source per
tab (services/ra/historical.py), for reading, filtering and downloading. Open to everyone with RA
or RA Branch access. `?kind=ho|branch` says which module asks: its buildings, those the user may
see, are the ones shown as filters and nearby; the records are the same for everyone."""

from __future__ import annotations

from flask import abort, jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...services.ra import access, historical, scope
from ...services.scca.workdays import LOCAL_OFFSET
from .. import api_bp

BASE = "/ra/historical-data"
KINDS = {"ho": "head_office", "branch": "branch"}


def _side() -> historical.Side:
    """The module that asks (the first the user has, without `?kind=`) and which of its
    buildings the user may see."""
    permissions = current_permissions()
    name = request.args.get("kind")
    if name and name not in KINDS:
        raise ValidationFailed({"kind": f"Use one of: {', '.join(KINDS)}."})
    kind = KINDS[name] if name else access.kinds(permissions)[0]
    if not access.can(permissions, kind):
        abort(403, access.NO_ACCESS[kind])
    ids = scope.visible_location_ids(current_user(), permissions, kind)
    return historical.Side(kind, None if ids is None else frozenset(ids))


@api_bp.get(f"{BASE}/filters")
@require_permission(*access.ANY_ACCESS)
def ra_historical_filters():
    """What the filters offer: the tabs, provinces, regencies or cities, buildings, years, the
    hazards of each tab (only those whose type of event is Disaster) and BNPB's hazard types."""
    return jsonify(historical.options(_side()))


@api_bp.get(f"{BASE}/<tab>")
@require_permission(*access.ANY_ACCESS)
def ra_historical_page(tab: str):
    """One page of a tab's records (`?page=&page_size=`), filtered (`?q=&hazard=&province=&city=
    &building=&year_from=&year_to=`, BNPB also `&event_type=&hazard_type=&nearby=with|without`)
    and sorted (`?sort=&order=`, newest first by default), with the tab's columns."""
    tab = historical.tab_arg(tab)
    filters = historical.parse(tab, request.args)
    number, size = historical.page_args(request.args)
    return jsonify(historical.page(tab, filters, _side(), number, size))


@api_bp.get(f"{BASE}/<tab>/export")
@require_permission(*access.ANY_ACCESS)
def ra_historical_export(tab: str):
    """Every row the filters match, every column, as Excel: "<Tab name> - <date>.xlsx"."""
    tab = historical.tab_arg(tab)
    file = historical.export(tab, historical.parse(tab, request.args), _side())
    today = (historical.crisis.now() + LOCAL_OFFSET).date()
    return send_file(
        file,
        mimetype=historical.XLSX_MIMETYPE,
        as_attachment=True,
        download_name=historical.export_name(tab, today),
    )


@api_bp.get(f"{BASE}/<tab>/<record_id>/buildings")
@require_permission(*access.ANY_ACCESS)
def ra_historical_buildings(tab: str, record_id: str):
    """The buildings near one record, nearest first (Building, City, Distance)."""
    return jsonify(historical.buildings(historical.tab_arg(tab), record_id[:64], _side()))
