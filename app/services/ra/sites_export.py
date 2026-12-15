"""What SPAPM's Sites app pulls from BCM Tools (`GET /api/integrations/sites/buildings`).

SPAPM runs the Sites module (building map, disasters, incidents, their data sources) as its own
app with its own database. BCM Tools stays the master of the buildings and the hazard list: the
Sites app reads this snapshot every 30 minutes (`flask sites sync-buildings` there) and keeps it
read-only.

The snapshot has every building, deleted ones flagged (so the Sites app hides them too), with
its contacts, occupants, recovery team and call tree, the latest RA's reference, year, status
and highest residual level (the map's colours), the current RA (the latest approved, else the
latest) with each hazard's mitigation, action plan and levels (what a building does in a
disaster), the divisions, and the hazards of the active RA and RA Branch configurations by
category. Who requested or approved a building is left out:
the Sites app has its own users.

The key (SITES_SYNC_KEY) is sent as `X-Sites-Sync-Key`; without one set the endpoint doesn't
exist. The snapshot holds phone numbers, so it must only travel over HTTPS.
"""

from __future__ import annotations

import hmac
from datetime import UTC, date, datetime
from decimal import Decimal

from flask import current_app

from ...extensions import db
from ...models import RaAssessment, RaLocation
from ...models.ra import KINDS
from . import divisions
from .formula import active_version

FORMAT = 1
BUILDING_FIELDS = (
    "id",
    "kind",
    "code",
    "name",
    "address",
    "province",
    "city",
    "district",
    "zip_code",
    "onsite_capacity",
    "evacuee_allowance",
    "hyspace_available",
    "hyspace_floor",
    "hyspace_capacity",
    "directorate",
    "region",
    "area",
    "region_description",
    "sub_directorate",
    "org_group",
    "org_level",
    "division",
    "department",
    "latitude",
    "longitude",
    "is_active",
    "approval_status",
    "approval_action",
    "requested_at",
    "decided_at",
    "decision_note",
    "created_at",
    "updated_at",
    "deleted_at",
)
CONTACT_FIELDS = ("seq", "kind", "name", "phone", "group_name", "floor", "address")
OCCUPANT_FIELDS = (
    "seq",
    "division_id",
    "floor",
    "directorate",
    "unit_name",
    "company",
    "employee_count",
    "disabled_count",
    "pregnant_count",
    "pregnant_due_dates",
    "shift_work",
    "shift_times",
    "mtd",
    "has_bcp",
    "alternate_site",
    "remarks",
)
TEAM_FIELDS = ("seq", "team", "role", "name", "mobile", "home_phone")
CALL_FIELDS = ("level", "seq", "caller", "contact_name", "division", "mobile", "home_phone")
DIVISION_FIELDS = ("id", "name", "mtd", "critical_rating", "is_active")
RA_FIELDS = ("id", "ref_no", "period_year", "status", "highest_residual_level")
RATING_FIELDS = (
    "mitigation",
    "action_plan",
    "gross_level",
    "residual_probability",
    "residual_impact",
    "residual_level",
)


def _divisions() -> list[dict]:
    """The divisions of the active versions, by number: RA HO's, then those only RA Branch
    has."""
    found: dict[int, dict] = {}
    for kind in KINDS:
        for row in divisions.list_divisions(kind, active=None):
            item = divisions.view(row)
            found.setdefault(row.ref, {field: _value(item.get(field)) for field in DIVISION_FIELDS})
    return [found[ref] for ref in sorted(found)]


def sync_key() -> str:
    return (current_app.config.get("SITES_SYNC_KEY") or "").strip()


def key_matches(given: str | None) -> bool:
    """The caller sent SITES_SYNC_KEY (compared in constant time); never true without a key."""
    key = sync_key()
    return bool(key) and hmac.compare_digest((given or "").strip().encode(), key.encode())


def _value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return f"{value.isoformat()}Z"
    if isinstance(value, date):
        return value.isoformat()
    return value


def _pick(row, fields) -> dict:
    return {field: _value(getattr(row, field)) for field in fields}


def _assessments() -> tuple[dict[int, RaAssessment], dict[int, RaAssessment]]:
    """Per building, the latest RA (the map) and the current one: the latest approved, else
    the latest (a disaster's instructions, as crisis.latest_assessment)."""
    latest: dict[int, RaAssessment] = {}
    approved: dict[int, RaAssessment] = {}
    for row in db.session.scalars(
        db.select(RaAssessment).order_by(RaAssessment.period_year.desc(), RaAssessment.id.desc())
    ):
        latest.setdefault(row.location_id, row)
        if row.status == "approved":
            approved.setdefault(row.location_id, row)
    return latest, {key: approved.get(key, row) for key, row in latest.items()}


def _current(ra: RaAssessment | None) -> dict | None:
    if ra is None:
        return None
    return {
        **_pick(ra, RA_FIELDS),
        "ratings": {row.hazard.code: _pick(row, RATING_FIELDS) for row in ra.ratings},
    }


def _hazards() -> dict[str, dict | None]:
    found: dict[str, dict | None] = {}
    for kind in KINDS:
        version = active_version(kind)
        if version is None:
            found[kind] = None
            continue
        categories = {}
        for hazard in version.hazards:
            category = hazard.category
            entry = categories.setdefault(
                category.code,
                {
                    "code": category.code,
                    "name": category.name,
                    # The group's one name: the former English label is no longer shown.
                    "label": category.name,
                    "sort_order": category.sort_order,
                    "hazards": [],
                },
            )
            entry["hazards"].append(_pick(hazard, ("code", "no", "short_name", "name")))
        found[kind] = {
            "code": version.code,
            "name": version.name,
            "categories": sorted(categories.values(), key=lambda item: item["sort_order"]),
        }
    return found


def snapshot(at: datetime | None = None) -> dict:
    at = at or datetime.now(UTC).replace(tzinfo=None)
    latest, current = _assessments()
    buildings = []
    for row in db.session.scalars(db.select(RaLocation).order_by(RaLocation.id)):
        ra = latest.get(row.id)
        buildings.append(
            {
                **_pick(row, BUILDING_FIELDS),
                # Always a number: 0 receives nobody.
                "evacuee_allowance": row.evacuee_allowance or 0,
                "contacts": [_pick(item, CONTACT_FIELDS) for item in row.contacts],
                "occupants": [_pick(item, OCCUPANT_FIELDS) for item in row.occupants],
                "recovery_team": [_pick(item, TEAM_FIELDS) for item in row.recovery_team],
                "call_tree": [_pick(item, CALL_FIELDS) for item in row.call_tree],
                "latest_ra": _pick(ra, RA_FIELDS) if ra else None,
                "current_ra": _current(current.get(row.id)),
            }
        )
    return {
        "format": FORMAT,
        "generated_at": _value(at),
        "source": current_app.config.get("PUBLIC_BASE_URL"),
        "hazards": _hazards(),
        "divisions": _divisions(),
        "buildings": buildings,
    }
