"""Lookups for a building's data: the organisation options of a head office building, the
region list behind its address (province to postal code, and boundaries) and the nearest
emergency places in OpenStreetMap. All read with the location read permissions; the server asks
the outside services, never the browser."""

from flask import abort, jsonify, request

from ...auth import require_permission
from ...errors import ValidationFailed
from ...services.ra import address_search, nearby, organization, wilayah
from ...services.ra.access import LOCATION_READ
from .. import api_bp
from .common import get_location


@api_bp.get("/ra/org-options")
@require_permission(*LOCATION_READ)
def ra_org_options():
    """A head office building's Directorate, Sub Directorate (its Region) and Group from the
    organization structure, each narrowed by the one before (`directorate`, `sub_directorate`)."""
    picked = request.args.get("sub_directorate", "").strip() or None
    directorate = request.args.get("directorate", "").strip() or None
    return jsonify(organization.options(picked, directorate))


# --- the region list (emsifa) ------------------------------------------------------------------


def _region(lookup, *args):
    """A region lookup's answer as JSON: 404 for a region that doesn't exist, 503 with a
    message while the source is down and nothing is cached."""
    try:
        found = lookup(*args)
    except wilayah.Unavailable:
        return jsonify(
            error="service_unavailable",
            message=wilayah.UNAVAILABLE,
        ), 503
    if found is None:
        abort(404)
    return jsonify(found if isinstance(found, dict) else {"items": found})


@api_bp.get("/wilayah/provinces")
@require_permission(*LOCATION_READ)
def wilayah_provinces():
    return _region(wilayah.provinces)


@api_bp.get("/wilayah/regencies/<province_id>")
@require_permission(*LOCATION_READ)
def wilayah_regencies(province_id: str):
    return _region(wilayah.regencies, province_id)


@api_bp.get("/wilayah/districts/<regency_id>")
@require_permission(*LOCATION_READ)
def wilayah_districts(regency_id: str):
    return _region(wilayah.districts, regency_id)


@api_bp.get("/wilayah/villages/<district_id>")
@require_permission(*LOCATION_READ)
def wilayah_villages(district_id: str):
    return _region(wilayah.villages, district_id)


@api_bp.get("/wilayah/postal-codes/<code>")
@require_permission(*LOCATION_READ)
def wilayah_postal_code(code: str):
    return _region(wilayah.postal_code, code)


@api_bp.get("/wilayah/paths/<region_id>")
@require_permission(*LOCATION_READ)
def wilayah_boundary(region_id: str):
    return _region(wilayah.boundary, region_id)


# --- nearby emergency places (OpenStreetMap) ---------------------------------------------------


def _nearby(
    latitude: float | None,
    longitude: float | None,
    province: str | None = None,
    city: str | None = None,
    regency_code: str | None = None,
):
    try:
        return jsonify(nearby.nearby(latitude, longitude, province, city, regency_code))
    except nearby.LimitReached:
        return jsonify(
            error="too_many_requests",
            message=nearby.LIMIT_REACHED,
        ), 429
    except nearby.Unavailable:
        return jsonify(
            error="service_unavailable",
            message=nearby.UNREACHABLE,
        ), 503


def _coordinate(name: str, limit: float) -> float:
    value = request.args.get(name, type=float)
    # The comparison is also false for "nan".
    if value is None or not -limit <= value <= limit:
        raise ValidationFailed({name: f"Give a number from -{limit:g} to {limit:g}."})
    return value


@api_bp.get("/ra/address-search")
@require_permission(*LOCATION_READ)
def ra_address_search():
    """Where an address is (`q`), for a new building's map pin: up to five places, best first.
    503 with a message when the search is off, used up for today or not answering."""
    try:
        return jsonify(items=address_search.search(request.args.get("q", "")))
    except address_search.Off:
        message = address_search.OFF
    except address_search.UsedUp:
        message = address_search.USED_UP
    except address_search.Unreachable:
        message = address_search.UNREACHABLE
    return jsonify(error="service_unavailable", message=message), 503


@api_bp.get("/ra/nearby-emergency")
@require_permission(*LOCATION_READ)
def ra_nearby_emergency_at():
    """The hospitals, police and fire stations for a building not saved yet: around `lat` and
    `lng` (nearest first) or, without a pin, those of its `province` and `city` (by name).
    `regency_code` (e.g. 31.74) names the city exactly when it was picked from the region list."""
    province = request.args.get("province", "").strip() or None
    city = request.args.get("city", "").strip() or None
    code = request.args.get("regency_code", "").strip() or None
    if "lat" not in request.args and "lng" not in request.args:
        if not city:
            raise ValidationFailed({"city": "Give the city, or the pin's lat and lng."})
        return _nearby(None, None, province, city, code)
    return _nearby(_coordinate("lat", 90), _coordinate("lng", 180), province, city, code)


@api_bp.get("/ra/locations/<int:location_id>/nearby-emergency")
@require_permission(*LOCATION_READ)
def ra_location_nearby_emergency(location_id: int):
    """The nearest hospitals, police and fire stations around the building's pin."""
    location = get_location(location_id, "location")
    if location.latitude is None or location.longitude is None:
        raise ValidationFailed({"latitude": "Pin the building on the Map tab first."})
    return _nearby(
        float(location.latitude),
        float(location.longitude),
        location.province,
        location.city,
        location.regency_code,
    )
