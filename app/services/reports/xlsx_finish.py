"""Last touches on a filled .xlsx package, at the XML level: drop-down lists, sheet
protection with editable input cells, sheet states and a draft marking.

The functions work on the package parts (`members`, part name -> bytes) that
`XlsxTemplate.fill(finish=...)` hands over, so charts, form controls and drawings stay as
the template has them.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping

from lxml import etree
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_from_string,
    get_column_letter,
    range_boundaries,
)

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
M = f"{{{NS_MAIN}}}"
NS = {"m": NS_MAIN, "rel": NS_PKG}

# CT_Worksheet: the order its children must keep.
_ORDER = [
    "sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData", "sheetCalcPr",
    "sheetProtection", "protectedRanges", "scenarios", "autoFilter", "sortState",
    "dataConsolidate", "customSheetViews", "mergeCells", "phoneticPr", "conditionalFormatting",
    "dataValidations", "hyperlinks", "printOptions", "pageMargins", "pageSetup", "headerFooter",
    "rowBreaks", "colBreaks", "customProperties", "cellWatches", "ignoredErrors", "smartTags",
    "drawing", "legacyDrawing", "legacyDrawingHF", "drawingHF", "picture", "oleObjects",
    "controls", "webPublishItems", "tableParts", "extLst",
]  # fmt: skip
_UNKNOWN = _ORDER.index("controls")  # mc:AlternateContent wraps controls and OLE objects


def _serialise(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _local(tag: object) -> str:
    return tag.split("}", 1)[1] if isinstance(tag, str) and "}" in tag else str(tag)


def _rank(element) -> int:
    name = _local(element.tag)
    return _ORDER.index(name) if name in _ORDER else _UNKNOWN


def _place(root, element) -> None:
    """Insert `element` where the schema wants it among `root`'s children."""
    rank = _rank(element)
    for index, child in enumerate(root):
        if not isinstance(child.tag, str):
            continue
        if _rank(child) > rank:
            root.insert(index, element)
            return
    root.append(element)


def sheet_parts(members: Mapping[str, bytes]) -> dict[str, str]:
    """Sheet name -> part name, for every sheet of the package."""
    workbook = etree.fromstring(members["xl/workbook.xml"])
    rels = etree.fromstring(members["xl/_rels/workbook.xml.rels"])
    targets = {}
    for rel in rels.iterfind("rel:Relationship", NS):
        target = rel.get("Target")
        targets[rel.get("Id")] = target[1:] if target.startswith("/") else f"xl/{target}"
    return {
        sheet.get("name"): targets[sheet.get(f"{{{NS_REL}}}id")]
        for sheet in workbook.iterfind("m:sheets/m:sheet", NS)
    }


def expand(refs: Iterable[str]) -> list[str]:
    """ "B9:D10" and "E12" -> every cell reference they cover."""
    cells: list[str] = []
    for ref in refs:
        if ":" not in ref:
            cells.append(ref)
            continue
        low_col, low_row, high_col, high_row = range_boundaries(ref)
        for row in range(low_row, high_row + 1):
            for col in range(low_col, high_col + 1):
                cells.append(f"{get_column_letter(col)}{row}")
    return cells


# --- drop-down lists -------------------------------------------------------------------------


def set_validations(members: dict[str, bytes], part: str, lists: list[tuple[str, str]]) -> None:
    """Replace the list validations of a sheet with `lists`: (sqref, formula1), where formula1
    is a range such as `Lists!$A$2:$A$6`. Validations of other types stay."""
    root = etree.fromstring(members[part])
    holder = root.find("m:dataValidations", NS)
    if holder is None:
        holder = etree.Element(f"{M}dataValidations")
        _place(root, holder)
    for item in list(holder):
        if item.get("type") == "list":
            holder.remove(item)
    for sqref, formula in lists:
        item = etree.SubElement(
            holder,
            f"{M}dataValidation",
            {
                "type": "list",
                "allowBlank": "1",
                "showInputMessage": "1",
                "showErrorMessage": "1",
                "sqref": sqref,
            },
        )
        etree.SubElement(item, f"{M}formula1").text = formula
    if len(holder):
        holder.set("count", str(len(holder)))
    else:
        root.remove(holder)
    members[part] = _serialise(root)


# --- protection ------------------------------------------------------------------------------


class _ProtectionStyles:
    """Clones of cell formats with the other `locked` value, appended to styles.xml once
    each. The official form leaves some cells unlocked that are not input cells."""

    def __init__(self, members: dict[str, bytes]):
        self.members = members
        self.root = etree.fromstring(members["xl/styles.xml"])
        self.xfs = self.root.find("m:cellXfs", NS)
        self.clones: dict[tuple[int, bool], int] = {}

    def _xf(self, style: int):
        return self.xfs[style] if style < len(self.xfs) else self.xfs[0]

    def is_locked(self, style: int) -> bool:
        protection = self._xf(style).find("m:protection", NS)
        return protection is None or protection.get("locked") not in ("0", "false")

    def index(self, style: int, locked: bool) -> int:
        if self.is_locked(style) == locked:
            return style
        if (style, locked) not in self.clones:
            clone = copy.deepcopy(self._xf(style))
            for child in clone.findall("m:protection", NS):
                clone.remove(child)
            clone.set("applyProtection", "1")
            protection = etree.Element(f"{M}protection", locked="1" if locked else "0")
            ext = clone.find("m:extLst", NS)
            if ext is not None:
                ext.addprevious(protection)
            else:
                clone.append(protection)
            self.xfs.append(clone)
            self.clones[(style, locked)] = len(self.xfs) - 1
        return self.clones[(style, locked)]

    def save(self) -> None:
        self.xfs.set("count", str(len(self.xfs)))
        self.members["xl/styles.xml"] = _serialise(self.root)


def _row_of(sheet_data, number: int):
    for row in sheet_data.iterfind("m:row", NS):
        current = int(row.get("r"))
        if current == number:
            return row
        if current > number:
            new = etree.Element(f"{M}row", r=str(number))
            row.addprevious(new)
            return new
    return etree.SubElement(sheet_data, f"{M}row", r=str(number))


def _cell_of(row, ref: str):
    column = column_index_from_string(coordinate_from_string(ref)[0])
    for cell in row.iterfind("m:c", NS):
        current = column_index_from_string(coordinate_from_string(cell.get("r"))[0])
        if current == column:
            return cell
        if current > column:
            new = etree.Element(f"{M}c", r=ref)
            cell.addprevious(new)
            return new
    return etree.SubElement(row, f"{M}c", r=ref)


def protect(
    members: dict[str, bytes],
    parts: Iterable[str],
    unlocked: Mapping[str, Iterable[str]] | None = None,
    keep: Iterable[str] = (),
) -> None:
    """Protect each sheet in `parts` (no password: it stops slips, the server checks every
    value anyway). The cells in `unlocked` (part -> refs or ranges) stay editable and every
    other cell is locked, except on the parts in `keep`, whose own cell styles already say
    which cells are editable. Objects (the Upgrade / Downgrade tick boxes) stay usable; rows
    and columns can still be resized."""
    styles = _ProtectionStyles(members)
    unlocked = unlocked or {}
    keep = set(keep)
    for part in parts:
        root = etree.fromstring(members[part])
        sheet_data = root.find("m:sheetData", NS)
        editable = set(expand(unlocked.get(part, ())))
        # Lock what the form left unlocked (cells, whole rows and columns) ...
        for column in [] if part in keep else root.iterfind("m:cols/m:col", NS):
            if column.get("style"):
                column.set("style", str(styles.index(int(column.get("style")), True)))
        for row in [] if part in keep else sheet_data.iterfind("m:row", NS):
            if row.get("s"):
                row.set("s", str(styles.index(int(row.get("s")), True)))
            for cell in row.iterfind("m:c", NS):
                if cell.get("r") not in editable and cell.get("s"):
                    cell.set("s", str(styles.index(int(cell.get("s")), True)))
        # ... then unlock the input cells.
        for ref in editable:
            row = _row_of(sheet_data, int(re.sub(r"\D", "", ref)))
            cell = _cell_of(row, ref)
            cell.set("s", str(styles.index(int(cell.get("s") or row.get("s") or 0), False)))
        for old in root.findall("m:sheetProtection", NS):
            root.remove(old)
        protection = etree.Element(
            f"{M}sheetProtection",
            {
                "sheet": "1",
                "objects": "0",
                "scenarios": "1",
                "formatColumns": "0",
                "formatRows": "0",
            },
        )
        _place(root, protection)
        members[part] = _serialise(root)
    styles.save()


def set_sheet_states(members: dict[str, bytes], states: Mapping[str, str]) -> None:
    """Sheet name -> "visible", "hidden" or "veryHidden" (not shown in Excel's Unhide list)."""
    workbook = etree.fromstring(members["xl/workbook.xml"])
    for sheet in workbook.iterfind("m:sheets/m:sheet", NS):
        state = states.get(sheet.get("name"))
        if state == "visible":
            sheet.attrib.pop("state", None)
        elif state:
            sheet.set("state", state)
    members["xl/workbook.xml"] = _serialise(workbook)


def protect_structure(members: dict[str, bytes]) -> None:
    """Lock the workbook structure: sheets can't be added, renamed, moved or unhidden."""
    workbook = etree.fromstring(members["xl/workbook.xml"])
    for old in workbook.findall("m:workbookProtection", NS):
        workbook.remove(old)
    protection = etree.Element(f"{M}workbookProtection", lockStructure="1")
    # CT_Workbook: fileVersion, fileSharing, workbookPr, workbookProtection, bookViews, ...
    anchor = workbook.find("m:bookViews", NS)
    if anchor is None:
        anchor = workbook.find("m:sheets", NS)
    anchor.addprevious(protection)
    members["xl/workbook.xml"] = _serialise(workbook)


def mark_sheets(members: dict[str, bytes], parts: Iterable[str], color: str, header: str) -> None:
    """A tab colour and a printed header on each sheet (the draft marking)."""
    for part in parts:
        root = etree.fromstring(members[part])
        properties = root.find("m:sheetPr", NS)
        if properties is None:
            properties = etree.Element(f"{M}sheetPr")
            _place(root, properties)
        for old in properties.findall("m:tabColor", NS):
            properties.remove(old)
        properties.insert(0, etree.Element(f"{M}tabColor", rgb=color))
        footer = root.find("m:headerFooter", NS)
        if footer is None:
            footer = etree.Element(f"{M}headerFooter")
            _place(root, footer)
        odd = footer.find("m:oddHeader", NS)
        if odd is None:
            odd = etree.Element(f"{M}oddHeader")
            footer.insert(0, odd)
        odd.text = f'&C&"-,Bold"&14&K{color[-6:]}{header}'
        members[part] = _serialise(root)
