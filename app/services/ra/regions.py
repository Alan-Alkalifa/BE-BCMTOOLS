"""The region directory: the Network organisation that branches belong to.

The DataRegion sheet (and, in production, LDAP) lists the organisation one person per row:
Directorate › Sub Directorate › Group, with the organisation level (D-1 heads a Sub
Directorate, D-2 a Group), the person (Emp Name), the office they work from (Location, e.g.
"KC - Bandung - Asia Afrika - BAA") and its Town or City. RA calls a Sub Directorate the
**region** and a Group the **area** of a branch.

Until the LDAP API integration is connected, the directory is the `ra_network_units` table,
filled with `flask ra import-regions <DataRegion.xlsx>` (or `--sample` for the structure without
names). The integration replaces `units()`; everything else reads the directory through it.
"""

from __future__ import annotations

import re
from pathlib import Path

from openpyxl import load_workbook

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaLocation, RaNetworkUnit

DIRECTORATE = "Network & Digital Banking"
# The DataRegion headers, normalised (lowercase, single spaces), and the field each fills.
HEADERS = {
    "directorate": "directorate",
    "sub directorate": "sub_directorate",
    "group": "group_name",
    "organization level": "org_level",
    "organisation level": "org_level",
    "emp name": "head_name",
    "location": "office",
    "town or city": "city",
}

# The structure of the DataRegion sheet, without people, for development and the demo:
# (sub directorate, group or None for the region's own row, level, office, city).
SAMPLE = [
    ("Advisor - Network Region", None, "D-1", "KC - Medan - Icon - CNM", "MEDAN"),
    ("Network - Indonesia Timur & Kalimantan Region", None, "D-1",
     "KC - Makassar - Ahmad Yani - AYI", "MAKASSAR"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Network - Indonesia Timur & Kalimantan Region Area I", "D-2",
     "KC - Makassar - Ahmad Yani - AYI", "MAKASSAR"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Network - Indonesia Timur & Kalimantan Region Area II", "D-2",
     "KCP - Manado - Mega Mas - MND", "MANADO"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Network - Indonesia Timur & Kalimantan Region Area III", "D-2",
     "KC - Balikpapan - Ahmad Yani - BPN", "BALIKPAPAN"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Network - Indonesia Timur & Kalimantan Region Area IV", "D-2",
     "KC - Pontianak - Tanjungpura - PON", "PONTIANAK"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Network Region Service & Operations - Indonesia Timur & Kalimantan Region", "D-2",
     "KC - Makassar - Ahmad Yani - AYI", "MAKASSAR"),
    ("Network - Indonesia Timur & Kalimantan Region",
     "Region Sales Support - Indonesia Timur & Kalimantan Region", "D-2",
     "KC - Makassar - Ahmad Yani - AYI", "MAKASSAR"),
    ("Network - Jabar & Jateng Region", None, "D-1",
     "KC - Bandung - Asia Afrika - BAA", "BANDUNG"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jabar Area I", "D-2",
     "KC - Bandung - Asia Afrika - BAA", "BANDUNG"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jabar Area II", "D-2",
     "KC - Bandung - Dago - DGO", "BANDUNG"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jabar Area III",
     "D-2", "KC - Bandung - Lembong - LMO", "BANDUNG"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jateng Area IV",
     "D-2", "KC - Semarang - Pemuda 102 - SMG", "SEMARANG"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jateng Area V", "D-2",
     "KC - Solo - Slamet Riyadi 136 - SLR", "SURAKARTA"),
    ("Network - Jabar & Jateng Region", "Network - Jabar & Jateng Region - Jateng Area VI",
     "D-2", "KC - Yogyakarta - Sudirman 50 - YOG", "YOGYAKARTA"),
    ("Network - Jakarta Region", None, "D-1",
     "KC - Tangerang - Alam Sutera Icon - CAS", "TANGERANG SELATAN"),
    ("Network - Jakarta Region", "Jakarta Region Area I", "D-2",
     "KC - Jakarta - Graha CIMB Niaga - NAA", "JAKARTA SELATAN"),
    ("Network - Jakarta Region", "Jakarta Region Area II", "D-2",
     "KC - Jakarta - Plaza Sinar Mas Land - THR", "JAKARTA PUSAT"),
    ("Network - Jakarta Region", "Jakarta Region Area III", "D-2",
     "KC - Jakarta - Gajah Mada - GMA", "JAKARTA PUSAT"),
    ("Network - Jakarta Region", "Jakarta Region Area IV", "D-2",
     "KC - Jakarta - Tomang Tol - TMT", "JAKARTA BARAT"),
]  # fmt: skip


def units() -> list[RaNetworkUnit]:
    """Every unit of the directory, in sheet order. The LDAP API integration plugs in here."""
    return list(db.session.scalars(db.select(RaNetworkUnit).order_by(RaNetworkUnit.seq)))


def _person(unit: RaNetworkUnit) -> dict:
    return {
        "level": unit.org_level,
        "head": unit.head_name,
        "office": unit.office,
        "city": unit.city,
    }


def tree() -> list[dict]:
    """Regions (Sub Directorates) in sheet order, each with its head and its areas (Groups)."""
    regions: dict[str, dict] = {}
    for unit in units():
        region = regions.setdefault(
            unit.sub_directorate,
            {
                "region": unit.sub_directorate,
                "directorate": unit.directorate,
                "level": None,
                "head": None,
                "office": None,
                "city": None,
                "areas": [],
            },
        )
        if unit.group_name:
            region["areas"].append({"area": unit.group_name, **_person(unit)})
        else:
            region.update(_person(unit))
            if not any(area["area"] == GROUP_HEAD for area in region["areas"]):
                region["areas"].append({"area": GROUP_HEAD, **_person(unit)})
    return list(regions.values())


def _clean(value) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return None if text in ("", "-", "—", "–") else text


def rows_from_workbook(path: str | Path) -> list[dict]:
    """The units of a DataRegion workbook: the first sheet whose header row has Sub
    Directorate. Directorate and Sub Directorate carry down (merged cells); a row without a
    Group is the region's own row when it has a level, otherwise another person of the unit
    above and skipped. The first row of each unit (its head) wins."""
    book = load_workbook(path, read_only=True, data_only=True)
    for sheet in book.worksheets:
        rows = sheet.iter_rows(values_only=True)
        columns: dict[str, int] | None = None
        for row in rows:
            names = [(_clean(cell) or "").lower() for cell in row]
            if "sub directorate" in names:
                columns = {
                    HEADERS[name]: index for index, name in enumerate(names) if name in HEADERS
                }
                break
        if columns is None:
            continue
        found: dict[tuple[str, str | None], dict] = {}
        directorate = sub_directorate = None
        for row in rows:

            def cell(field: str, row=row, columns=columns) -> str | None:
                index = columns.get(field)
                return _clean(row[index]) if index is not None and index < len(row) else None

            directorate = cell("directorate") or directorate
            new_sub = cell("sub_directorate")
            group = cell("group_name")
            level = cell("org_level")
            if new_sub and new_sub != sub_directorate:
                sub_directorate = new_sub
            if not sub_directorate or (not group and not level):
                continue
            key = (sub_directorate, group)
            if key in found:
                continue
            found[key] = {
                "directorate": directorate or DIRECTORATE,
                "sub_directorate": sub_directorate,
                "group_name": group,
                "org_level": level,
                "head_name": cell("head_name"),
                "office": cell("office"),
                "city": cell("city"),
            }
        return list(found.values())
    raise ValidationFailed(
        {"file": "No sheet has a Sub Directorate column (the DataRegion sheet)."}
    )


def sample_rows() -> list[dict]:
    return [
        {
            "directorate": DIRECTORATE,
            "sub_directorate": region,
            "group_name": group,
            "org_level": level,
            "head_name": None,
            "office": office,
            "city": city,
        }
        for region, group, level, office, city in SAMPLE
    ]


def replace(rows: list[dict]) -> int:
    """Replace the directory with these units (the sheet is the whole organisation)."""
    db.session.execute(db.delete(RaNetworkUnit))
    for seq, row in enumerate(rows, start=1):
        db.session.add(RaNetworkUnit(seq=seq, **row))
    db.session.commit()
    return len(rows)


PLACE_FIELDS = {"region", "area", "sub_directorate", "org_group"}
GROUP_HEAD = "Group Head"


def apply(location: RaLocation, fields: set[str], required: bool) -> None:
    """Check a branch's region and area against the directory and set its directorate.
    `required`: a new branch must have a region, and an area when its region has any.

    A branch's Sub Directorate is its region and its Group its area. With an empty directory
    (nothing imported, no LDAP yet) the form picks the Sub Directorate and Group, and the
    region and area follow them; an API client that sends a region and area still works."""
    if location.kind != "branch" or not (fields & PLACE_FIELDS or required):
        return
    regions = {item["region"]: item for item in tree()}
    if not regions:
        if fields & {"region", "area"}:
            location.sub_directorate = location.region
            location.org_group = location.area
        else:
            location.region = location.sub_directorate
            location.area = location.org_group
        return
    if not (fields & {"region", "area"} or required):
        return
    location.sub_directorate = location.region
    location.org_group = location.area
    region = regions.get(location.region or "")
    if region is None:
        if location.region or required:
            raise ValidationFailed({"region": "Choose a region from the list."})
        location.area = location.directorate = None
        return
    areas = {item["area"] for item in region["areas"]}
    if location.area and location.area not in areas:
        raise ValidationFailed({"area": "Choose an area of this region."})
    if not location.area and areas and (required or "area" in fields or "region" in fields):
        raise ValidationFailed({"area": "Choose the area."})
    location.directorate = region["directorate"]
