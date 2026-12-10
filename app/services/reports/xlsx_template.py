"""Fill an .xlsx template at the XML level, keeping everything openpyxl would drop.

openpyxl loses charts, form controls and some drawings when it saves a workbook, so the
template is edited in place instead: input cells get new values, every formula cell gets a
fresh cached value from `formula_engine`, and chart caches follow. Excel shows those cached
values straight away (also in Protected View) and recalculates on open as well.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from functools import cached_property
from posixpath import join, normpath
from typing import cast

import openpyxl
from lxml import etree
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_from_string,
    get_column_letter,
)

from .formula_engine import CellKey, ExcelError, Workbook, normalise_ref
from .xlsx_styled import StyledSheet, add_styled_sheet

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "x": "urn:schemas-microsoft-com:office:excel",
    "x14": "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main",
}
M = f"{{{NS['m']}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
EXCEL_EPOCH = date(1899, 12, 30)
MAX_CELL_TEXT = 32_767
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_CHART_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
_CALC_CHAIN_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/calcChain"


def clean_text(value: str) -> str:
    return _ILLEGAL_XML.sub("", value)[:MAX_CELL_TEXT]


class XlsxTemplate:
    """A workbook template loaded once and filled many times."""

    def __init__(self, data: bytes):
        self.data = data
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.members = {info.filename: archive.read(info) for info in archive.infolist()}
            self.infos = archive.infolist()
        self.sheet_parts = self._sheet_parts()
        self.names: dict[tuple[str | None, str], str] = {}
        self.values, self.formulas = self._read_cells()

    @classmethod
    def from_path(cls, path) -> XlsxTemplate:
        with open(path, "rb") as handle:
            return cls(handle.read())

    # --- reading -------------------------------------------------------------------------

    def _sheet_parts(self) -> dict[str, str]:
        workbook = etree.fromstring(self.members["xl/workbook.xml"])
        rels = _relationships(self.members["xl/_rels/workbook.xml.rels"], "xl")
        parts = {}
        for sheet in workbook.iterfind("m:sheets/m:sheet", NS):
            parts[sheet.get("name")] = rels[sheet.get(f"{{{NS['r']}}}id")]
        return parts

    def _read_cells(self) -> tuple[dict[CellKey, object], dict[CellKey, str]]:
        book = openpyxl.load_workbook(io.BytesIO(self.data), data_only=False)
        values: dict[CellKey, object] = {}
        formulas: dict[CellKey, str] = {}
        # The defined names formulas use (the workbook's, then each sheet's own).
        for name, defined in book.defined_names.items():
            if defined.attr_text:
                self.names[(None, name.upper())] = defined.attr_text
        for sheet in book.worksheets:
            for name, defined in sheet.defined_names.items():
                if defined.attr_text:
                    self.names[(sheet.title, name.upper())] = defined.attr_text
            for row in sheet.iter_rows():
                for cell in row:
                    value = cell.value
                    if value is None:
                        continue
                    key = (sheet.title, cell.coordinate)
                    if isinstance(value, str) and value.startswith("="):
                        formulas[key] = value[1:]
                    elif hasattr(value, "text"):  # ArrayFormula and similar
                        formulas[key] = str(value.text).lstrip("=")
                    else:
                        values[key] = value
        return values, formulas

    @cached_property
    def chart_parts(self) -> list[str]:
        parts = []
        for name in self.members:
            if name.startswith("xl/drawings/_rels/") and name.endswith(".rels"):
                base = "xl/drawings"
                for target, rel_type in _relationship_targets(self.members[name], base):
                    if rel_type == _CHART_REL:
                        parts.append(target)
        return sorted(set(parts))

    # --- filling -------------------------------------------------------------------------

    def fill(
        self,
        inputs: Mapping[CellKey, object],
        extra_sheets: Mapping[str, list[list[object]]] | None = None,
        styled_sheets: Sequence[StyledSheet] = (),
        lenient: bool = False,
        formulas: Mapping[CellKey, str] | None = None,
        data_sheets: Mapping[str, list[list[object]]] | None = None,
        finish: Callable[[dict[str, bytes]], None] | None = None,
    ) -> bytes:
        """Return a copy of the workbook with `inputs` written and all formulas re-cached.

        A value of None clears the cell (its style stays). Writing to a formula cell
        replaces the formula with the value. `extra_sheets` appends plain sheets after the
        template's (name -> rows of values), for data the template has no cell for;
        `styled_sheets` adds designed sheets, each in front of the sheet it names. With
        `lenient`, a formula the evaluator can't work out keeps the value it had (Excel works it
        out on open) instead of failing the whole file.

        `formulas` replaces (or adds) formulas: sheet cell -> formula text without "=".
        `data_sheets` are plain sheets (numbers stay numbers) that the formulas may read: they
        are appended after the template's sheets and evaluated with it. `finish` gets the
        package parts last, after every sheet is added, to change them in place (validations,
        protection, sheet states).
        """
        inputs = {(sheet, normalise_ref(ref)): value for (sheet, ref), value in inputs.items()}
        overrides = {
            (sheet, normalise_ref(ref)): text.lstrip("=")
            for (sheet, ref), text in (formulas or {}).items()
        }
        for sheet, _ref in [*inputs, *overrides]:
            if sheet not in self.sheet_parts:
                raise KeyError(f"Unknown sheet {sheet!r}")

        values = dict(self.values)
        all_formulas = dict(self.formulas)
        for key, value in inputs.items():
            all_formulas.pop(key, None)
            if value is None:
                values.pop(key, None)
            else:
                values[key] = _engine_value(value)
        for key, text in overrides.items():
            values.pop(key, None)
            all_formulas[key] = text
        for name, rows in (data_sheets or {}).items():
            for number, row_values in enumerate(rows, start=1):
                for index, value in enumerate(row_values, start=1):
                    if value is not None and value != "":
                        key = (name, f"{get_column_letter(index)}{number}")
                        values[key] = _engine_value(value)
        results = Workbook(values, all_formulas, self.names).evaluate_all(skip_unsupported=lenient)

        members = dict(self.members)
        by_sheet: dict[str, dict[str, tuple[str, object]]] = {}
        for (sheet, ref), value in inputs.items():
            by_sheet.setdefault(sheet, {})[ref] = ("value", value)
        for (sheet, ref), value in results.items():
            if sheet not in self.sheet_parts:
                continue  # a data sheet's own formulas (it has none)
            if (sheet, ref) in overrides:
                by_sheet.setdefault(sheet, {})[ref] = ("formula", (overrides[(sheet, ref)], value))
            else:
                by_sheet.setdefault(sheet, {})[ref] = ("cached", value)
        for sheet, cells in by_sheet.items():
            part = self.sheet_parts[sheet]
            members[part] = _write_sheet(members[part], cells)

        lookup = {**values, **results}
        for part in self.chart_parts:
            members[part] = _refresh_chart(members[part], lookup)
        self._sync_checkboxes(members, lookup)
        _drop_calc_chain(members)
        members["xl/workbook.xml"] = _full_calc_on_load(members["xl/workbook.xml"])
        added = _add_sheets(members, {**(extra_sheets or {}), **(data_sheets or {})})
        for styled in styled_sheets:
            added.append(add_styled_sheet(members, styled, clean_text))
        if finish is not None:
            finish(members)

        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for info in self.infos:
                if info.filename in members:
                    archive.writestr(info, members[info.filename], zipfile.ZIP_DEFLATED)
            for name in added:
                archive.writestr(name, members[name], zipfile.ZIP_DEFLATED)
        return out.getvalue()

    def _sync_checkboxes(self, members: dict[str, bytes], lookup: Mapping[CellKey, object]):
        """Form-control checkboxes keep their own checked state; match it to the linked cell."""
        for name in list(members):
            if name.startswith("xl/ctrlProps/") and name.endswith(".xml"):
                root = etree.fromstring(members[name])
                link = root.get("fmlaLink")
                state = _linked_bool(link, lookup)
                if state is None:
                    continue
                if state:
                    root.set("checked", "Checked")
                elif "checked" in root.attrib:
                    del root.attrib["checked"]
                members[name] = _serialise(root)
            elif name.startswith("xl/drawings/") and name.endswith(".vml"):
                members[name] = _sync_vml(members[name], lookup)


# --- helpers ---------------------------------------------------------------------------------

_WORKSHEET_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
_WORKSHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"


def _add_sheets(members: dict[str, bytes], sheets: Mapping[str, list[list[object]]]) -> list[str]:
    """Append plain worksheets (inline text, two wide columns) to the workbook; returns the new
    part names."""
    added: list[str] = []
    if not sheets:
        return added
    workbook = etree.fromstring(members["xl/workbook.xml"])
    rels = etree.fromstring(members["xl/_rels/workbook.xml.rels"])
    types = etree.fromstring(members["[Content_Types].xml"])
    sheets_el = workbook.find("m:sheets", NS)
    next_id = max(int(sheet.get("sheetId")) for sheet in sheets_el) + 1
    rel_ids = {rel.get("Id") for rel in rels}
    number = 1
    for name, rows in sheets.items():
        while f"xl/worksheets/sheet{number}.xml" in members:
            number += 1
        part = f"xl/worksheets/sheet{number}.xml"
        rel_id = f"rIdExtra{number}"
        while rel_id in rel_ids:
            rel_id += "x"
        rel_ids.add(rel_id)
        members[part] = _plain_sheet(rows)
        added.append(part)
        etree.SubElement(
            sheets_el,
            f"{M}sheet",
            {"name": name[:31], "sheetId": str(next_id), f"{{{NS['r']}}}id": rel_id},
        )
        next_id += 1
        etree.SubElement(
            rels,
            f"{{{NS['rel']}}}Relationship",
            {"Id": rel_id, "Type": _WORKSHEET_REL, "Target": f"worksheets/sheet{number}.xml"},
        )
        etree.SubElement(
            types, f"{{{_CT}}}Override", {"PartName": f"/{part}", "ContentType": _WORKSHEET_TYPE}
        )
    members["xl/workbook.xml"] = _serialise(workbook)
    members["xl/_rels/workbook.xml.rels"] = _serialise(rels)
    members["[Content_Types].xml"] = _serialise(types)
    return added


def _plain_sheet(rows: list[list[object]]) -> bytes:
    root = etree.Element(f"{M}worksheet", nsmap={None: NS["m"]})
    cols = etree.SubElement(root, f"{M}cols")
    for index, width in enumerate((34, 110), start=1):
        etree.SubElement(
            cols,
            f"{M}col",
            {"min": str(index), "max": str(index), "width": str(width), "customWidth": "1"},
        )
    data = etree.SubElement(root, f"{M}sheetData")
    for number, values in enumerate(rows, start=1):
        row = etree.SubElement(data, f"{M}row", {"r": str(number)})
        for index, value in enumerate(values, start=1):
            if value is None or value == "":
                continue
            ref = f"{get_column_letter(index)}{number}"
            cell = etree.SubElement(row, f"{M}c", {"r": ref})
            _set_value(cell, value)
    return _serialise(root)


def _relationships(data: bytes, base: str) -> dict[str, str]:
    root = etree.fromstring(data)
    result = {}
    for rel in root.iterfind("rel:Relationship", NS):
        result[rel.get("Id")] = _resolve(base, rel.get("Target"))
    return result


def _relationship_targets(data: bytes, base: str) -> list[tuple[str, str]]:
    root = etree.fromstring(data)
    return [
        (_resolve(base, rel.get("Target")), rel.get("Type"))
        for rel in root.iterfind("rel:Relationship", NS)
    ]


def _resolve(base: str, target: str) -> str:
    if target.startswith("/"):
        return target[1:]
    return normpath(join(base, target))


def _serialise(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _engine_value(value: object) -> object:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        return clean_text(value)
    return value


def _linked_bool(link: str | None, lookup: Mapping[CellKey, object]) -> bool | None:
    if not link or "!" not in link:
        return None
    sheet, ref = link.rsplit("!", 1)
    sheet = sheet.strip("'").replace("''", "'")
    value = lookup.get((sheet, normalise_ref(ref)))
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.upper() in {"TRUE", "FALSE"}:
        return value.upper() == "TRUE"
    return None


def _sync_vml(data: bytes, lookup: Mapping[CellKey, object]) -> bytes:
    text = data.decode("utf-8", errors="replace")

    def update(match: re.Match) -> str:
        block = match.group(0)
        link = re.search(r"<x:FmlaLink>(.*?)</x:FmlaLink>", block)
        state = _linked_bool(link.group(1) if link else None, lookup)
        if state is None:
            return block
        block = re.sub(r"\s*<x:Checked>.*?</x:Checked>", "", block)
        if state:
            block = block.replace("</x:ClientData>", "<x:Checked>1</x:Checked></x:ClientData>")
        return block

    text = re.sub(
        r'<x:ClientData ObjectType="Checkbox">.*?</x:ClientData>', update, text, flags=re.S
    )
    return text.encode("utf-8")


def _drop_calc_chain(members: dict[str, bytes]) -> None:
    """Excel rebuilds the calculation chain; a stale one can trigger a repair prompt."""
    members.pop("xl/calcChain.xml", None)
    rels = etree.fromstring(members["xl/_rels/workbook.xml.rels"])
    for rel in list(rels):
        if rel.get("Type") == _CALC_CHAIN_REL:
            rels.remove(rel)
    members["xl/_rels/workbook.xml.rels"] = _serialise(rels)
    types = etree.fromstring(members["[Content_Types].xml"])
    for override in list(types):
        if override.get("PartName") == "/xl/calcChain.xml":
            types.remove(override)
    members["[Content_Types].xml"] = _serialise(types)


def _full_calc_on_load(data: bytes) -> bytes:
    root = etree.fromstring(data)
    calc = root.find("m:calcPr", NS)
    if calc is None:
        calc = etree.SubElement(root, f"{M}calcPr")
    calc.set("fullCalcOnLoad", "1")
    return _serialise(root)


def _column(ref: str) -> int:
    letters, _row = coordinate_from_string(ref)
    return column_index_from_string(letters)


def _row_number(ref: str) -> int:
    return coordinate_from_string(ref)[1]


def _write_sheet(data: bytes, cells: Mapping[str, tuple[str, object]]) -> bytes:
    root = etree.fromstring(data)
    sheet_data = root.find("m:sheetData", NS)
    rows = {int(row.get("r")): row for row in sheet_data.iterfind("m:row", NS)}
    for ref, (mode, value) in cells.items():
        row_no = _row_number(ref)
        row = rows.get(row_no)
        if row is None:
            row = _insert_row(sheet_data, row_no)
            rows[row_no] = row
        cell = _find_or_insert_cell(row, ref)
        if mode == "value":
            _set_value(cell, value)
        elif mode == "formula":
            text, cached = cast(tuple[str, object], value)
            _clear(cell, keep_formula=False)
            etree.SubElement(cell, f"{M}f").text = text
            _set_cached(cell, cached)
        else:
            _set_cached(cell, value)
    return _serialise(root)


def _insert_row(sheet_data, number: int):
    row = etree.Element(f"{M}row", r=str(number))
    for index, existing in enumerate(sheet_data.iterfind("m:row", NS)):
        if int(existing.get("r")) > number:
            sheet_data.insert(index, row)
            return row
    sheet_data.append(row)
    return row


def _find_or_insert_cell(row, ref: str):
    column = _column(ref)
    for index, cell in enumerate(row.iterfind("m:c", NS)):
        current = _column(cell.get("r"))
        if current == column:
            return cell
        if current > column:
            new = etree.Element(f"{M}c", r=ref)
            row.insert(index, new)
            return new
    new = etree.SubElement(row, f"{M}c", r=ref)
    return new


def _clear(cell, keep_formula: bool) -> None:
    for child in list(cell):
        if keep_formula and child.tag == f"{M}f":
            continue
        cell.remove(child)
    if "t" in cell.attrib:
        del cell.attrib["t"]


def _set_value(cell, value: object) -> None:
    _clear(cell, keep_formula=False)
    if value is None:
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        etree.SubElement(cell, f"{M}v").text = "1" if value else "0"
    elif isinstance(value, datetime | date):
        day = value.date() if isinstance(value, datetime) else value
        etree.SubElement(cell, f"{M}v").text = str((day - EXCEL_EPOCH).days)
    elif isinstance(value, int | float):
        etree.SubElement(cell, f"{M}v").text = _number_text(value)
    else:
        cell.set("t", "inlineStr")
        inline = etree.SubElement(cell, f"{M}is")
        text = etree.SubElement(inline, f"{M}t")
        text.text = clean_text(str(value))
        text.set(XML_SPACE, "preserve")


def _set_cached(cell, value: object) -> None:
    _clear(cell, keep_formula=True)
    if value is None:
        value = 0.0
    v = etree.SubElement(cell, f"{M}v")
    if isinstance(value, ExcelError):
        cell.set("t", "e")
        v.text = value.code
    elif isinstance(value, bool):
        cell.set("t", "b")
        v.text = "1" if value else "0"
    elif isinstance(value, int | float):
        v.text = _number_text(value)
    elif isinstance(value, datetime | date):
        day = value.date() if isinstance(value, datetime) else value
        v.text = str((day - EXCEL_EPOCH).days)
    else:
        cell.set("t", "str")
        v.text = clean_text(str(value))


def _number_text(value: float) -> str:
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def _refresh_chart(data: bytes, lookup: Mapping[CellKey, object]) -> bytes:
    root = etree.fromstring(data)
    changed = False
    for ref in root.iter(f"{{{NS['c']}}}numRef"):
        formula = ref.find("c:f", NS)
        cache = ref.find("c:numCache", NS)
        if formula is None or cache is None or "!" not in (formula.text or ""):
            continue
        keys = _range_keys(formula.text)
        if keys is None:
            continue
        for point in cache.iterfind("c:pt", NS):
            index = int(point.get("idx"))
            if index >= len(keys):
                continue
            value = lookup.get(keys[index])
            number = value if isinstance(value, int | float) and not isinstance(value, bool) else 0
            point.find("c:v", NS).text = _number_text(number)
            changed = True
    return _serialise(root) if changed else data


def _range_keys(text: str) -> list[CellKey] | None:
    sheet, ref = text.rsplit("!", 1)
    sheet = sheet.strip("'").replace("''", "'")
    ref = ref.replace("$", "")
    if ":" not in ref:
        return [(sheet, ref)]
    first, last = ref.split(":")
    c1, r1 = _column(first), _row_number(first)
    c2, r2 = _column(last), _row_number(last)
    return [
        (sheet, f"{get_column_letter(c)}{r}") for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)
    ]
