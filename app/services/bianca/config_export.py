"""Readable personnel-parameter export using the application's Excel engine."""

import io
import math

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins


def personnel(row) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Personnel levels"
    ws.sheet_view.showGridLines = False
    ws.merge_cells("A1:H1")
    ws["A1"] = "BIA Configuration — Personnel Levels"
    ws["A1"].font = Font(name="Calibri", size=18, bold=True, color="B0170F")
    ws.row_dimensions[1].height = 36
    ws.merge_cells("A2:H2")
    ws["A2"] = f"{row.code} · {row.name} · {row.status.title()} · Revision {row.revision}"
    ws["A2"].font = Font(name="Calibri", size=11, color="595959")
    ws["A2"].alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[2].height = max(28, math.ceil(len(ws["A2"].value) / 140) * 16)
    ws.merge_cells("A3:H3")
    ws["A3"] = "U levels classify personnel. They are separate from D-1 / D-2 organization levels."
    ws["A3"].alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[3].height = 30
    headers = [
        "Order",
        "Category ID",
        "Category name",
        "First U level",
        "Last U level",
        "U range",
        "Status",
        "Note required",
    ]
    ws.append([])
    for col, label in enumerate(headers, 1):
        cell = ws.cell(5, col, label)
        cell.fill = PatternFill("solid", fgColor="B0170F")
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[5].height = 32
    for index, grade in enumerate(row.payload["staff_grades"], 1):
        lo, hi = grade["min_level"], grade["max_level"]
        values = [
            index,
            grade["code"],
            grade["label"],
            lo,
            hi,
            f"U{lo}–U{hi}" if lo is not None else "Not specified",
            "Active" if grade["active"] else "Inactive",
            "When headcount > 0" if grade["requires_note"] else "No",
        ]
        for col, value in enumerate(values, 1):
            cell = ws.cell(index + 5, col, value)
            # User-supplied names/codes are text, never Excel formulas.
            if isinstance(value, str):
                cell.data_type = "s"
            cell.font = Font(name="Calibri", size=11, color="222222")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            cell.fill = PatternFill("solid", fgColor="FFF1F0" if index % 2 else "FFFFFF")
        lines = max(
            sum(max(1, math.ceil(len(line) / width)) for line in str(value or "").split("\n"))
            for value, width in zip(values, [7, 25, 29, 12, 12, 17, 11, 22], strict=True)
        )
        ws.row_dimensions[index + 5].height = max(36, lines * 16)
    for index, width in enumerate([9, 28, 32, 14, 14, 19, 13, 25], 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.freeze_panes = "D6"
    ws.auto_filter.ref = f"A5:H{ws.max_row}"
    ws.print_title_rows = "1:5"
    ws.print_area = f"A1:H{ws.max_row}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.page_margins = PageMargins(left=0.3, right=0.3, top=0.5, bottom=0.5)
    ws.oddFooter.center.text = "Page &P of &N"
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()
