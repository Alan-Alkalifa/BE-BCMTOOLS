"""The BIANCA upload template: the BIA workbook BCM hands out (Template BIA Ver 2.4), with its
drop-down lists refreshed from the database on every download.

The workbook is edited at the XML level (reports/xlsx_editor.py), not through openpyxl, so its
notes, pictures, formulas and drop-downs (most of them Excel 2010 data validation extensions,
which openpyxl drops) stay as BCM made them. On download:

- The list sheets the drop-downs read are rewritten from the database: office locations
  (MST_Office Location), application systems (App. Systems), the Groups of the organisation
  (Master Group, the upstream / downstream names) and the lists of the BIA configuration
  (Administration > BIA configuration: the MTDs and their category, percentages and capacities,
  system usage, alternate site strategies, frequencies). The ranges of the drop-downs and
  lookups that read them follow their new length.
- The Sign Off Page gets the Group the template is for (Directorate, Sub Directorate, Group),
  a floor box under each building, and Yes / No drop-downs for the risk assessment questions.
- Links to other people's files (a SharePoint workbook, an old local file) are removed, and
  Excel recalculates every formula when the file is opened.
- A hidden `BIANCA` sheet marks the file as BIANCA's template and carries its Group and the
  BIA configuration version it was made with (the upload reader recognises the file by it,
  whatever the file is called, and checks the cells against that version's lists).
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from typing import NamedTuple, Protocol

from lxml import etree

from ...models.bianca import constants as c
from ..reports.xlsx_editor import NS, XlsxPackage
from ..reports.xlsx_styled import Cell, StyledSheet, add_styled_sheet, estimate_height
from ..reports.xlsx_template import (
    _add_sheets,
    _drop_calc_chain,
    _full_calc_on_load,
    _serialise,
    clean_text,
)
from . import config, location_choices, lookups, template_compact
from . import layout as L

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
M = f"{{{NS['m']}}}"
X14 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
XM = "http://schemas.microsoft.com/office/excel/2006/main"
# The workbook's own list lengths (the cells cleared before writing the database's lists).
OLD_LAST_ROW = {
    L.OFFICES: 99, L.APPS: 600, L.CATEGORY: 30, L.GROUPS: 500, "MST_MTD Time": 20,
    "MST_Generic Value": 16, "MST System Usage": 9, "MST Recovery Strategy": 11,
    "MST Frecuency": 18,
}  # fmt: skip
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


def fits_workbook(cfg: config.Configuration) -> bool:
    """Whether the BIA workbook ver 2.4 can hold this configuration: its eight impact periods,
    its five personnel grades, four IT and four non-IT rows per function, 30 functions. A
    configuration that changed that structure gets the compact template (template_compact.py)."""
    from .defaults import default_payload

    workbook_grades = default_payload()["staff_grades"]
    return (
        tuple(cfg.PERIODS) == tuple(c.PERIODS)
        and [grade for grade in cfg.GRADES if grade["active"]] == workbook_grades
        and cfg.IT_SLOTS == c.IT_SLOTS
        and cfg.DEPENDENCY_SLOTS == c.DEPENDENCY_SLOTS
        and cfg.MAX_FUNCTIONS == c.MAX_FUNCTIONS
    )


def build_template(
    org: Org,
    cfg: config.Configuration | None = None,
    fill: Callable[[XlsxPackage], None] | None = None,
    more: dict[str, list[list[object]]] | None = None,
) -> bytes:
    """The workbook for `org`, with the lists of `cfg` (the active BIA configuration when
    left out). `fill` writes a BIA into it (export.py); without it, the template is blank.
    `more` are the rows of the "More" sheets (IT systems and dependencies past a function's four
    rows, export.py); the sheets are there, empty, in a blank template."""
    cfg = cfg or config.load()
    if not fits_workbook(cfg):
        return template_compact.build_template(org, cfg)  # type: ignore[arg-type]
    package = XlsxPackage(_clean_template())
    ends = _lists(package, cfg)
    _resize_lists(package, ends)
    _impact_rules(package, cfg, ends["MST_MTD Time!C"])
    _fix_function_25_projection(package)
    _sign(package, org, cfg)
    package.sheet(L.RA).set(L.RA_COMPLETED_CELL, None)  # the sample answered "Yes"
    if fill is not None:
        fill(package)
    package.set_properties(title=f"BIA {org.org_group or ''}".strip(), author="BIANCA - BCM Tools")
    return _finish(package.to_bytes(), org, cfg, more or {})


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


def _lists(package: XlsxPackage, cfg: config.Configuration) -> dict[str, int]:
    places = location_choices.office_rows(lookups.locations(limit=5000), cfg)
    apps = lookups.applications(limit=5000)
    categories = cfg.BF_CATEGORY_BY_MTD
    groups = ["NA", *lookups.org_options_groups()]
    ends = {
        L.OFFICES: _write_column(
            package,
            L.OFFICES,
            L.OFFICES_FIRST_ROW,
            {
                "B": list(range(1, len(places) + 1)),
                "C": [label for label, _ in places],
                "D": [address for _, address in places],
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
            {"B": list(categories), "C": list(categories.values())},
        ),
        L.GROUPS: _write_column(package, L.GROUPS, L.GROUPS_FIRST_ROW, {"A": groups}),
    }
    longest: dict[str, int] = {}
    for sheet, column, first, name in L.CONFIG_LISTS:
        values = list(getattr(cfg, name, None) or ())
        ends[f"{sheet}!{column}"] = _write_column(package, sheet, first, {column: values})
        longest[sheet] = max(longest.get(sheet, 0), len(values))
    # The "No" column (B) of the list sheets that have one, as long as their longest list.
    for sheet, length in longest.items():
        editor = package.sheet(sheet)
        if (editor.text("B3") or "").strip() != "No":
            continue
        for offset in range(max(length, OLD_LAST_ROW[sheet] - 3)):
            ref = f"B{4 + offset}"
            if offset < length:
                editor.set(ref, str(offset + 1))
            elif editor.cell(ref) is not None:
                editor.set(ref, None)
    return ends


def _impact_rules(package: XlsxPackage, cfg: config.Configuration, last_mtd: int) -> None:
    root = package.sheet(L.P1).root
    for rule in root.iter(f"{M}dataValidation"):
        formula = rule.find(f"{M}formula1")
        if formula is None:
            continue
        if rule.get("sqref") == "U10:U69":
            # Standard Excel list validation requires a name or INDIRECT across sheets.
            formula.text = f"""INDIRECT("'MST_MTD Time'!$C$4:$C${last_mtd}")"""
        elif formula.text == '"3,2,1"':
            formula.text = '"' + ",".join(str(score) for score in reversed(cfg.SCORES)) + '"'
    thresholds = {"D10:K69": cfg.LOSS_ALERT_IDR, "M10:T69": cfg.SCORE_ALERT}
    for block in root.iter(f"{M}conditionalFormatting"):
        threshold = thresholds.get(block.get("sqref"))
        if threshold is not None:
            for formula in block.iter(f"{M}formula"):
                formula.text = str(threshold)


def _fix_function_25_projection(package: XlsxPackage) -> None:
    # Raw Ver2.4 checks function 26 for emptiness but displays function 25 in these cells.
    for sheet, ref in ((L.P3, "E34"), (L.P4, "C32"), ("Appendix", "F31")):
        cell = package.sheet(sheet).cell(ref)
        formula = cell.find(f"{M}f") if cell is not None else None
        if formula is not None and formula.text and "BF_Criticality_25" in formula.text:
            formula.text = formula.text.replace("BF_Criticality_26", "BF_Criticality_25")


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
        *(
            (sheet, column, first, column, ends[f"{sheet}!{column}"])
            for sheet, column, first, _ in L.CONFIG_LISTS
        ),
    ]
    patterns = [
        (
            re.compile(rf"'{re.escape(sheet)}'!\${first}\${row}:\${last}\$\d+"),
            f"'{sheet}'!${first}${row}:${last}${end}",
        )
        for sheet, first, row, last, end in rules
    ]
    frequencies = f"'{L.FREQUENCY}'!$A$2:$A${ends[f'{L.FREQUENCY}!A']}"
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


def _sign(package: XlsxPackage, org: Org, cfg: config.Configuration) -> None:
    sheet = package.sheet(L.SIGN)
    sheet.set("D43", cfg.GUIDES.get("attestation", ""))
    sheet.wrap("D43")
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

    # Append the configured approval order after the workbook's original sign-off content.
    row = max(sheet.rows(), default=0) + 2
    modes = {
        "creator": "Assessment creator",
        "chosen": "Chosen by assessor",
        "default": "Default signer",
        "fixed": "Fixed signer",
    }
    rows = [("Approval template", "Signer selection")]
    for index, step in enumerate(cfg.SIGNOFF_STEPS, start=1):
        required = "Required" if step["required"] else "Optional"
        rows.append(
            (
                f"{index}. {step['title']}",
                f"{step['code']} \u2014 {required} \u2014 {modes[step['signer_mode']]}",
            )
        )
    for offset, (title, detail) in enumerate(rows):
        current = row + offset
        sheet.set(f"B{current}", title)
        sheet.set(f"D{current}", detail)
        sheet.add_merge(f"B{current}:C{current}")
        sheet.add_merge(f"D{current}:H{current}")
        sheet.wrap(f"B{current}")
        sheet.wrap(f"D{current}")
        sheet.fit_row(current, minimum=32)
    note = row + len(rows)
    sheet.set(
        f"B{note}",
        "Assign signers in the web BIA before submission. This is the saved template order.",
    )
    sheet.add_merge(f"B{note}:H{note}")
    sheet.wrap(f"B{note}")
    sheet.fit_row(note, minimum=32)
    package.set_print_area(L.SIGN, f"$B$1:$H${note}")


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


BLANK_MORE_ROWS = 20  # the input rows a blank "More" sheet shows


def _more_sheet(name: str, rows: list[list[object]]) -> StyledSheet:
    """A "More" sheet: a title, what goes in it, the headings and one row a system (or an
    upstream and downstream), the cells to fill in yellow as in the workbook."""
    headers = L.P2A_MORE_HEADERS if name == L.P2A_MORE else L.P2B_MORE_HEADERS
    widths: list[float] = [float(width) for width in L.MORE_WIDTHS[name]]
    last = len(headers)
    end = chr(ord("A") + last - 1)
    note = L.MORE_NOTES[name]
    body = rows or [[None] * last for _ in range(BLANK_MORE_ROWS)]
    cells: list[list[Cell | None]] = [
        [Cell(name, "title"), *[Cell(None, "title")] * (last - 1)],
        [Cell(note, "subtitle"), *[Cell(None, "subtitle")] * (last - 1)],
        [Cell(header, "head") for header in headers],
    ]
    cells += [
        [Cell(value, "set_by" if at == 1 else "fill_in") for at, value in enumerate(row)]
        for row in body
    ]
    return StyledSheet(
        name=name,
        rows=cells,
        widths=widths,
        before=L.META,
        merges=[f"A1:{end}1", f"A2:{end}2"],
        heights={
            1: 28,
            2: estimate_height(note, sum(widths), 10),
            3: max(estimate_height(h, w) for h, w in zip(headers, widths, strict=True)),
        },
    )


def _finish(
    data: bytes,
    org: Org,
    cfg: config.Configuration,
    more: dict[str, list[list[object]]] | None = None,
) -> bytes:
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
        str(cfg.version_id or 0),
        cfg.code,
    )
    rows = [list(row) for row in zip(L.META_ROWS, values, strict=True)]
    # Only the hidden BIANCA sheet is added: the workbook keeps the bank's sheets, as they are.
    added = _add_sheets(members, {L.META: rows})
    # The "More" sheets go at the end, before the hidden BIANCA one; the workbook still opens
    # where it did (a styled sheet would make itself the one shown).
    sheets_before = {name: members[name] for name in members if name.startswith("xl/worksheets/")}
    opened = etree.fromstring(members["xl/workbook.xml"]).find("m:bookViews/m:workbookView", NS)
    active_tab = opened.get("activeTab") if opened is not None else None
    for name in (L.P2A_MORE, L.P2B_MORE):
        part = add_styled_sheet(members, _more_sheet(name, (more or {}).get(name, [])), clean_text)
        members[part] = re.sub(rb'\s+tabSelected="1"', b"", members[part], count=1)
        added.append(part)
    members.update(sheets_before)
    workbook = etree.fromstring(members["xl/workbook.xml"])
    view = workbook.find("m:bookViews/m:workbookView", NS)
    if view is not None:
        if active_tab is None:
            view.attrib.pop("activeTab", None)
        else:
            view.set("activeTab", active_tab)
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
