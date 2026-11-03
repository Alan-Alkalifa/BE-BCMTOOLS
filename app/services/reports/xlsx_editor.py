"""Edit an .xlsx package at the XML level: write cells, rebuild a block of rows, drop parts.

`XlsxTemplate` (xlsx_template.py) fills fixed input cells and re-caches the formulas. Some
templates also need their structure changed first — a table that grows with the data, review
comments or links to other people's files that must not travel with a report — which is what
this module does, without going through openpyxl (which would lose drawings, data validation
extensions and print settings). The result is passed to `XlsxTemplate` to compute the formulas.
"""

from __future__ import annotations

import copy
import io
import math
import re
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from posixpath import basename, dirname, join, normpath

from lxml import etree
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_from_string,
    get_column_letter,
    range_boundaries,
)

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
}
M = f"{{{NS['m']}}}"
R_ID = f"{{{NS['r']}}}id"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
MAX_CELL_TEXT = 32_767
DEFAULT_ROW_HEIGHT = 15.0
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# "[4]Formula!A1" and "'[1]Rating Code'!$B$3": a reference into another workbook.
_EXTERNAL_QUOTED = re.compile(r"'\[\d+\]((?:[^']|'')+)'!")
_EXTERNAL_PLAIN = re.compile(r"\[\d+\]([A-Za-z_][\w.]*)!")

REL_COMMENTS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
REL_THREADED = "http://schemas.microsoft.com/office/2017/10/relationships/threadedComment"
REL_PERSON = "http://schemas.microsoft.com/office/2017/10/relationships/person"
REL_VML = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing"
REL_EXTERNAL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink"
REL_PIVOT_TABLE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/pivotTable"
REL_PIVOT_CACHE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/pivotCacheDefinition"
)
REL_PIVOT_RECORDS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/pivotCacheRecords"
)


def clean_text(value: str) -> str:
    return _ILLEGAL_XML.sub("", value)[:MAX_CELL_TEXT]


def without_external_links(formula: str) -> str:
    """Point references into another workbook at this one's sheet of the same name."""
    formula = _EXTERNAL_QUOTED.sub(lambda m: f"'{m.group(1)}'!", formula)
    return _EXTERNAL_PLAIN.sub(lambda m: f"{m.group(1)}!", formula)


@dataclass(frozen=True)
class Formula:
    """A formula to write into a cell (without the leading "=")."""

    text: str


def _serialise(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _rels_path(part: str) -> str:
    return join(dirname(part), "_rels", basename(part) + ".rels")


def _resolve(base: str, target: str) -> str:
    if target.startswith("/"):
        return target[1:]
    return normpath(join(base, target))


def _split(ref: str) -> tuple[int, int]:
    letters, row = coordinate_from_string(ref.replace("$", ""))
    return column_index_from_string(letters), row


class XlsxPackage:
    """An .xlsx file held in memory, its XML parts parsed on first use."""

    def __init__(self, data: bytes):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.infos = archive.infolist()
            self.members = {info.filename: archive.read(info) for info in self.infos}
        self._xml: dict[str, etree._Element] = {}
        self._sheets: dict[str, SheetEditor] = {}

    # --- parts ----------------------------------------------------------------------------

    def xml(self, part: str):
        if part not in self._xml:
            self._xml[part] = etree.fromstring(self.members[part])
        return self._xml[part]

    def relationships(self, part: str) -> list[tuple[str, str, str]]:
        """(id, type, resolved target) of a part's relationships."""
        path = _rels_path(part)
        if path not in self.members:
            return []
        base = dirname(part)
        result = []
        for rel in self.xml(path).iterfind("rel:Relationship", NS):
            target = rel.get("Target")
            resolved = target if rel.get("TargetMode") == "External" else _resolve(base, target)
            result.append((rel.get("Id"), rel.get("Type"), resolved))
        return result

    def sheet_parts(self) -> dict[str, str]:
        workbook = self.xml("xl/workbook.xml")
        targets = {rid: target for rid, _type, target in self.relationships("xl/workbook.xml")}
        return {
            sheet.get("name"): targets[sheet.get(R_ID)]
            for sheet in workbook.iterfind("m:sheets/m:sheet", NS)
        }

    def sheet(self, name: str) -> SheetEditor:
        if name not in self._sheets:
            self._sheets[name] = SheetEditor(self, name, self.sheet_parts()[name])
        return self._sheets[name]

    def remove_part(self, part: str) -> None:
        """Remove a part, what only it points to (its .rels), the relationships to it and the
        elements that use those relationships (e.g. <legacyDrawing r:id>)."""
        if part not in self.members:
            return
        self.members.pop(part, None)
        self._xml.pop(part, None)
        self.members.pop(_rels_path(part), None)
        self._xml.pop(_rels_path(part), None)
        types = self.xml("[Content_Types].xml")
        for override in list(types):
            if override.get("PartName") == f"/{part}":
                types.remove(override)
        for rels_path in [name for name in self.members if name.endswith(".rels")]:
            owner = _owner_of(rels_path)
            removed = [rid for rid, _type, target in self.relationships(owner) if target == part]
            if not removed:
                continue
            root = self.xml(rels_path)
            for rel in list(root):
                if rel.get("Id") in removed:
                    root.remove(rel)
            if owner in self.members and owner.endswith(".xml"):
                _remove_rid_users(self.xml(owner), set(removed))

    def remove_related(self, owner: str, rel_types: Iterable[str]) -> None:
        wanted = set(rel_types)
        for _rid, rel_type, target in self.relationships(owner):
            if rel_type in wanted:
                self.remove_part(target)

    # --- clean-up of a template -----------------------------------------------------------

    def drop_comments(self) -> None:
        """Review comments, threaded comments and their authors belong to the sample, not to a
        report."""
        for part in self.sheet_parts().values():
            self.remove_related(part, (REL_COMMENTS, REL_THREADED, REL_VML))
        self.remove_related("xl/workbook.xml", (REL_PERSON,))

    def drop_external_links(self) -> None:
        """Links to other people's files: point their formulas at this workbook instead."""
        self.remove_related("xl/workbook.xml", (REL_EXTERNAL,))
        for name in self.sheet_parts():
            sheet = self.sheet(name)
            for formula in sheet.root.iter(f"{M}f"):
                if formula.text and "[" in formula.text:
                    formula.text = without_external_links(formula.text)
        workbook = self.xml("xl/workbook.xml")
        for defined in workbook.iterfind("m:definedNames/m:definedName", NS):
            if defined.text and "[" in defined.text:
                defined.text = without_external_links(defined.text)

    def drop_pivot_tables(self) -> None:
        """A pivot table keeps its own copy of the sample data; the caller writes the values."""
        for part in self.sheet_parts().values():
            for _rid, rel_type, target in self.relationships(part):
                if rel_type == REL_PIVOT_TABLE:
                    self.remove_part(target)
        for _rid, rel_type, target in self.relationships("xl/workbook.xml"):
            if rel_type == REL_PIVOT_CACHE:
                for _r, inner_type, records in self.relationships(target):
                    if inner_type == REL_PIVOT_RECORDS:
                        self.remove_part(records)
                self.remove_part(target)

    def set_properties(self, title: str, author: str, when: datetime | None = None) -> None:
        """Document properties: the report's title and author, not the sample's."""
        part = "docProps/core.xml"
        if part not in self.members:
            return
        root = self.xml(part)
        stamp = (when or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
        values = {
            f"{{{NS['dc']}}}title": title,
            f"{{{NS['dc']}}}creator": author,
            f"{{{NS['cp']}}}lastModifiedBy": author,
            f"{{{NS['dcterms']}}}created": stamp,
            f"{{{NS['dcterms']}}}modified": stamp,
        }
        for tag, value in values.items():
            element = root.find(tag)
            if element is None:
                element = etree.SubElement(root, tag)
                if tag.startswith(f"{{{NS['dcterms']}}}"):
                    element.set("{http://www.w3.org/2001/XMLSchema-instance}type", "dcterms:W3CDTF")
            element.text = value

    def set_print_area(self, sheet_name: str, ref: str) -> None:
        workbook = self.xml("xl/workbook.xml")
        index = list(self.sheet_parts()).index(sheet_name)
        quoted = "'" + sheet_name.replace("'", "''") + "'"
        for defined in workbook.iterfind("m:definedNames/m:definedName", NS):
            if defined.get("name") == "_xlnm.Print_Area" and defined.get("localSheetId") == str(
                index
            ):
                defined.text = f"{quoted}!{ref}"

    def font_size(self, style: int) -> float:
        """The font size of a cell style (cellXfs index), in points."""
        if not hasattr(self, "_font_sizes"):
            styles = self.xml("xl/styles.xml")
            fonts = []
            for font in styles.iterfind("m:fonts/m:font", NS):
                size = font.find("m:sz", NS)
                fonts.append(float(size.get("val")) if size is not None else 11.0)
            self._font_sizes = [
                fonts[int(xf.get("fontId") or 0)] if fonts else 11.0
                for xf in styles.iterfind("m:cellXfs/m:xf", NS)
            ]
        sizes = self._font_sizes
        return sizes[style] if 0 <= style < len(sizes) else 11.0

    def wrapped_style(self, style: int) -> int:
        """A cell style like `style` that wraps its text (added to styles.xml once)."""
        cache = self.__dict__.setdefault("_wrapped", {})
        if style in cache:
            return cache[style]
        styles = self.xml("xl/styles.xml")
        xfs = styles.find("m:cellXfs", NS)
        items = xfs.findall("m:xf", NS)
        source = items[style] if 0 <= style < len(items) else items[0]
        alignment = source.find("m:alignment", NS)
        if alignment is not None and alignment.get("wrapText") in ("1", "true"):
            cache[style] = style
            return style
        clone = copy.deepcopy(source)
        alignment = clone.find("m:alignment", NS)
        if alignment is None:
            alignment = etree.Element(f"{M}alignment")
            protection = clone.find("m:protection", NS)
            if protection is not None:
                protection.addprevious(alignment)
            else:
                clone.append(alignment)
        alignment.set("wrapText", "1")
        clone.set("applyAlignment", "1")
        xfs.append(clone)
        xfs.set("count", str(len(items) + 1))
        cache[style] = len(items)
        return cache[style]

    def remove_pictures(self, sheet_name: str, from_row: int) -> None:
        """Remove pictures anchored at or below a row (0-based, as in the drawing), e.g. a
        signature pasted into the sample."""
        sheet_part = self.sheet_parts()[sheet_name]
        for _rid, rel_type, drawing in self.relationships(sheet_part):
            if not rel_type.endswith("/drawing"):
                continue
            root = self.xml(drawing)
            xdr = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
            blip = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
            embed = f"{{{NS['r']}}}embed"
            for anchor in list(root):
                start = anchor.find(f"{xdr}from/{xdr}row")
                if anchor.find(f"{xdr}pic") is None or start is None:
                    continue
                if int(start.text) >= from_row:
                    root.remove(anchor)
            used = {element.get(embed) for element in root.iter(blip)}
            rels_path = _rels_path(drawing)
            if rels_path not in self.members:
                continue
            rels = self.xml(rels_path)
            for rel in list(rels):
                if rel.get("Type", "").endswith("/image") and rel.get("Id") not in used:
                    target = _resolve(dirname(drawing), rel.get("Target"))
                    rels.remove(rel)
                    if not self._referenced(target):
                        self.members.pop(target, None)

    def replace_picture(
        self, sheet_name: str, data: bytes, extension: str, width: int, height: int
    ) -> bool:
        """Show another image in the sheet's first picture: fitted into the same box with its
        own proportions, anchored at the same top-left cell. False when the sheet has none."""
        xdr = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
        a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        embed = f"{{{NS['r']}}}embed"
        sheet_part = self.sheet_parts()[sheet_name]
        for _rid, rel_type, drawing in self.relationships(sheet_part):
            if not rel_type.endswith("/drawing"):
                continue
            root = self.xml(drawing)
            for anchor in list(root):
                pic = anchor.find(f"{xdr}pic")
                blip = pic.find(f".//{a}blip") if pic is not None else None
                size = pic.find(f"{xdr}spPr/{a}xfrm/{a}ext") if pic is not None else None
                if blip is None or size is None:
                    continue
                # The new image as its own part, so its content type matches its extension.
                stem = basename(drawing).rsplit(".", 1)[0]
                part = f"xl/media/{stem}_picture.{extension}"
                self.members[part] = data
                self._ensure_default_type(extension, f"image/{extension}")
                rels = self.xml(_rels_path(drawing))
                old = None
                for rel in rels:
                    if rel.get("Id") == blip.get(embed):
                        old = _resolve(dirname(drawing), rel.get("Target"))
                        rel.set("Target", f"../media/{basename(part)}")
                if old and old != part and not self._referenced(old):
                    self.members.pop(old, None)
                # Fit the box, keep the proportions; no crop of the old picture.
                box_cx, box_cy = int(size.get("cx")), int(size.get("cy"))
                scale = min(box_cx / width, box_cy / height)
                cx, cy = str(max(1, round(width * scale))), str(max(1, round(height * scale)))
                size.set("cx", cx)
                size.set("cy", cy)
                for crop in pic.iter(f"{a}srcRect"):
                    crop.getparent().remove(crop)
                if anchor.tag == f"{xdr}twoCellAnchor":
                    # One cell and a size: the box no longer depends on the rows below.
                    one = etree.Element(f"{xdr}oneCellAnchor")
                    one.append(anchor.find(f"{xdr}from"))
                    one.append(etree.Element(f"{xdr}ext", cx=cx, cy=cy))
                    one.append(pic)
                    client = anchor.find(f"{xdr}clientData")
                    one.append(client if client is not None else etree.Element(f"{xdr}clientData"))
                    root.replace(anchor, one)
                return True
        return False

    def _ensure_default_type(self, extension: str, content_type: str) -> None:
        types = self.xml("[Content_Types].xml")
        ct = f"{{{NS['ct']}}}"
        if any(
            (item.get("Extension") or "").lower() == extension
            for item in types.iter(f"{ct}Default")
        ):
            return
        types.insert(
            0, etree.Element(f"{ct}Default", Extension=extension, ContentType=content_type)
        )

    def _referenced(self, part: str) -> bool:
        for name in self.members:
            if name.endswith(".rels"):
                owner = _owner_of(name)
                if any(target == part for _i, _t, target in self.relationships(owner)):
                    return True
        return False

    def shared_strings(self) -> list[str]:
        part = "xl/sharedStrings.xml"
        if part not in self.members:
            return []
        return [
            "".join(text.text or "" for text in item.iter(f"{M}t"))
            for item in self.xml(part).iterfind("m:si", NS)
        ]

    # --- output ---------------------------------------------------------------------------

    def to_bytes(self) -> bytes:
        for sheet in self._sheets.values():
            sheet.finish()
        for part, root in self._xml.items():
            if part in self.members:
                self.members[part] = _serialise(root)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            written = set()
            for info in self.infos:
                if info.filename in self.members:
                    archive.writestr(info, self.members[info.filename], zipfile.ZIP_DEFLATED)
                    written.add(info.filename)
            for name in sorted(set(self.members) - written):  # parts added while editing
                archive.writestr(name, self.members[name], zipfile.ZIP_DEFLATED)
        return out.getvalue()


def _owner_of(rels_path: str) -> str:
    folder = dirname(dirname(rels_path))
    name = basename(rels_path)[: -len(".rels")]
    return join(folder, name) if folder else name


def _remove_rid_users(root, rids: set[str]) -> None:
    for element in list(root.iter()):
        if element.get(R_ID) in rids:
            parent = element.getparent()
            if parent is None:
                continue
            parent.remove(element)
            if (
                len(parent) == 0
                and parent.getparent() is not None
                and parent.tag
                in {
                    f"{M}externalReferences",
                    f"{M}pivotCaches",
                }
            ):
                parent.getparent().remove(parent)


# --- one sheet --------------------------------------------------------------------------------


@dataclass
class Row:
    """One row of a rebuilt block: a copy of template row `source` (styles, height and the
    merges inside that row) with `values` written into it (column letter -> value)."""

    source: int
    values: Mapping[str, object] = field(default_factory=dict)
    keep_values: bool = False
    height: float | None = None


@dataclass
class Copy:
    """Template rows `first`..`last` copied as they are, values and merges included."""

    first: int
    last: int


class SheetEditor:
    def __init__(self, package: XlsxPackage, name: str, part: str):
        self.package = package
        self.name = name
        self.part = part
        self.root = package.xml(part)
        self.data = self.root.find("m:sheetData", NS)
        self._strings: list[str] | None = None

    # --- reading ---------------------------------------------------------------------------

    def rows(self) -> dict[int, etree._Element]:
        return {int(row.get("r")): row for row in self.data.iterfind("m:row", NS)}

    def cell(self, ref: str, create: bool = False):
        column, number = _split(ref)
        row = self.rows().get(number)
        if row is None:
            if not create:
                return None
            row = self._insert_row(number)
        for index, cell in enumerate(row.iterfind("m:c", NS)):
            current, _ = _split(cell.get("r"))
            if current == column:
                return cell
            if current > column:
                if not create:
                    return None
                new = etree.Element(f"{M}c", r=f"{get_column_letter(column)}{number}")
                style = self._column_style(column)
                if style:
                    new.set("s", style)
                row.insert(index, new)
                return new
        if not create:
            return None
        new = etree.SubElement(row, f"{M}c", r=f"{get_column_letter(column)}{number}")
        style = self._column_style(column)
        if style:
            new.set("s", style)
        return new

    def text(self, ref: str) -> str | None:
        cell = self.cell(ref)
        if cell is None:
            return None
        kind = cell.get("t")
        if kind == "s":
            if self._strings is None:
                self._strings = self.package.shared_strings()
            return self._strings[int(cell.find("m:v", NS).text)]
        if kind == "inlineStr":
            return "".join(t.text or "" for t in cell.iter(f"{M}t"))
        value = cell.find("m:v", NS)
        return value.text if value is not None else None

    def merges(self) -> list[str]:
        container = self.root.find("m:mergeCells", NS)
        return [] if container is None else [m.get("ref") for m in container]

    def column_width(self, column: int) -> float:
        cols = self.root.find("m:cols", NS)
        if cols is not None:
            for col in cols:
                if int(col.get("min")) <= column <= int(col.get("max")) and col.get("width"):
                    return float(col.get("width"))
        fmt = self.root.find("m:sheetFormatPr", NS)
        if fmt is not None and fmt.get("defaultColWidth"):
            return float(fmt.get("defaultColWidth"))
        return 8.43

    def row_height(self, number: int) -> float:
        row = self.rows().get(number)
        if row is not None and row.get("ht"):
            return float(row.get("ht"))
        fmt = self.root.find("m:sheetFormatPr", NS)
        if fmt is not None and fmt.get("defaultRowHeight"):
            return float(fmt.get("defaultRowHeight"))
        return DEFAULT_ROW_HEIGHT

    # --- writing ---------------------------------------------------------------------------

    def set(self, ref: str, value: object) -> None:
        """Write a value (None clears it; the cell keeps its style)."""
        cell = self.cell(ref, create=True)
        for child in list(cell):
            cell.remove(child)
        cell.attrib.pop("t", None)
        if value is None:
            return
        if isinstance(value, Formula):
            etree.SubElement(cell, f"{M}f").text = value.text
        elif isinstance(value, bool):
            cell.set("t", "b")
            etree.SubElement(cell, f"{M}v").text = "1" if value else "0"
        elif isinstance(value, int | float) and not isinstance(value, bool):
            number = float(value)
            text = str(int(number)) if number.is_integer() else repr(number)
            etree.SubElement(cell, f"{M}v").text = text
        elif isinstance(value, datetime | date):
            raise TypeError("Write dates as text in these templates")
        else:
            cell.set("t", "inlineStr")
            inline = etree.SubElement(cell, f"{M}is")
            text = etree.SubElement(inline, f"{M}t")
            text.text = clean_text(str(value))
            text.set(XML_SPACE, "preserve")

    def wrap(self, ref: str) -> None:
        """Let the cell wrap its text (a copy of its style with wrapping on)."""
        cell = self.cell(ref, create=True)
        cell.set("s", str(self.package.wrapped_style(int(cell.get("s") or 0))))

    def set_row_height(self, number: int, height: float) -> None:
        row = self.rows().get(number)
        if row is None:
            row = self._insert_row(number)
        row.set("ht", _height_text(height))
        row.set("customHeight", "1")

    def fit_row(self, number: int, minimum: float | None = None) -> None:
        """Make the row tall enough for the wrapped text in it, estimated from the column
        widths and each cell's font size (Excel does not resize rows with a fixed height)."""
        row = self.rows().get(number)
        if row is None:
            return
        spans = self._merged_spans()
        base = self.package.font_size(0)
        height = 0.0
        for cell in row.iterfind("m:c", NS):
            text = self.text(cell.get("r"))
            if not text:
                continue
            column, _ = _split(cell.get("r"))
            first, last = spans.get((column, number), (column, column))
            width = sum(self.column_width(c) for c in range(first, last + 1))
            size = self.package.font_size(int(cell.get("s") or 0))
            lines = _wrapped_lines(text, width * base / size)
            height = max(height, lines * size * 1.3 + 4)
        height = max(minimum or 0.0, height)
        if height:
            self.set_row_height(number, min(height, 409.0))

    def add_merge(self, ref: str) -> None:
        container = self.root.find("m:mergeCells", NS)
        if container is None:
            container = etree.Element(f"{M}mergeCells")
            self.data.addnext(container)
        etree.SubElement(container, f"{M}mergeCell", ref=ref)

    def rebuild(self, first: int, last: int, items: list[Row | Copy]) -> list[int]:
        """Replace template rows first..last with `items`, starting at row `first`, and return
        the new row number of each item (a Copy returns its first row). Rows below `last` move
        up or down to follow; they must not hold formulas."""
        template = {number: row for number, row in self.rows().items() if first <= number <= last}
        merges = self.merges()
        inside = [m for m in merges if _rows_of(m)[0] >= first and _rows_of(m)[1] <= last]
        crossing = [m for m in merges if m not in inside and _overlaps(_rows_of(m), (first, last))]
        if crossing:
            raise ValueError(f"Merged cells cross the block: {crossing}")
        self._remove_merges(inside)
        for row in template.values():
            self.data.remove(row)

        new_rows: list[etree._Element] = []
        new_merges: list[str] = []
        starts: list[int] = []
        number = first
        for item in items:
            starts.append(number)
            if isinstance(item, Copy):
                for source in range(item.first, item.last + 1):
                    new_rows.append(_copy_row(template.get(source), source, number, keep=True))
                    number += 1
                offset = starts[-1] - item.first
                for ref in inside:
                    top, bottom = _rows_of(ref)
                    if item.first <= top and bottom <= item.last:
                        new_merges.append(_shift_ref(ref, offset))
            else:
                row = _copy_row(template.get(item.source), item.source, number, item.keep_values)
                if item.height is not None:
                    row.set("ht", _height_text(item.height))
                    row.set("customHeight", "1")
                new_rows.append(row)
                for ref in inside:
                    if _rows_of(ref) == (item.source, item.source):
                        new_merges.append(_shift_ref(ref, number - item.source))
                number += 1

        delta = number - (last + 1)
        if delta:
            self._shift_below(last, delta)
        anchor = None
        for existing in self.data.iterfind("m:row", NS):
            if int(existing.get("r")) > number - 1:
                anchor = existing
                break
        for row in new_rows:
            if anchor is None:
                self.data.append(row)
            else:
                anchor.addprevious(row)
        for ref in new_merges:
            self.add_merge(ref)
        for item, start in zip(items, starts, strict=True):
            if isinstance(item, Row):
                for column, value in item.values.items():
                    self.set(f"{column}{start}", value)
        return starts

    def last_row(self) -> int:
        numbers = [int(row.get("r")) for row in self.data.iterfind("m:row", NS)]
        return max(numbers, default=1)

    def finish(self) -> None:
        """Tidy up before saving: no stale dimension, merge count in step."""
        dimension = self.root.find("m:dimension", NS)
        if dimension is not None:
            self.root.remove(dimension)
        container = self.root.find("m:mergeCells", NS)
        if container is not None:
            if len(container) == 0:
                self.root.remove(container)
            else:
                container.set("count", str(len(container)))

    # --- internals ---------------------------------------------------------------------------

    def _column_style(self, column: int) -> str | None:
        cols = self.root.find("m:cols", NS)
        if cols is None:
            return None
        for col in cols:
            if int(col.get("min")) <= column <= int(col.get("max")):
                return col.get("style")
        return None

    def _insert_row(self, number: int):
        row = etree.Element(f"{M}row", r=str(number))
        for existing in self.data.iterfind("m:row", NS):
            if int(existing.get("r")) > number:
                existing.addprevious(row)
                return row
        self.data.append(row)
        return row

    def _merged_spans(self) -> dict[tuple[int, int], tuple[int, int]]:
        spans = {}
        for ref in self.merges():
            min_col, min_row, max_col, _max_row = range_boundaries(ref)
            spans[(min_col, min_row)] = (min_col, max_col)
        return spans

    def _remove_merges(self, refs: Iterable[str]) -> None:
        container = self.root.find("m:mergeCells", NS)
        if container is None:
            return
        drop = set(refs)
        for merge in list(container):
            if merge.get("ref") in drop:
                container.remove(merge)

    def _shift_below(self, last: int, delta: int) -> None:
        moving = [row for row in self.data.iterfind("m:row", NS) if int(row.get("r")) > last]
        for row in moving:
            if row.find("m:c/m:f", NS) is not None:
                raise ValueError(f"Row {row.get('r')} below the block holds formulas")
        for row in moving:
            _renumber(row, int(row.get("r")) + delta)
        container = self.root.find("m:mergeCells", NS)
        if container is not None:
            for merge in container:
                if _rows_of(merge.get("ref"))[0] > last:
                    merge.set("ref", _shift_ref(merge.get("ref"), delta))


def _rows_of(ref: str) -> tuple[int, int]:
    _min_col, min_row, _max_col, max_row = range_boundaries(ref)
    return min_row, max_row


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def _shift_ref(ref: str, delta: int) -> str:
    def move(match: re.Match) -> str:
        return f"{match.group(1)}{int(match.group(2)) + delta}"

    return re.sub(r"([A-Z]+)(\d+)", move, ref)


def _renumber(row, number: int) -> None:
    row.set("r", str(number))
    for cell in row.iterfind("m:c", NS):
        column, _ = _split(cell.get("r"))
        cell.set("r", f"{get_column_letter(column)}{number}")


def _copy_row(source, source_number: int, number: int, keep: bool):
    if source is None:
        return etree.Element(f"{M}row", r=str(number))
    row = copy.deepcopy(source)
    _renumber(row, number)
    for cell in row.iterfind("m:c", NS):
        formula = cell.find("m:f", NS)
        shared = formula is not None and formula.get("t") == "shared"
        if keep and not shared:
            continue
        for child in list(cell):
            cell.remove(child)
        cell.attrib.pop("t", None)
    return row


def _height_text(height: float) -> str:
    return f"{height:.2f}".rstrip("0").rstrip(".")


def _wrapped_lines(text: str, width: float) -> int:
    """Roughly how many lines Excel wraps `text` into in a column `width` characters wide."""
    usable = max(width * 1.1 - 1, 4)
    lines = 0
    for paragraph in text.split("\n"):
        lines += max(1, math.ceil(len(paragraph) / usable))
    return lines


def edit_package(data: bytes, edit: Callable[[XlsxPackage], None]) -> bytes:
    package = XlsxPackage(data)
    edit(package)
    return package.to_bytes()
