"""Rows added to a function's block of Part 2a / Pt2b, for its IT systems and upstreams /
downstreams past the workbook's four (MoM 8 Dec).

Excel's Insert Row, done on the XML: the rows below move down, and so does everything that points
at them. That is the formulas of every sheet and the defined names (MTD_n, BF_Criticality_n,
Planned_Capacity n, the justification boxes, the print area), plus this sheet's merged cells,
drop-downs, conditional formats, links, notes and pictures. A new row is a copy of the row above
it, styles and formulas included, with its values left empty.
"""

from __future__ import annotations

import copy
import re

from lxml import etree
from openpyxl.formula.translate import Translator

from ..reports.xlsx_editor import NS, XlsxPackage

M = f"{{{NS['m']}}}"
XM = "http://schemas.microsoft.com/office/excel/2006/main"
XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
REL_COMMENTS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
REL_VML = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing"
REL_DRAWING = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"
LAST_ROW = 1_048_576

# A cell or a range, with its sheet if it says one. Not part of a name (MTD_1, Process1) or of a
# function (LOG10(), and not a sheet name itself.
_REF = re.compile(
    r"(?<![\w.$'!])(?P<sheet>'(?:[^']|'')+'!|[A-Za-z_][\w.]*!)?"
    r"(?P<c1>\$?[A-Z]{1,3})(?P<r1>\$?\d+)"
    r"(?::(?P<c2>\$?[A-Z]{1,3})(?P<r2>\$?\d+))?"
    r"(?![\w(!])"
)
_STRING = re.compile(r'("(?:[^"]|"")*")')
_ROW = re.compile(r"(\$?)(\d+)")


def _moved(row_text: str, after: int, count: int) -> str:
    dollar, digits = _ROW.fullmatch(row_text).groups()  # type: ignore[union-attr]
    number = int(digits)
    if after < number < LAST_ROW:
        number += count
    return f"{dollar}{number}"


def _sheet_of(prefix: str | None, own: str | None) -> str | None:
    if prefix is None:
        return own
    name = prefix[:-1]
    if name.startswith("'"):
        name = name[1:-1].replace("''", "'")
    return name


def shift_formula(text: str, own: str | None, target: str, after: int, count: int) -> str:
    """`text` (a formula on sheet `own`, None for a defined name) with its references to rows
    below `after` on sheet `target` moved down `count` rows."""

    def move(match: re.Match) -> str:
        if _sheet_of(match.group("sheet"), own) != target:
            return match.group(0)
        out = (match.group("sheet") or "") + match.group("c1")
        out += _moved(match.group("r1"), after, count)
        if match.group("c2"):
            out += ":" + match.group("c2") + _moved(match.group("r2"), after, count)
        return out

    parts = _STRING.split(text)
    return "".join(part if i % 2 else _REF.sub(move, part) for i, part in enumerate(parts))


def _shift_ranges(text: str, after: int, count: int) -> str:
    """A list of ranges (sqref) of the sheet itself."""
    out = []
    for ref in text.split():
        cells = ref.split(":")
        moved = [
            re.sub(r"\d+$", lambda m: _moved(m.group(0), after, count), cell) for cell in cells
        ]
        out.append(":".join(moved))
    return " ".join(out)


def _renumber(row, number: int) -> None:
    row.set("r", str(number))
    for cell in row.iterfind("m:c", NS):
        column = re.match(r"[A-Z]+", cell.get("r")).group(0)  # type: ignore[union-attr]
        cell.set("r", f"{column}{number}")


def insert_rows(package: XlsxPackage, sheet_name: str, after: int, count: int) -> None:
    """Insert `count` rows below row `after` of `sheet_name`, each a copy of row `after`."""
    if count <= 0:
        return
    editor = package.sheet(sheet_name)
    rows = editor.rows()
    source = rows.get(after)

    # The rows below move down.
    for number in sorted((n for n in rows if n > after), reverse=True):
        _renumber(rows[number], number + count)

    # Every formula pointing at them follows, on every sheet, and so do the defined names.
    for name in package.sheet_parts():
        root = package.sheet(name).root
        for element in root.iter(f"{M}f", f"{M}formula", f"{M}formula1", f"{M}formula2"):
            if element.text:
                element.text = shift_formula(element.text, name, sheet_name, after, count)
        for element in root.iter(f"{{{XM}}}f"):
            if element.text:
                element.text = shift_formula(element.text, name, sheet_name, after, count)
    workbook = package.xml("xl/workbook.xml")
    for defined in workbook.iterfind("m:definedNames/m:definedName", NS):
        if defined.text:
            defined.text = shift_formula(defined.text, None, sheet_name, after, count)

    # This sheet's merged cells, drop-downs, conditional formats and links.
    root = editor.root
    for element, attribute in (
        *((e, "ref") for e in root.iterfind("m:mergeCells/m:mergeCell", NS)),
        *((e, "ref") for e in root.iterfind("m:hyperlinks/m:hyperlink", NS)),
        *((e, "sqref") for e in root.iter(f"{M}dataValidation")),
        *((e, "sqref") for e in root.iter(f"{M}conditionalFormatting")),
    ):
        if element.get(attribute):
            element.set(attribute, _shift_ranges(element.get(attribute), after, count))
    for element in root.iter(f"{{{XM}}}sqref"):
        if element.text:
            element.text = _shift_ranges(element.text, after, count)

    # Its notes and pictures.
    for _rid, rel_type, target in package.relationships(editor.part):
        if target not in package.members:
            continue
        if rel_type == REL_COMMENTS:
            for comment in package.xml(target).iter(f"{M}comment"):
                comment.set("ref", _shift_ranges(comment.get("ref"), after, count))
        elif rel_type == REL_DRAWING:
            for marker in package.xml(target).iter(f"{{{XDR}}}from", f"{{{XDR}}}to"):
                row = marker.find(f"{{{XDR}}}row")
                if row is not None and int(row.text) >= after:
                    row.text = str(int(row.text) + count)
        elif rel_type == REL_VML:
            package.members[target] = _shift_vml(package.members[target], after, count)

    # The new rows: copies of row `after`, formulas moved to their row, values left out.
    anchor = next((row for row in editor.data.iterfind("m:row", NS) if int(row.get("r")) > after),
                  None)  # fmt: skip
    for offset in range(1, count + 1):
        number = after + offset
        if source is None:
            new = etree.Element(f"{M}row", r=str(number))
        else:
            new = copy.deepcopy(source)
            _renumber(new, number)
            for cell in new.iterfind("m:c", NS):
                formula = cell.find("m:f", NS)
                for child in list(cell):
                    if child is not formula:
                        cell.remove(child)
                cell.attrib.pop("t", None)
                if formula is not None and formula.text:
                    origin = f"{_column(cell)}{after}"
                    moved = Translator(f"={formula.text}", origin=origin).translate_formula(
                        cell.get("r")
                    )
                    formula.text = moved[1:]
                    for attribute in ("t", "ref", "si"):
                        formula.attrib.pop(attribute, None)
        if anchor is None:
            editor.data.append(new)
        else:
            anchor.addprevious(new)


def _column(cell) -> str:
    return re.match(r"[A-Z]+", cell.get("r")).group(0)  # type: ignore[union-attr]


def _shift_vml(data: bytes, after: int, count: int) -> bytes:
    """A legacy drawing's notes: their row (x:Row) and anchor (x:Anchor), counted from 0."""
    text = data.decode("utf-8", errors="replace")

    def row(match: re.Match) -> str:
        number = int(match.group(2))
        return f"{match.group(1)}{number + count if number >= after else number}{match.group(3)}"

    text = re.sub(r"(<x:Row>)(\d+)(</x:Row>)", row, text)

    def anchor(match: re.Match) -> str:
        values = [value.strip() for value in match.group(2).split(",")]
        if len(values) == 8:
            for index in (2, 6):
                if values[index].isdigit() and int(values[index]) >= after:
                    values[index] = str(int(values[index]) + count)
        return f"{match.group(1)}{', '.join(values)}{match.group(3)}"

    text = re.sub(r"(<x:Anchor>)([^<]*)(</x:Anchor>)", anchor, text)
    return text.encode("utf-8")
