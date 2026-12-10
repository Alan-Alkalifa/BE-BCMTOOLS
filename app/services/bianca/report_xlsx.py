"""The BIA as an Excel report (MoM 9 Dec): data to calculate with, next to the workbook export.

The BIA workbook (export.py, "Excel legacy") keeps the template's layout for filling in and
uploading back. This one is for reading and working with the figures: one flat table a subject,
real numbers (IDR, hours, percentages), formulas for what is worked out, and a Summary with key
figures and charts.

- Summary: the BIA, six key figures and three charts.
- Functions: one row a function, Part 1 to 4 side by side (grey columns are formulas).
- Impact: one row a function and period, loss and scores (for a PivotTable or a chart).
- IT Dependencies: one row a system, with "RTO over MTD" when it comes back later than the
  function can wait.
- Non-IT Dependencies: one row an upstream or downstream, its party a Group, External or NA.
- Lists: the MTD and period values the formulas look up, the alerts, and the charts' figures.

Every formula's result is written into the file (reports/formula_engine.py), so the figures
show also where nothing recalculates (Protected View, a preview, a phone).
"""

from __future__ import annotations

import re
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO

from lxml import etree
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.data_source import AxDataSource, StrRef
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.text import RichText, Text
from openpyxl.chart.title import Title
from openpyxl.drawing.line import LineProperties
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.text import (
    CharacterProperties,
    Paragraph,
    ParagraphProperties,
    RegularTextRun,
)
from openpyxl.drawing.text import Font as DrawingFont
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table, TableStyleInfo
from sqlalchemy import func

from ...extensions import db
from ...models import BiancaAssessment, BiancaFunction
from ..reports.xlsx_template import XlsxTemplate
from ..scca.workdays import local, now_utc
from . import calculator as calc
from . import config, export, lookups, period, renewal

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
NS_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
M = f"{{{NS_MAIN}}}"

RED, DARK, MUTED, LIGHT, LINE = "B91C1C", "1F2937", "6B7280", "F3F4F6", "E5E7EB"
FONT = "Arial"
THIN = Side(style="thin", color=LINE)
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
GREY = PatternFill("solid", fgColor=LIGHT)
STATUS = {"draft": "Draft", "in_approval": "In approval", "final": "Final"}
FIRST = 5  # every table: title (1), note (2), header (4), data from 5
LISTS, FUNCTIONS, IMPACT, IT, NON_IT = (
    "Lists",
    "Functions",
    "Impact",
    "IT Dependencies",
    "Non-IT Dependencies",
)
_PERIOD = re.compile(r"^\s*(?:(\d+(?:[.,]\d+)?)\s*hours?|day\s*(\d+)|week\s*(\d+))\s*$", re.I)


def _put(ws, row: int, column: int, value, *, formula: bool = False):
    """A cell. What users typed stays text even when it starts with "=" (it isn't a formula)."""
    cell = ws.cell(row, column, value)
    if not formula and isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"
    return cell


def _font(**kwargs) -> Font:
    return Font(name=FONT, **{"size": 10, **kwargs})


def _q(sheet: str) -> str:
    return f"'{sheet}'!" if " " in sheet else f"{sheet}!"


def _period_hours(label: str, cfg) -> float | None:
    """'4 hours' -> 4, 'Day 2' -> 2 days, 'Week 1' -> 1 week (the configuration's day)."""
    match = _PERIOD.match(label or "")
    if match is None:
        return None
    hours, days, weeks = match.groups()
    if hours:
        return float(hours.replace(",", "."))
    if days:
        return int(days) * cfg.HOURS_PER_DAY
    return int(weeks) * cfg.HOURS_PER_DAY * cfg.DAYS_PER_WEEK


def _percent(value: str | None) -> float | str | None:
    """'50%' -> 0.5; NA, SLA and the like stay as they are."""
    text = (value or "").strip()
    if text.endswith("%"):
        try:
            return float(text[:-1].replace(",", ".")) / 100
        except ValueError:
            return text
    return text or None


def _number(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal | int | float):
        return float(value)
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def _group_names() -> set[str]:
    paths = lookups.organization_paths()
    return {
        (name or "").strip().casefold()
        for name in db.session.scalars(db.select(func.distinct(paths.c.org_group)))
        if (name or "").strip()
    }


def _header(ws, headers: list[str], widths: list[int]) -> None:
    for column, text in enumerate(headers, start=1):
        cell = ws.cell(4, column, text)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=RED)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = BOX
    ws.row_dimensions[4].height = 30
    for column, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(column)].width = width


def _title(ws, title: str, note: str) -> None:
    ws["A1"] = title
    ws["A1"].font = _font(size=14, bold=True, color=DARK)
    ws["A2"] = note
    ws["A2"].font = _font(size=9, color=MUTED)
    ws.sheet_view.showGridLines = False


def _table(
    ws, name: str, last_row: int, columns: int, *, grey: tuple[int, ...] = (), freeze: bool = True
) -> None:
    """The rows as an Excel table (filter, sort, PivotTable), with the house font."""
    last_row = max(last_row, FIRST)  # a table needs a row, even an empty one
    ref = f"A4:{get_column_letter(columns)}{last_row}"
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=True)
    ws.add_table(table)
    for row in ws.iter_rows(min_row=FIRST, max_row=last_row, max_col=columns):
        for cell in row:
            cell.font = _font(color="374151" if cell.column in grey else DARK)
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=bool(cell.alignment and cell.alignment.wrap_text),
                horizontal="center" if cell.column == 1 else None,
            )
            if cell.column in grey:
                cell.fill = GREY
    if freeze:
        ws.freeze_panes = ws.cell(FIRST, 3)


def _last(rows: int) -> int:
    return max(FIRST + rows - 1, FIRST)


def _lists(wb: Workbook, cfg) -> dict[str, str]:
    """The values the formulas look up; returns the ranges they use."""
    ws = wb.create_sheet(LISTS)
    _title(ws, "Lists", "The values the formulas look up, from the BIA configuration. Don't edit.")
    _header(ws, ["MTD", "Hours", "Category"], [14, 10, 20])
    mtds = list(cfg.EXPECTED_MTD)
    for r, value in enumerate(mtds, start=FIRST):
        _put(ws, r, 1, value)
        ws.cell(r, 2, calc.mtd_hours(value, cfg))
        ws.cell(r, 3, cfg.BF_CATEGORY_BY_MTD.get(value))
    mtd_last = _last(len(mtds))
    _table(ws, "tblMTD", mtd_last, 3, freeze=False)
    for column, text in zip("EFG", ("Period", "Hours", "Order"), strict=True):
        cell = ws[f"{column}4"]
        cell.value = text
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=RED)
        cell.border = BOX
    periods = list(cfg.PERIODS)
    for r, label in enumerate(periods, start=FIRST):
        ws.cell(r, 5, label)
        ws.cell(r, 6, _period_hours(label, cfg))
        ws.cell(r, 7, r - FIRST + 1)
    period_last = _last(len(periods))
    table = Table(displayName="tblPeriods", ref=f"E4:G{period_last}")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=True)
    ws.add_table(table)
    for column, width in zip("EFGHIJ", (12, 10, 8, 3, 18, 16), strict=True):
        ws.column_dimensions[column].width = width
    ws["I4"], ws["J4"] = "Loss alert (IDR)", cfg.LOSS_ALERT_IDR
    ws["J4"].number_format = "#,##0"
    # A note in the sheet, not a cell comment (a comment's VML drawing can need a repair).
    ws["I6"] = "Losses above the alert show red (Part 1)."
    ws["I6"].font = _font(size=9, color=MUTED)
    ws["I5"], ws["J5"] = "Score alert", cfg.SCORE_ALERT
    for cell in ("I4", "I5"):
        ws[cell].font = _font(bold=True)
    # Names for the conditional formats: a rule may not point at another sheet directly
    # (Excel repairs the file and drops the rule), but it may use a defined name.
    for name, ref in (("LossAlert", "Lists!$J$4"), ("ScoreAlert", "Lists!$J$5")):
        ws.parent.defined_names[name] = DefinedName(name, attr_text=ref)
    return {
        "mtd": f"Lists!$A${FIRST}:$A${mtd_last}",
        "mtd_hours": f"Lists!$B${FIRST}:$B${mtd_last}",
        "mtd_category": f"Lists!$C${FIRST}:$C${mtd_last}",
        "period": f"Lists!$E${FIRST}:$E${period_last}",
        "period_hours": f"Lists!$F${FIRST}:$F${period_last}",
        "period_order": f"Lists!$G${FIRST}:$G${period_last}",
    }


def build(bia: BiancaAssessment, numbers: list[int] | None = None) -> bytes:
    """The report of `bia`: all its functions, or those numbered in `numbers` (1-based)."""
    functions: list[BiancaFunction] = export.pick_functions(bia, numbers)
    cfg = config.load(bia)
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    ranges = _lists(wb, cfg)
    sheets = {name: wb.create_sheet(name) for name in (FUNCTIONS, IMPACT, IT, NON_IT)}
    wb.move_sheet(LISTS, offset=len(wb.sheetnames))

    periods = list(cfg.PERIODS)
    it_rows = [(n, dep) for n, fn in enumerate(functions, 1) for dep in fn.it_dependencies]
    groups = _group_names()
    party_rows = []
    for n, fn in enumerate(functions, 1):
        for dep in fn.dependencies:
            for side, label in (("up", "Upstream"), ("down", "Downstream")):
                name = (getattr(dep, f"{side}_name") or "").strip()
                if name:
                    party_rows.append((n, label, dep, side, name))
    last = {
        FUNCTIONS: _last(len(functions)),
        IMPACT: _last(len(functions) * len(periods)),
        IT: _last(len(it_rows)),
        NON_IT: _last(len(party_rows)),
    }

    def col(sheet: str, letter: str) -> str:
        return f"{_q(sheet)}${letter}${FIRST}:${letter}${last[sheet]}"

    # --- Functions ---
    fs = sheets[FUNCTIONS]
    _title(
        fs,
        "Business functions",
        "One row a function: Part 1, 2a, 2b, 3 and 4 side by side."
        " Grey columns are worked out from the other sheets.",
    )
    headers = [
        "No", "Business function", "Description", "Frequency", "Suggested MTD", "Expected MTD",
        "MTD (hours)", "Category", "Max cumulative loss (IDR)", "Max regulatory score",
        "Max customer score", "IT systems", "IT systems over MTD", "Upstreams", "Downstreams",
        "External parties", "Planned capacity", "Total staff", "Staff required", "Seats now",
        "Seats required", "Recovery level", "Alternate site", "Vital records",
    ]  # fmt: skip
    _header(fs, headers, [5, 26, 36, 10, 11, 11, 9, 17, 18, 11, 11, 9, 11, 10, 11, 10, 10, 9,
                          9, 9, 9, 10, 16, 22])  # fmt: skip
    for n, fn in enumerate(functions, 1):
        r = FIRST + n - 1
        values = {
            1: n,
            2: fn.name,
            3: fn.description,
            4: fn.frequency,
            5: fn.suggested_mtd,
            6: fn.expected_mtd,
            7: f'=IFERROR(INDEX({ranges["mtd_hours"]},MATCH(F{r},{ranges["mtd"]},0)),"")',
            8: f'=IFERROR(INDEX({ranges["mtd_category"]},MATCH(F{r},{ranges["mtd"]},0)),"")',
            9: f"=_xlfn.MAXIFS({col(IMPACT, 'F')},{col(IMPACT, 'A')},A{r})",
            10: f"=_xlfn.MAXIFS({col(IMPACT, 'G')},{col(IMPACT, 'A')},A{r})",
            11: f"=_xlfn.MAXIFS({col(IMPACT, 'H')},{col(IMPACT, 'A')},A{r})",
            12: f"=COUNTIFS({col(IT, 'A')},A{r})",
            13: f'=COUNTIFS({col(IT, "A")},A{r},{col(IT, "J")},"Yes")',
            14: f'=COUNTIFS({col(NON_IT, "A")},A{r},{col(NON_IT, "C")},"Upstream",'
            f'{col(NON_IT, "E")},"<>NA")',
            15: f'=COUNTIFS({col(NON_IT, "A")},A{r},{col(NON_IT, "C")},"Downstream",'
            f'{col(NON_IT, "E")},"<>NA")',
            16: f'=COUNTIFS({col(NON_IT, "A")},A{r},{col(NON_IT, "E")},"External")',
            17: _percent(fn.planned_capacity),
            18: fn.total_staff,
            19: fn.staff_required,
            20: fn.seats_current,
            21: fn.seats_required,
            22: fn.recovery_level,
            23: fn.alt_site_strategy,
            24: fn.vital_record,
        }
        for column, value in values.items():
            _put(fs, r, column, value, formula=7 <= column <= 16)
        fs.cell(r, 9).number_format = "#,##0"
        if isinstance(values[17], float):
            fs.cell(r, 17).number_format = "0%"
        for column in (3, 24):
            fs.cell(r, column).alignment = Alignment(wrap_text=True, vertical="top")
    _table(fs, "tblFunctions", last[FUNCTIONS], len(headers), grey=tuple(range(7, 17)))
    for column in (3, 24):
        for r in range(FIRST, last[FUNCTIONS] + 1):
            fs.cell(r, column).alignment = Alignment(wrap_text=True, vertical="top")
    categories = f"H{FIRST}:H{last[FUNCTIONS]}"
    fs.conditional_formatting.add(
        categories,
        CellIsRule(
            operator="equal",
            formula=['"Business Critical"'],
            fill=_mark("FEE2E2"),
            font=Font(bold=True, color="991B1B"),
        ),
    )
    fs.conditional_formatting.add(
        categories,
        CellIsRule(
            operator="equal",
            formula=['"Important"'],
            fill=_mark("FEF3C7"),
            font=Font(color="92400E"),
        ),
    )
    fs.conditional_formatting.add(
        f"I{FIRST}:I{last[FUNCTIONS]}",
        CellIsRule(
            operator="greaterThan",
            formula=["LossAlert"],
            font=Font(bold=True, color=RED),
        ),
    )
    fs.conditional_formatting.add(
        f"M{FIRST}:M{last[FUNCTIONS]}",
        CellIsRule(
            operator="greaterThan",
            formula=["0"],
            fill=_mark("FEE2E2"),
            font=Font(bold=True, color="991B1B"),
        ),
    )

    def function_of(r: int, letter: str = "B") -> str:
        return (
            f"=INDEX({col(FUNCTIONS, letter)},MATCH(A{r},{col(FUNCTIONS, 'A')},0))"
            if functions
            else ""
        )

    # --- Impact ---
    im = sheets[IMPACT]
    _title(
        im,
        "Impact over time (Part 1)",
        "One row a function and period: ready for a PivotTable or a chart."
        " Loss is cumulative, in IDR; scores 1 (low) to 3 (high).",
    )
    headers = ["No", "Business function", "Period", "Order", "Hours", "Cumulative loss (IDR)",
               "Regulatory score", "Customer score", "Loss over alert"]  # fmt: skip
    _header(im, headers, [5, 32, 10, 7, 8, 20, 11, 11, 11])
    r = FIRST
    for n, fn in enumerate(functions, 1):
        loss = list(fn.loss or [])
        regulatory = list(fn.regulatory_scores or [])
        customer = list(fn.customer_scores or [])
        for k, label in enumerate(periods):
            im.cell(r, 1, n)
            im.cell(r, 2, function_of(r))
            im.cell(r, 3, label)
            im.cell(r, 4, f"=INDEX({ranges['period_order']},MATCH(C{r},{ranges['period']},0))")
            im.cell(r, 5, f"=INDEX({ranges['period_hours']},MATCH(C{r},{ranges['period']},0))")
            im.cell(r, 6, _number(loss[k]) if k < len(loss) else None).number_format = "#,##0"
            im.cell(r, 7, _number(regulatory[k]) if k < len(regulatory) else None)
            im.cell(r, 8, _number(customer[k]) if k < len(customer) else None)
            im.cell(r, 9, f'=IF(F{r}="","",IF(F{r}>Lists!$J$4,"Yes","No"))')
            r += 1
    _table(im, "tblImpact", last[IMPACT], len(headers), grey=(2, 4, 5, 9))
    im.conditional_formatting.add(
        f"F{FIRST}:F{last[IMPACT]}",
        CellIsRule(
            operator="greaterThan",
            formula=["LossAlert"],
            font=Font(bold=True, color=RED),
        ),
    )
    for letter in "GH":
        im.conditional_formatting.add(
            f"{letter}{FIRST}:{letter}{last[IMPACT]}",
            CellIsRule(
                operator="equal",
                formula=["ScoreAlert"],
                fill=_mark("FEE2E2"),
            ),
        )

    # --- IT Dependencies ---
    it = sheets[IT]
    _title(
        it,
        "IT dependencies (Part 2a)",
        "One row an IT system a function. RTO over MTD: the system comes back later than the"
        " function can wait.",
    )
    headers = ["No", "Business function", "Function MTD (hours)", "System code",
               "IT application system", "Listed / Other", "RTO", "RTO (hours)", "RPO",
               "RTO over MTD", "Workaround", "Backlog (hours)", "System usage", "Gaps"]  # fmt: skip
    _header(it, headers, [5, 26, 12, 10, 28, 10, 12, 9, 14, 10, 11, 10, 18, 30])
    for i, (n, dep) in enumerate(it_rows):
        r = FIRST + i
        app = dep.application if dep.application_id else None
        values = {
            1: n,
            2: function_of(r),
            3: function_of(r, "G"),
            4: app.application_code if app else None,
            5: (app.application_name if app else None) or dep.application_name,
            6: "Other" if dep.is_other else "Listed",
            7: dep.rto,
            8: calc.parse_hours(dep.rto).value,
            9: dep.rpo,
            10: f'=IF(AND(ISNUMBER(H{r}),ISNUMBER(C{r})),IF(H{r}>C{r},"Yes","No"),"")',
            11: dep.workaround,
            12: _number(dep.backlog_hours),
            13: dep.system_usage,
            14: dep.gaps,
        }
        for column, value in values.items():
            _put(it, r, column, value, formula=column in (2, 3, 10))
        it.cell(r, 14).alignment = Alignment(wrap_text=True, vertical="top")
    _table(it, "tblIT", last[IT], len(headers), grey=(2, 3, 8, 10))
    it.conditional_formatting.add(
        f"J{FIRST}:J{last[IT]}",
        CellIsRule(
            operator="equal",
            formula=['"Yes"'],
            fill=_mark("FEE2E2"),
            font=Font(bold=True, color="991B1B"),
        ),
    )

    # --- Non-IT Dependencies ---
    dp = sheets[NON_IT]
    _title(
        dp,
        "Non-IT dependencies (Part 2b)",
        "One row an upstream or downstream a function. Party type: a Group of the bank, an"
        " External party, or NA.",
    )
    headers = ["No", "Business function", "Direction", "Party", "Party type", "Capacity", "MTD",
               "SLA", "Outsourced", "Material"]  # fmt: skip
    _header(dp, headers, [5, 26, 12, 28, 11, 10, 10, 26, 11, 10])
    for i, (n, label, dep, side, name) in enumerate(party_rows):
        r = FIRST + i
        kind = (
            "NA" if name.upper() == "NA" else "Group" if name.casefold() in groups else "External"
        )
        capacity = _percent(getattr(dep, f"{side}_capacity"))
        values = {
            1: n,
            2: function_of(r),
            3: label,
            4: name,
            5: kind,
            6: capacity,
            7: getattr(dep, f"{side}_mtd"),
            8: getattr(dep, f"{side}_sla"),
            9: getattr(dep, f"{side}_outsourced"),
            10: getattr(dep, f"{side}_material"),
        }
        for column, value in values.items():
            _put(dp, r, column, value, formula=column == 2)
        if isinstance(capacity, float):
            dp.cell(r, 6).number_format = "0%"
    _table(dp, "tblDeps", last[NON_IT], len(headers), grey=(2,))
    dp.conditional_formatting.add(
        f"E{FIRST}:E{last[NON_IT]}",
        CellIsRule(
            operator="equal",
            formula=['"External"'],
            font=Font(bold=True, color="1D4ED8"),
        ),
    )

    _summary(summary, wb[LISTS], bia, functions, cfg, col, last)
    for ws in wb.worksheets:
        ws.sheet_properties.tabColor = (
            RED if ws.title == "Summary" else "9CA3AF" if ws.title == LISTS else "374151"
        )
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 1 if ws.title == "Summary" else 0  # Summary: one page
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    out = BytesIO()
    wb.save(out)
    # The formulas' results, cached in the file for Protected View, previews and phones.
    return shared_strings(XlsxTemplate(out.getvalue()).fill({}, lenient=True))


def _summary(sm, ls, bia: BiancaAssessment, functions, cfg, col, last) -> None:
    sm.sheet_view.showGridLines = False
    sm["B2"] = "BIA Report"
    sm["B2"].font = _font(size=18, bold=True, color=DARK)
    sm["B3"] = f"Business Impact Analysis · {bia.org_group or '—'}"
    sm["B3"].font = _font(size=11, color=MUTED)
    made = period.day_of(bia)
    finalised, due = renewal.final_date(bia), renewal.due_date(bia)
    picked = (
        f"{len(functions)} of {len(bia.functions)} functions"
        if len(functions) < len(bia.functions)
        else f"All {len(functions)} functions"
    )
    info = [
        ("Ref no", bia.ref_no or f"#{bia.id}"),
        ("Directorate", bia.directorate),
        ("Sub directorate", bia.sub_directorate),
        ("Group", bia.org_group),
        ("Status", STATUS.get(bia.status, bia.status)),
        ("Period", period.label(made)),
        ("Final on", _day(finalised)),
        ("Renewal due", _day(due)),
        ("Exported", _moment(local(now_utc()))),
        ("BCM Coordinator", bia.bcm_coordinator),
        ("Functions", picked),
    ]
    for i, (label, value) in enumerate(info):
        r, c = 5 + i // 2, 2 + (i % 2) * 3
        sm.cell(r, c, label).font = _font(color=MUTED, size=9)
        _put(sm, r, c + 1, value or "—").font = _font(bold=True)
    widths = [2, 16, 22, 4, 16, 22, 4, 16, 22, 2]
    for index, width in enumerate(widths, start=1):
        sm.column_dimensions[get_column_letter(index)].width = width

    tiles = [
        ("Business functions", f"=COUNTA({col(FUNCTIONS, 'A')})", "0"),
        ("Business Critical", f'=COUNTIF({col(FUNCTIONS, "H")},"Business Critical")', "0"),
        ("Shortest MTD (hours)", f"=MIN({col(FUNCTIONS, 'G')})", "0"),
        ("Max cumulative loss (IDR bn)", f"=MAX({col(IMPACT, 'F')})/1000000000", "#,##0.0"),
        ("IT systems over MTD", f'=COUNTIF({col(IT, "J")},"Yes")', "0"),
        ("External dependencies", f'=COUNTIF({col(NON_IT, "E")},"External")', "0"),
    ]
    places = [(12, 2), (12, 5), (12, 8), (15, 2), (15, 5), (15, 8)]
    for (label, formula, fmt), (r, c) in zip(tiles, places, strict=True):
        for rr in (r, r + 1):
            for cc in (c, c + 1):
                sm.cell(rr, cc).fill = GREY
        sm.merge_cells(start_row=r, start_column=c, end_row=r, end_column=c + 1)
        sm.merge_cells(start_row=r + 1, start_column=c, end_row=r + 1, end_column=c + 1)
        head = sm.cell(r, c, label)
        head.font = _font(size=9, color=MUTED)
        head.alignment = Alignment(indent=1, vertical="bottom")
        figure = sm.cell(r + 1, c, formula)
        alert = "over" in label or "Critical" in label
        figure.font = _font(size=18, bold=True, color=RED if alert else DARK)
        figure.number_format = fmt
        figure.alignment = Alignment(indent=1, horizontal="left")
        sm.row_dimensions[r].height = 18
        sm.row_dimensions[r + 1].height = 30

    # The charts' figures, on Lists.
    ls["L3"] = "Chart data (Summary)"
    ls["L3"].font = _font(bold=True, size=9, color=MUTED)
    ls["L4"], ls["M4"], ls["O4"], ls["P4"] = (
        "Category",
        "Functions",
        "Period",
        "Total loss (IDR bn)",
    )
    for cell in ("L4", "M4", "O4", "P4"):
        ls[cell].font = _font(bold=True, color="FFFFFF")
        ls[cell].fill = PatternFill("solid", fgColor=RED)
        ls[cell].border = BOX
    categories = list(dict.fromkeys(cfg.BF_CATEGORY_BY_MTD.values()))
    for r, category in enumerate(categories, start=FIRST):
        ls.cell(r, 12, category)
        ls.cell(r, 13, f"=COUNTIF({col(FUNCTIONS, 'H')},L{r})")
    periods = list(cfg.PERIODS)
    for r, label in enumerate(periods, start=FIRST):
        ls.cell(r, 15, label)
        total = f"=SUMIFS({col(IMPACT, 'F')},{col(IMPACT, 'C')},O{r})/1000000000"
        ls.cell(r, 16, total).number_format = "#,##0.0"
    for letter, width in zip("LMNOP", (18, 11, 3, 10, 18), strict=True):
        ls.column_dimensions[letter].width = width

    # The charts on the grid of the tiles (B to I): two side by side, then one across.
    grid = sum(_px(widths[i]) for i in range(1, 9))
    gap = 16
    half = (grid - gap) // 2

    by_category = BarChart()
    by_category.type = "col"
    by_category.add_data(
        Reference(ls, min_col=13, min_row=4, max_row=4 + len(categories)), titles_from_data=True
    )
    by_category.set_categories(
        Reference(ls, min_col=12, min_row=FIRST, max_row=4 + len(categories))
    )
    _style(by_category, "Functions by category")
    by_category.series[0].graphicalProperties.solidFill = RED
    by_category.series[0].graphicalProperties.line.noFill = True
    by_category.gapWidth = 80
    labels = DataLabelList()
    labels.showVal = True
    for flag in ("showSerName", "showCatName", "showLegendKey", "showPercent"):
        setattr(labels, flag, False)
    labels.txPr = _text(900, color=DARK, bold=True)
    by_category.dataLabels = labels
    by_category.y_axis.majorUnit = 1
    by_category.y_axis.numFmt = "0"
    _place(sm, by_category, widths, at=(1, 0), row=18, width=half, height=7.0)

    over_time = LineChart()
    over_time.add_data(
        Reference(ls, min_col=16, min_row=4, max_row=4 + len(periods)), titles_from_data=True
    )
    over_time.set_categories(Reference(ls, min_col=15, min_row=FIRST, max_row=4 + len(periods)))
    _style(over_time, "Cumulative loss over time, all functions (IDR bn)")
    over_time.series[0].graphicalProperties.line.solidFill = RED
    over_time.series[0].graphicalProperties.line.width = 28000
    over_time.series[0].smooth = False
    over_time.y_axis.scaling.min = 0
    over_time.y_axis.numFmt = "#,##0"
    _place(sm, over_time, widths, at=(1, half + gap), row=18, width=half, height=7.0)

    fs = sm.parent[FUNCTIONS]
    by_function = BarChart()
    by_function.type = "bar"
    by_function.add_data(
        Reference(fs, min_col=9, min_row=4, max_row=last[FUNCTIONS]), titles_from_data=True
    )
    by_function.set_categories(Reference(fs, min_col=2, min_row=FIRST, max_row=last[FUNCTIONS]))
    _style(by_function, "Max cumulative loss by function (IDR bn)", across=True)
    by_function.series[0].graphicalProperties.solidFill = "7F1D1D"
    by_function.series[0].graphicalProperties.line.noFill = True
    by_function.gapWidth = 60
    by_function.y_axis.numFmt = "#,##0,,,"
    by_function.y_axis.scaling.min = 0
    by_function.x_axis.scaling.orientation = "maxMin"  # the first function on top
    by_function.y_axis.crosses = "max"  # and the values along the bottom
    height = max(6.0, 2.2 + 0.9 * len(functions))
    _place(sm, by_function, widths, at=(1, 0), row=33, width=grid, height=height)

    notes_row = 36 + int(height / 0.53)
    sm.cell(notes_row, 2, "How to use this file").font = _font(bold=True)
    notes = [
        "Every sheet is an Excel table: filter, sort, or insert a PivotTable from it"
        " (Insert > PivotTable).",
        "Grey columns are formulas worked out from the other sheets; the rest is the BIA as"
        " saved in BIANCA.",
        "Lists holds the MTD and period values the formulas look up. The workbook to fill in"
        " and upload back is the Excel legacy export.",
    ]
    for i, text in enumerate(notes, start=notes_row + 1):
        sm.cell(i, 2, f"• {text}").font = _font(size=9, color=MUTED)


def _mark(color: str) -> PatternFill:
    """A conditional format's fill: Excel reads its colour from bgColor, LibreOffice fgColor."""
    return PatternFill("solid", fgColor=color, bgColor=color)


def _px(width: float) -> int:
    """A column's width in pixels (Excel's, for the default font)."""
    return int(width * 7 + 5)


def _text(size: int, *, color: str = MUTED, bold: bool = False) -> RichText:
    props = CharacterProperties(sz=size, b=bold, solidFill=color, latin=DrawingFont(typeface=FONT))
    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=props), r=[], endParaRPr=props)])


def _style(chart, title: str, *, across: bool = False) -> None:
    """A quiet chart: its title, grey axes and grid, no legend, the categories as text.
    `across`: a bar chart, its categories down the left and its values along the bottom."""
    props = CharacterProperties(sz=1100, b=True, solidFill=DARK, latin=DrawingFont(typeface=FONT))
    run = RegularTextRun(rPr=props, t=title)
    chart.title = Title(
        tx=Text(rich=RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=props), r=[run])])),
        overlay=False,
    )
    chart.x_axis.axPos = "l" if across else "b"
    chart.y_axis.axPos = "b" if across else "l"
    for series in chart.series:  # the categories are names: text, not numbers
        if series.cat is not None and series.cat.numRef is not None:
            series.cat = AxDataSource(strRef=StrRef(f=series.cat.numRef.f))
    chart.style = 2
    chart.roundedCorners = False
    chart.legend = None
    for axis in (chart.x_axis, chart.y_axis):
        axis.delete = False
        axis.title = None
        axis.txPr = _text(900)
        axis.majorTickMark = "none"
        axis.minorTickMark = "none"
    chart.x_axis.spPr = GraphicalProperties(ln=LineProperties(solidFill="D1D5DB"))
    chart.y_axis.spPr = GraphicalProperties(ln=LineProperties(noFill=True))
    chart.y_axis.majorGridlines = ChartLines(
        spPr=GraphicalProperties(ln=LineProperties(solidFill=LINE))
    )
    chart.graphical_properties = GraphicalProperties(ln=LineProperties(solidFill=LINE))


def _place(ws, chart, widths: list[int], *, at: tuple[int, int], row: int, width: int,
           height: float) -> None:  # fmt: skip
    """Put the chart `at` (column index from 0, pixels into it) of `row` (from 0), `width`
    pixels wide and `height` cm high."""
    column, offset = at
    while column < len(widths) and offset >= _px(widths[column]):
        offset -= _px(widths[column])
        column += 1
    emu = 9525
    chart.anchor = OneCellAnchor(
        _from=AnchorMarker(col=column, colOff=offset * emu, row=row, rowOff=0),
        ext=XDRPositiveSize2D(cx=width * emu, cy=int(height * 360000)),
    )
    chart.width, chart.height = width * 2.54 / 96, height
    ws.add_chart(chart)


def _moment(value) -> str:
    return f"{value.day} {value.strftime('%b %Y, %H:%M')} WIB"


def _day(value: date | None) -> str | None:
    return f"{value.day} {value.strftime('%b %Y')}" if value else None


def report_filename(bia: BiancaAssessment, functions: list[BiancaFunction]) -> str:
    return export.export_filename(bia, functions).replace(".xlsx", "_report.xlsx")


def shared_strings(data: bytes) -> bytes:
    """The workbook as Excel writes it: the cells' text in shared strings (openpyxl writes it
    inline) and each font's parts in the schema's order (Open XML SDK validation passes)."""
    members = {}
    with zipfile.ZipFile(BytesIO(data)) as package:
        infos = package.infolist()
        for info in infos:
            members[info.filename] = package.read(info.filename)
    if "xl/sharedStrings.xml" in members:
        return data
    members["xl/styles.xml"] = _font_order(members["xl/styles.xml"])
    strings: dict[str, int] = {}
    total = 0
    for name in sorted(members):
        if not (name.startswith("xl/worksheets/") and name.endswith(".xml")):
            continue
        root = etree.fromstring(members[name])
        changed = False
        for cell in root.iter(f"{M}c"):
            if cell.get("t") != "inlineStr":
                continue
            inline = cell.find(f"{M}is")
            text = "".join(inline.itertext()) if inline is not None else ""
            if inline is not None:
                cell.remove(inline)
            index = strings.setdefault(text, len(strings))
            total += 1
            cell.set("t", "s")
            etree.SubElement(cell, f"{M}v").text = str(index)
            changed = True
        if changed:
            members[name] = etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
    if not strings:
        return _zip(infos, members)
    sst = etree.Element(
        f"{M}sst", count=str(total), uniqueCount=str(len(strings)), nsmap={None: NS_MAIN}
    )
    for text in strings:
        item = etree.SubElement(etree.SubElement(sst, f"{M}si"), f"{M}t")
        item.text = text
        if text != text.strip():
            item.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    members["xl/sharedStrings.xml"] = etree.tostring(
        sst, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    types = etree.fromstring(members["[Content_Types].xml"])
    etree.SubElement(
        types,
        f"{{{NS_TYPES}}}Override",
        PartName="/xl/sharedStrings.xml",
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
    )
    members["[Content_Types].xml"] = etree.tostring(
        types, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    rels = etree.fromstring(members["xl/_rels/workbook.xml.rels"])
    taken = {rel.get("Id") for rel in rels}
    number = 1
    while f"rId{number}" in taken:
        number += 1
    etree.SubElement(
        rels,
        f"{{{NS_RELS}}}Relationship",
        Id=f"rId{number}",
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings",
        Target="sharedStrings.xml",
    )
    members["xl/_rels/workbook.xml.rels"] = etree.tostring(
        rels, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    return _zip(infos, members)


def _zip(infos, members: dict[str, bytes]) -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        for info in infos:
            package.writestr(info.filename, members[info.filename])
        for name in members.keys() - {info.filename for info in infos}:
            package.writestr(name, members[name])
    return out.getvalue()


# A font's parts in the order of the schema (openpyxl writes the name first).
_FONT_ORDER = ["b", "i", "strike", "condense", "extend", "outline", "shadow", "u", "vertAlign",
               "sz", "color", "name", "family", "charset", "scheme"]  # fmt: skip


def _font_order(data: bytes) -> bytes:
    root = etree.fromstring(data)
    for font in root.iter(f"{M}font"):
        parts = sorted(
            font,
            key=lambda part: (
                _FONT_ORDER.index(etree.QName(part).localname)
                if etree.QName(part).localname in _FONT_ORDER
                else len(_FONT_ORDER)
            ),
        )
        for part in parts:
            font.append(part)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
