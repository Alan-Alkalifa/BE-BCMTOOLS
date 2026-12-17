"""A head office building's place in the organisation, from Master data > Organization
structure (the same paths as GET /api/masterdata/organization and the BIA's options).

It is picked in that order, each narrowing the next: its Directorate, then a Sub Directorate
(its Region) under it, then one of that Sub Directorate's Groups. A caller that sends only the
Sub Directorate (the workbook import, an older screen) still gets the Directorate filled from it
when only one fits (`apply`). A branch gets all three from the region directory instead
(regions.py).
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation
from ..bianca.lookups import organization_paths


def _values(column, *conditions) -> list[str]:
    query = db.select(column).distinct().where(column.is_not(None), column != "", *conditions)
    return sorted(db.session.scalars(query), key=str.casefold)


def options(sub_directorate: str | None = None, directorate: str | None = None) -> dict:
    """What a head office building picks from, each list narrowed by the one before:
    - every Directorate (with only `sub_directorate`: the Directorates that Sub Directorate is
      in, as before);
    - the Sub Directorates, only those under `directorate` when it is given;
    - with `sub_directorate`, its Groups (under `directorate` too when it is given)."""
    paths = organization_paths().c
    in_directorate = (paths.directorate == directorate,) if directorate else ()
    out: dict = {
        "directorates": _values(paths.directorate),
        "sub_directorates": _values(paths.sub_directorate, *in_directorate),
        "groups": [],
    }
    if sub_directorate:
        under = paths.sub_directorate == sub_directorate
        if not directorate:
            out["directorates"] = _values(paths.directorate, under)
        out["groups"] = _values(paths.org_group, under, *in_directorate)
    return out


def require(location: RaLocation) -> None:
    """A head office building says its Directorate, its Sub Directorate (its Region) and its
    Group. Only a Sub Directorate that the organization structure gives no Group needs none, and
    the Directorate is asked when the structure has one for the Sub Directorate (a value kept
    from before, no longer in the structure, is saved as it is). A branch's come from the region
    directory (regions.py)."""
    if location.kind != "head_office":
        return
    errors = {}
    sub_directorate = (location.sub_directorate or "").strip()
    if (
        sub_directorate
        and not (location.directorate or "").strip()
        and options(sub_directorate)["directorates"]
    ):
        errors["directorate"] = "Choose the directorate."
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
