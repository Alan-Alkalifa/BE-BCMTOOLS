"""A formatted sheet added to an .xlsx template at the XML level.

`xlsx_template` keeps the template untouched and only writes values. This module adds one
sheet that is *designed* (title band, section bands, bordered cells, wrapped text, widths) and
places it before a named sheet. The sheet's cell styles are appended to the workbook's
`styles.xml`; nothing existing is changed except the sheet order bookkeeping (defined names
bound to a sheet position, the active tab).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from lxml import etree
from openpyxl.utils.cell import get_column_letter

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
M = f"{{{NS_MAIN}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
WORKSHEET_REL = f"{NS_REL}/worksheet"
WORKSHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"

# The workbook's own palette (theme: accent1 4F81BD, dark blue 1F497D).
BLUE = "FF4F81BD"
DARK_BLUE = "FF1F497D"
LIGHT_BLUE = "FFDCE6F1"
MID_BLUE = "FFB8CCE4"
INPUT = "FFFFFFCC"  # the yellow the form already uses for cells to fill in
GREY = "FFF2F2F2"
LINE = "FFBFBFBF"


@dataclass(frozen=True)
class Style:
    size: float = 11
    bold: bool = False
    italic: bool = False
    color: str = "FF000000"
    fill: str | None = None
    border: str | None = None  # "thin" for a light grid, "band" for a bottom rule
    align: str = "left"
    valign: str = "center"
    wrap: bool = True
    indent: int = 0
    locked: bool = True  # False: the cell stays editable on a protected sheet


STYLES: dict[str, Style] = {
    "title": Style(16, True, color="FFFFFFFF", fill=BLUE, indent=1, wrap=False),
    "subtitle": Style(10, italic=True, color="FF595959", indent=1),
    "band": Style(12, True, color=DARK_BLUE, fill=LIGHT_BLUE, border="band", indent=1, wrap=False),
    "head": Style(11, True, fill=MID_BLUE, border="thin", indent=1),
    "label": Style(11, True, border="thin", indent=1),
    "fill_in": Style(11, fill=INPUT, border="thin", indent=1, locked=False),
    "set_by": Style(11, fill=GREY, border="thin", indent=1),
    "note": Style(10, italic=True, color="FF595959", border="thin", indent=1),
    "text": Style(11, border="thin", indent=1),
    "legend_fill_in": Style(10, True, fill=INPUT, border="thin", align="center"),
    "legend_set_by": Style(10, True, fill=GREY, border="thin", align="center"),
    "plain": Style(11),
    "draft": Style(12, True, color="FFFFFFFF", fill="FFC00000", indent=1, wrap=False),
}


@dataclass
class Cell:
    value: object = None
    style: str = "plain"


@dataclass
class StyledSheet:
    name: str
    rows: list[list[Cell | None]]
    widths: list[float]
    before: str  # the sheet this one is placed in front of
    merges: list[str] = field(default_factory=list)
    heights: dict[int, float] = field(default_factory=dict)
    # (cell, allowed values or a range formula such as "Lists!$A$2:$A$6"): a drop-down list.
    lists: list[tuple[str, list[str] | str]] = field(default_factory=list)
    tab_color: str = BLUE


def estimate_height(text: object, width: float, size: float = 11, minimum: float = 20) -> float:
    """A row height that fits `text` wrapped in a column `width` characters wide."""
    if not text:
        return minimum
    per_line = max(int(width * (11 / size) * 0.95), 1)
    lines = sum(max(math.ceil(len(part) / per_line), 1) for part in str(text).split("\n"))
    return max(minimum, lines * (size * 1.4) + 6)


# --- styles.xml ------------------------------------------------------------------------------


def _append(parent, tag: str) -> etree._Element:
    element = etree.SubElement(parent, f"{M}{tag}")
    return element


def register_styles(styles: bytes, names: list[str]) -> tuple[bytes, dict[str, int]]:
    """Append the cell formats for `names` to styles.xml; returns it with name -> style index."""
    root = etree.fromstring(styles)
    fonts = root.find("m:fonts", {"m": NS_MAIN})
    fills = root.find("m:fills", {"m": NS_MAIN})
    borders = root.find("m:borders", {"m": NS_MAIN})
    xfs = root.find("m:cellXfs", {"m": NS_MAIN})
    ids: dict[str, int] = {}
    font_ids: dict[tuple, int] = {}
    fill_ids: dict[str | None, int] = {}
    border_ids: dict[str | None, int] = {}

    def font(style: Style) -> int:
        key = (style.size, style.bold, style.italic, style.color)
        if key not in font_ids:
            element = _append(fonts, "font")
            if style.bold:
                _append(element, "b")
            if style.italic:
                _append(element, "i")
            _append(element, "sz").set("val", str(style.size))
            _append(element, "color").set("rgb", style.color)
            _append(element, "name").set("val", "Calibri")
            _append(element, "family").set("val", "2")
            font_ids[key] = len(fonts) - 1
        return font_ids[key]

    def fill(color: str | None) -> int:
        if color is None:
            return 0
        if color not in fill_ids:
            element = _append(fills, "fill")
            pattern = _append(element, "patternFill")
            pattern.set("patternType", "solid")
            _append(pattern, "fgColor").set("rgb", color)
            _append(pattern, "bgColor").set("indexed", "64")
            fill_ids[color] = len(fills) - 1
        return fill_ids[color]

    def border(kind: str | None) -> int:
        if kind is None:
            return 0
        if kind not in border_ids:
            element = _append(borders, "border")
            for side in ("left", "right", "top", "bottom"):
                edge = _append(element, side)
                if kind == "thin" or (kind == "band" and side == "bottom"):
                    edge.set("style", "thin" if kind == "thin" else "medium")
                    _append(edge, "color").set("rgb", LINE if kind == "thin" else BLUE)
            _append(element, "diagonal")
            border_ids[kind] = len(borders) - 1
        return border_ids[kind]

    for name in names:
        style = STYLES[name]
        xf = _append(xfs, "xf")
        xf.set("numFmtId", "0")
        xf.set("fontId", str(font(style)))
        xf.set("fillId", str(fill(style.fill)))
        xf.set("borderId", str(border(style.border)))
        xf.set("xfId", "0")
        for flag in ("applyFont", "applyFill", "applyBorder", "applyAlignment"):
            xf.set(flag, "1")
        alignment = _append(xf, "alignment")
        alignment.set("horizontal", style.align)
        alignment.set("vertical", style.valign)
        if style.wrap:
            alignment.set("wrapText", "1")
        if style.indent:
            alignment.set("indent", str(style.indent))
        if not style.locked:
            xf.set("applyProtection", "1")
            _append(xf, "protection").set("locked", "0")
        ids[name] = len(xfs) - 1
    for parent in (fonts, fills, borders, xfs):
        parent.set("count", str(len(parent)))
    return (
        etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True),
        ids,
    )


# --- the sheet part --------------------------------------------------------------------------


def _sheet_xml(sheet: StyledSheet, ids: dict[str, int], clean) -> bytes:
    root = etree.Element(f"{M}worksheet", nsmap={None: NS_MAIN})
    properties = _append(root, "sheetPr")
    _append(properties, "tabColor").set("rgb", sheet.tab_color)
    _append(properties, "pageSetUpPr").set("fitToPage", "1")
    last = max((len(row) for row in sheet.rows), default=1)
    _append(root, "dimension").set("ref", f"A1:{get_column_letter(last)}{len(sheet.rows)}")
    views = _append(root, "sheetViews")
    view = _append(views, "sheetView")
    view.set("showGridLines", "0")
    view.set("tabSelected", "1")
    view.set("workbookViewId", "0")
    _append(root, "sheetFormatPr").set("defaultRowHeight", "15")
    cols = _append(root, "cols")
    for index, width in enumerate(sheet.widths, start=1):
        _append(cols, "col").attrib.update(
            {"min": str(index), "max": str(index), "width": str(width), "customWidth": "1"}
        )
    data = _append(root, "sheetData")
    for number, cells in enumerate(sheet.rows, start=1):
        row = _append(data, "row")
        row.set("r", str(number))
        height = sheet.heights.get(number)
        if height:
            row.set("ht", f"{height:.1f}")
            row.set("customHeight", "1")
        for index, cell in enumerate(cells, start=1):
            if cell is None:
                continue
            element = _append(row, "c")
            element.set("r", f"{get_column_letter(index)}{number}")
            element.set("s", str(ids[cell.style]))
            if cell.value not in (None, ""):
                element.set("t", "inlineStr")
                text = _append(_append(element, "is"), "t")
                text.text = clean(str(cell.value))
                text.set(XML_SPACE, "preserve")
    if sheet.merges:
        merges = _append(root, "mergeCells")
        merges.set("count", str(len(sheet.merges)))
        for ref in sheet.merges:
            _append(merges, "mergeCell").set("ref", ref)
    if sheet.lists:
        validations = _append(root, "dataValidations")
        validations.set("count", str(len(sheet.lists)))
        for ref, allowed in sheet.lists:
            item = _append(validations, "dataValidation")
            item.attrib.update(
                {"type": "list", "allowBlank": "1", "showErrorMessage": "1", "sqref": ref}
            )
            _append(item, "formula1").text = (
                allowed if isinstance(allowed, str) else '"' + ",".join(allowed) + '"'
            )
    margins = _append(root, "pageMargins")
    margins.attrib.update(
        {
            "left": "0.5",
            "right": "0.5",
            "top": "0.6",
            "bottom": "0.6",
            "header": "0.3",
            "footer": "0.3",
        }
    )
    setup = _append(root, "pageSetup")
    setup.attrib.update(
        {"orientation": "landscape", "paperSize": "9", "fitToWidth": "1", "fitToHeight": "0"}
    )
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def add_styled_sheet(members: dict[str, bytes], sheet: StyledSheet, clean) -> str:
    """Add `sheet` to the package `members`, in front of `sheet.before`; returns the new part
    name. It becomes the sheet the workbook opens on."""
    styles, ids = register_styles(
        members["xl/styles.xml"], sorted({c.style for r in sheet.rows for c in r if c})
    )
    members["xl/styles.xml"] = styles

    workbook = etree.fromstring(members["xl/workbook.xml"])
    rels = etree.fromstring(members["xl/_rels/workbook.xml.rels"])
    types = etree.fromstring(members["[Content_Types].xml"])
    ns = {"m": NS_MAIN}
    sheets = workbook.find("m:sheets", ns)
    names = [element.get("name") for element in sheets]
    position = names.index(sheet.before) if sheet.before in names else len(names)

    number = 1
    while f"xl/worksheets/sheet{number}.xml" in members:
        number += 1
    part = f"xl/worksheets/sheet{number}.xml"
    rel_ids = {rel.get("Id") for rel in rels}
    rel_id = f"rIdStyled{number}"
    while rel_id in rel_ids:
        rel_id += "x"
    members[part] = _sheet_xml(sheet, ids, clean)

    element = etree.Element(
        f"{M}sheet",
        {
            "name": sheet.name[:31],
            "sheetId": str(max(int(s.get("sheetId")) for s in sheets) + 1),
            f"{{{NS_REL}}}id": rel_id,
        },
    )
    sheets.insert(position, element)
    etree.SubElement(
        rels,
        f"{{{NS_PKG}}}Relationship",
        {"Id": rel_id, "Type": WORKSHEET_REL, "Target": f"worksheets/sheet{number}.xml"},
    )
    etree.SubElement(
        types, f"{{{NS_CT}}}Override", {"PartName": f"/{part}", "ContentType": WORKSHEET_TYPE}
    )

    # Defined names bound to a sheet by position move with the sheets behind the new one.
    for name in workbook.iterfind(".//m:definedName[@localSheetId]", ns):
        index = int(name.get("localSheetId"))
        if index >= position:
            name.set("localSheetId", str(index + 1))
    view = workbook.find("m:bookViews/m:workbookView", ns)
    if view is not None:
        view.set("activeTab", str(position))
        if int(view.get("firstSheet", "0")) > position:
            view.set("firstSheet", str(position))
    # Only one sheet may be selected, or Excel groups them and edits land on both.
    for other, data in list(members.items()):
        if other.startswith("xl/worksheets/sheet") and other != part:
            members[other] = re.sub(rb'\s+tabSelected="1"', b"", data, count=1)

    for name, root in (
        ("xl/workbook.xml", workbook),
        ("xl/_rels/workbook.xml.rels", rels),
        ("[Content_Types].xml", types),
    ):
        members[name] = etree.tostring(
            root, xml_declaration=True, encoding="UTF-8", standalone=True
        )
    return part
