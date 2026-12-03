"""A head office building's place in the organisation, from Master data > Organization
structure (the same paths as GET /api/masterdata/organization and the BIA's options).

Its Region is a Sub Directorate and its Group one of that Sub Directorate's Groups; the
Directorate follows the Sub Directorate. A branch gets all three from the region directory
instead (regions.py).
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation
from ..bianca.lookups import organization_paths


def _values(column, *conditions) -> list[str]:
    query = db.select(column).distinct().where(column.is_not(None), column != "", *conditions)
    return sorted(db.session.scalars(query), key=str.casefold)


def options(sub_directorate: str | None = None) -> dict:
    """The Sub Directorates, and for one of them the Directorates it belongs to and its
    Groups."""
    paths = organization_paths().c
    out: dict = {
        "sub_directorates": _values(paths.sub_directorate),
        "directorates": [],
        "groups": [],
    }
    if sub_directorate:
        under = paths.sub_directorate == sub_directorate
        out["directorates"] = _values(paths.directorate, under)
        out["groups"] = _values(paths.org_group, under)
    return out


def require(location: RaLocation) -> None:
    """A head office building says its Sub Directorate (its Region) and its Group. Only a Sub
    Directorate that the organization structure gives no Group needs none. A branch's come from
    the region directory (regions.py)."""
    if location.kind != "head_office":
        return
    errors = {}
    sub_directorate = (location.sub_directorate or "").strip()
    if not sub_directorate:
        errors["sub_directorate"] = "Choose the Sub Directorate."
    if not (location.org_group or "").strip():
        has_structure = bool(options()["sub_directorates"])
        if not (has_structure and sub_directorate and not options(sub_directorate)["groups"]):
            errors["org_group"] = "Choose the group."
    if errors:
        raise ValidationFailed(errors)


def apply(
    location: RaLocation, fields: set[str], before: tuple[str | None, str | None] | None = None
) -> None:
    """Fill a head office building's Directorate from its Sub Directorate when the request
    gives the Sub Directorate without one and only one Directorate has it. `before`: the Sub
    Directorate and Directorate of a saved building, so an unchanged one keeps what it has."""
    if location.kind != "head_office" or "sub_directorate" not in fields:
        return
    if not location.sub_directorate:
        return
    if "directorate" in fields and location.directorate:
        return
    if before and before[0] == location.sub_directorate and before[1]:
        return
    found = options(location.sub_directorate)["directorates"]
    if len(found) == 1:
        location.directorate = found[0]
