"""The BIANCA upload template: the BIA workbook BCM hands out (Template BIA Ver 2.4), with its
drop-down lists refreshed from the database on every download.

The workbook is edited at the XML level (reports/xlsx_editor.py), not through openpyxl, so its
notes, pictures, formulas and drop-downs (most of them Excel 2010 data validation extensions,
which openpyxl drops) stay as BCM made them. On download:

- The list sheets the drop-downs read are rewritten from the database: office locations
  (MST_Office Location), application systems (App. Systems), the MTD master (MST_MTD Time and
  BIA Category) and the Groups of the organisation (Master Group, the upstream / downstream
  names). The ranges of the drop-downs and lookups that read them follow their new length.
- The Sign Off Page gets the Group the template is for (Directorate, Sub Directorate, Group),
  a floor box under each building, and Yes / No drop-downs for the risk assessment questions.
- Links to other people's files (a SharePoint workbook, an old local file) are removed, and
  Excel recalculates every formula when the file is opened.
- A hidden `BIANCA` sheet marks the file as BIANCA's template and carries its Group (the upload
  reader recognises the file by it, whatever the file is called).
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime
from functools import cache
from typing import NamedTuple, Protocol

from lxml import etree

from ..reports.xlsx_editor import NS, XlsxPackage
from ..reports.xlsx_template import _add_sheets, _drop_calc_chain, _full_calc_on_load, _serialise
from . import layout as L
from . import lookups
from . import mtd as mtd_master

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
M = f"{{{NS['m']}}}"
X14 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
XM = "http://schemas.microsoft.com/office/excel/2006/main"
# The workbook's own list lengths (the cells cleared before writing the database's lists).
OLD_LAST_ROW = {L.OFFICES: 99, L.APPS: 600, L.MTD_TIME: 20, L.CATEGORY: 30, L.GROUPS: 500}
# Elements a <dataValidations> must come before, in a worksheet.
_AFTER_VALIDATIONS = (
    "hyperlinks", "printOptions", "pageMargins", "pageSetup", "headerFooter", "rowBreaks",
    "colBreaks", "customProperties", "cellWatches", "ignoredErrors", "smartTags", "drawing",
    "legacyDrawing", "legacyDrawingHF", "picture", "oleObjects", "controls", "webPublishItems",
    "tableParts", "extLst",
)  # fmt: skip


class Org(Protocol):
    """Whose template it is: a user (their own Group), a BIA or an OrgUnit."""

    directorate: str | None
    sub_directorate: str | None
    org_group: str | None


class OrgUnit(NamedTuple):
    directorate: str | None
    sub_directorate: str | None
    org_group: str | None


@cache
def _clean_template() -> bytes:
    """The workbook without its links to other people's files."""
    package = XlsxPackage(L.TEMPLATE_PATH.read_bytes())
    package.drop_external_links()
    return package.to_bytes()


def build_template(org: Org) -> bytes:
    package = XlsxPackage(_clean_template())
    ends = _lists(package)
    _resize_lists(package, ends)
    _sign(package, org)
    package.sheet(L.RA).set(L.RA_COMPLETED_CELL, None)  # the sample answered "Yes"
    package.set_properties(title=f"BIA {org.org_group or ''}".strip(), author="BIANCA - BCM Tools")
    return _finish(package.to_bytes(), org)


def template_filename(org: Org) -> str:
    group = re.sub(r"[^A-Za-z0-9]+", "-", org.org_group or "").strip("-")
    return f"BIANCA_BIA-template{'_' + group if group else ''}.xlsx"


# --- the list sheets -----------------------------------------------------------------------


def _write_column(package: XlsxPackage, sheet: str, first: int, columns: dict[str, list]) -> int:
    """Write the lists from row `first` and clear what the workbook had below; returns the
    last row written."""
    editor = package.sheet(sheet)
    length = max((len(values) for values in columns.values()), default=0)
    for column, values in columns.items():
        for offset in range(max(length, OLD_LAST_ROW[sheet] - first + 1)):
            value = values[offset] if offset < len(values) else None
            if value is None and editor.cell(f"{column}{first + offset}") is None:
                continue
            editor.set(f"{column}{first + offset}", value)
    return first + max(length, 1) - 1


def _lists(package: XlsxPackage) -> dict[str, int]:
    places = lookups.locations(limit=5000)
    apps = lookups.applications(limit=5000)
    it = mtd_master.options("it")
    non_it = mtd_master.options("non_it")
    groups = ["NA", *lookups.org_options_groups()]
    ends = {
        L.OFFICES: _write_column(
            package,
            L.OFFICES,
            L.OFFICES_FIRST_ROW,
            {
                "B": list(range(1, len(places) + 1)),
                "C": [lookups.location_dict(row)["label"] for row in places],
                "D": [row.address for row in places],
                "E": [],
                "F": [],
            },
        ),
        L.APPS: _write_column(
            package,
            L.APPS,
            L.APPS_FIRST_ROW,
            {
                "A": list(range(1, len(apps) + 2)),
                "B": [L.SYSTEM_NA, *(lookups.application_dict(row)["label"] for row in apps)],
                "C": [L.SYSTEM_NA, *(row.application_name for row in apps)],
                "D": [None, *(row.category for row in apps)],
                "E": [L.SYSTEM_NA, *(row.rto_hours for row in apps)],
                "F": [L.SYSTEM_NA, *(row.rpo for row in apps)],
                "G": [],
                "H": [],
            },
        ),
        L.CATEGORY: _write_column(
            package,
            L.CATEGORY,
            L.CATEGORY_FIRST_ROW,
            {"B": [row.name for row in it], "C": [row.category for row in it]},
        ),
        L.GROUPS: _write_column(package, L.GROUPS, L.GROUPS_FIRST_ROW, {"A": groups}),
    }
    editor = package.sheet(L.MTD_TIME)
    for column, rows in ((L.MTD_IT_COL, it), (L.MTD_NON_IT_COL, non_it)):
        for offset in range(max(len(rows), OLD_LAST_ROW[L.MTD_TIME] - L.MTD_FIRST_ROW + 1)):
            editor.set(
                f"{column}{L.MTD_FIRST_ROW + offset}",
                rows[offset].name if offset < len(rows) else None,
            )
        ends[f"{L.MTD_TIME}!{column}"] = L.MTD_FIRST_ROW + max(len(rows), 1) - 1
    return ends


def _resize_lists(package: XlsxPackage, ends: dict[str, int]) -> None:
    """Point the drop-downs and lookups that read a list sheet at its new length."""
    rules = [
        # (sheet, first column, first row, last column) -> new last row
        (L.OFFICES, "C", 4, "C", ends[L.OFFICES]),
        (L.OFFICES, "C", 4, "D", ends[L.OFFICES]),
        (L.APPS, "B", 6, "B", ends[L.APPS]),
        (L.APPS, "B", 6, "F", ends[L.APPS]),
        (L.CATEGORY, "B", 3, "C", ends[L.CATEGORY]),
        (L.GROUPS, "A", 2, "A", ends[L.GROUPS]),
        (L.MTD_TIME, "D", 4, "D", ends[f"{L.MTD_TIME}!D"]),
        (L.MTD_TIME, "E", 4, "E", ends[f"{L.MTD_TIME}!E"]),
    ]
    patterns = [
        (
            re.compile(rf"'{re.escape(sheet)}'!\${first}\${row}:\${last}\$\d+"),
            f"'{sheet}'!${first}${row}:${last}${end}",
        )
        for sheet, first, row, last, end in rules
    ]
    frequencies = f"'{L.FREQUENCY}'!$A$2:$A$57"
    for name in package.sheet_parts():
        root = package.sheet(name).root
        for element in root.iter(f"{M}f", f"{{{XM}}}f"):
            text = element.text or ""
            if "sharepoint" in text.lower() or "http" in text.lower():
                element.text = frequencies  # Part 4: the frequency list was another file's
                continue
            for pattern, replacement in patterns:
                text = pattern.sub(replacement, text)
            element.text = text


# --- the Sign Off Page ---------------------------------------------------------------------


def _sign(package: XlsxPackage, org: Org) -> None:
    sheet = package.sheet(L.SIGN)
    for field, ref in L.ORG_CELLS.items():
        sheet.set(ref, getattr(org, field) or None)
    # A floor box under each building, in the building box's style.
    for building, floor in zip(L.BUILDING_CELLS, L.FLOOR_CELLS, strict=True):
        style = sheet.cell(building).get("s")
        target = sheet.cell(floor, create=True)
        if style:
            target.set("s", style)
    for ref in L.FLOOR_LABEL_CELLS:
        sheet.set(ref, L.FLOOR_LABEL)
    _yes_no(sheet.root, " ".join(L.YES_NO_CELLS))


def _yes_no(root, cells: str) -> None:
    container = root.find(f"{M}dataValidations")
    if container is None:
        container = etree.Element(f"{M}dataValidations")
        anchor = next(
            (child for child in root if etree.QName(child).localname in _AFTER_VALIDATIONS),
            None,
        )
        if anchor is not None:
            anchor.addprevious(container)
        else:
            root.append(container)
    rule = etree.SubElement(
        container,
        f"{M}dataValidation",
        {"type": "list", "allowBlank": "1", "showErrorMessage": "1", "sqref": cells},
    )
    etree.SubElement(rule, f"{M}formula1").text = '"Yes,No"'
    container.set("count", str(len(container)))


# --- the hidden BIANCA sheet, and recalculation on open -----------------------------------


def _finish(data: bytes, org: Org) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        members = {info.filename: archive.read(info) for info in infos}
    values = (
        L.TEMPLATE_ID,
        L.TEMPLATE_VERSION,
        org.directorate or "",
        org.sub_directorate or "",
        org.org_group or "",
        datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
    )
    rows = [list(row) for row in zip(L.META_ROWS, values, strict=True)]
    added = _add_sheets(members, {L.META: rows})
    workbook = etree.fromstring(members["xl/workbook.xml"])
    for sheet in workbook.iterfind("m:sheets/m:sheet", NS):
        if sheet.get("name") == L.META:
            sheet.set("state", "hidden")
    members["xl/workbook.xml"] = _full_calc_on_load(_serialise(workbook))
    _drop_calc_chain(members)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for info in infos:
            if info.filename in members:
                archive.writestr(info, members[info.filename], zipfile.ZIP_DEFLATED)
        for name in added:
            archive.writestr(name, members[name], zipfile.ZIP_DEFLATED)
    return out.getvalue()
