"""Compact BIANCA workbook (template 1.x), generated for a BIA configuration whose structure
(periods, personnel grades, dependency rows) doesn't fit the BIA workbook ver 2.4: template.py
uses it then.

The BIANCA upload template: the BIA workbook, empty, with the drop-downs filled from the
database (application systems and office locations) and the workbook's own formulas.

Formulas, as in the BIA workbook: Part 1's cumulative loss totals, Part 2a's Business Function
Category (lookup of the Expected MTD in the BIA Category sheet), the RTO and RPO of a chosen
application, and the RA Questionnaire's total staff. DAAT is not a workbook formula: BIANCA
works it out when the file is uploaded (calculator.daat) and shows it with its warnings.

The hidden `BIANCA` sheet is what tells an upload is this template, whatever the file is called
(layout.META_ROWS), and carries the Group the template was downloaded for.
"""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

from ...models import User
from . import config, location_choices, lookups
from . import layout_compact as L
from .layout_compact import for_config
from .reference import workbook_guidance

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RED = "B0170F"
HEAD = PatternFill("solid", fgColor=RED)
SUB = PatternFill("solid", fgColor="FEE4E2")
INPUT = PatternFill("solid", fgColor="FFFFFF")
FORMULA = PatternFill("solid", fgColor="F2F2F2")
WHITE = Font(bold=True, color="FFFFFF", name="Calibri")
BOLD = Font(bold=True, name="Calibri")
THIN = Side(style="thin", color="BFBFBF")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _head(ws, row: int, col: int, text: str, width: float | None = None) -> None:
    cell = ws.cell(row, col, text)
    cell.fill, cell.font, cell.alignment, cell.border = HEAD, WHITE, CENTER, BOX
    if width:
        ws.column_dimensions[L.col(col)].width = width


def _input(ws, row: int, col: int, locked: bool = False):
    cell = ws.cell(row, col)
    cell.fill = FORMULA if locked else INPUT
    cell.border, cell.alignment = BOX, WRAP
    return cell


def _title(ws, title: str, note: str) -> None:
    ws["B1"] = title
    ws["B1"].font = Font(bold=True, size=14, color=RED)
    ws["B2"] = note
    ws["B2"].alignment = Alignment(wrap_text=False)
    ws.sheet_view.showGridLines = False


def _range(column: str, count: int) -> str:
    return f"{L.LISTS}!${column}$2:${column}${count + 1}"


def _validation(ws, source: str, cells: str, *, allow_custom: bool = False) -> None:
    # A list on another sheet must be referenced indirectly in standard Excel validation.
    rule = DataValidation(type="list", formula1=f'INDIRECT("{source}")', allow_blank=True)
    rule.error, rule.errorTitle, rule.showErrorMessage = (
        "Pick a value from the list.",
        "Value",
        not allow_custom,
    )
    ws.add_data_validation(rule)
    rule.add(cells)


def _number_rule(ws, cells: str, kind: str = "whole") -> None:
    rule = DataValidation(type=kind, operator="greaterThanOrEqual", formula1="0", allow_blank=True)
    rule.error, rule.errorTitle, rule.showErrorMessage = (
        "Enter a number, 0 or more.",
        "Number",
        True,
    )
    ws.add_data_validation(rule)
    rule.add(cells)


def build_template(user: User, cfg=None) -> bytes:
    cfg = cfg or config.load()
    apps = lookups.applications(limit=5000)
    places = location_choices.office_rows(lookups.locations(limit=5000), cfg)
    book = Workbook()
    book.remove(book.active)
    sheets = {name: book.create_sheet(name) for name in L.NEEDED_SHEETS}

    sizes = _lists(sheets[L.LISTS], apps, places, cfg)
    _category(sheets[L.CATEGORY], cfg)
    _sign(sheets[L.SIGN], user, sizes, cfg)
    _ra(sheets[L.RA], sizes, cfg)
    _part1(sheets[L.P1], sizes, cfg)
    _part2a(sheets[L.P2A], sizes, cfg)
    _part2b(sheets[L.P2B], sizes, cfg)
    _one_row(sheets[L.P3], "Part 3 - Recovery strategies", L.P3_FIELDS, sizes, cfg)
    _one_row(sheets[L.P4], "Part 4 - Critical timings", L.P4_FIELDS, sizes, cfg)
    _meta(sheets[L.META], user, cfg)
    guidance = book.create_sheet("BIA Configuration")
    guidance.column_dimensions["A"].width = 34
    guidance.column_dimensions["B"].width = 100
    for row, (label, value) in enumerate(workbook_guidance(cfg), 1):
        guidance.cell(row, 1, label)
        cell = guidance.cell(row, 2, value)
        if isinstance(value, str):
            cell.data_type = "s"
        cell.alignment = WRAP

    for name in (L.CATEGORY, L.LISTS, L.META):
        sheets[name].sheet_state = "hidden"
    book.active = 0
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def template_filename(user: User) -> str:
    group = re.sub(r"[^A-Za-z0-9]+", "-", user.org_group or "").strip("-")
    return f"BIANCA_BIA-template{'_' + group if group else ''}.xlsx"


# --- hidden sheets ------------------------------------------------------------------------


def _lists(ws, apps, places, c) -> dict[str, int]:
    labels = [L.SYSTEM_NA, L.SYSTEM_OTHERS] + [
        lookups.application_dict(row)["label"] for row in apps
    ]
    ws["A1"], ws["B1"], ws["C1"], ws["E1"] = "System", "RTO", "RPO", "Location"
    for i, row in enumerate(apps, 4):
        ws.cell(i, 1, labels[i - 2])
        ws.cell(i, 2, row.rto_hours or "")
        ws.cell(i, 3, row.rpo or "")
    ws.cell(2, 1, L.SYSTEM_NA)
    ws.cell(3, 1, L.SYSTEM_OTHERS)
    for i, (label, _) in enumerate(places, 2):
        ws.cell(i, 5, label).data_type = "s"
    values = {
        "yes_no": c.YES_NO,
        "suggested_mtd": c.SUGGESTED_MTD,
        "expected_mtd": c.EXPECTED_MTD,
        "dependency_mtd": c.DEPENDENCY_MTD,
        "percentages": c.PERCENTAGES,
        "capacity": c.UPSTREAM_CAPACITY,
        "downstream_capacity": c.DOWNSTREAM_CAPACITY,
        "expected_support_capacity": c.EXPECTED_SUPPORT_CAPACITY,
        "groups": ["NA", *lookups.org_options_groups()],
        "system_usage": c.SYSTEM_USAGE,
        "alt_site": c.ALT_SITE_STRATEGIES,
        "frequency": c.FREQUENCIES,
        "scores": c.SCORES,
    }
    sizes = {"apps": len(labels), "places": max(len(places), 1)}
    for name, items in values.items():
        column = L.LISTS_FIXED[name]
        ws[f"{column}1"] = name
        for i, item in enumerate(items, 2):
            cell = ws[f"{column}{i}"]
            cell.value = item
            if isinstance(item, str):
                cell.data_type = "s"
        sizes[name] = len(items)
    return sizes


def _category(ws, c) -> None:
    ws["A1"], ws["B1"] = "Expected MTD", "Business Function Category"
    for i, (mtd, category) in enumerate(c.BF_CATEGORY_BY_MTD.items(), 2):
        ws.cell(i, 1, mtd)
        ws.cell(i, 2, category)


def _meta(ws, user: User, cfg) -> None:
    values = (
        L.TEMPLATE_ID,
        L.TEMPLATE_VERSION,
        user.directorate or "",
        user.sub_directorate or "",
        user.org_group or "",
        datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
    )
    for i, (key, value) in enumerate(zip(L.META_ROWS, values, strict=True), 1):
        ws.cell(i, 1, key)
        ws.cell(i, 2, value)
    ws.cell(7, 1, "config_version_id")
    ws.cell(7, 2, cfg.version_id or 0)
    ws.cell(8, 1, "config_version")
    ws.cell(8, 2, cfg.code)


# --- visible sheets -----------------------------------------------------------------------


def _sign(ws, user: User, sizes, cfg) -> None:
    _title(
        ws,
        "BIANCA - Business Impact Analysis: Sign Off Page",
        "Fill every white cell. Grey cells are fixed. Pick from the lists where there is one.",
    )
    ws.column_dimensions["A"].width = 3
    ws.column_dimensions["B"].width = 52
    ws.column_dimensions["C"].width = 2
    ws.column_dimensions["D"].width = 70
    _head(ws, 4, 2, "Item")
    _head(ws, 4, 4, "Answer")
    own = {
        "directorate": user.directorate,
        "sub_directorate": user.sub_directorate,
        "org_group": user.org_group,
    }
    for field, label, kind in L.SIGN_FIELDS:
        row = L.sign_row(field)
        ws.cell(row, 2, label).alignment = WRAP
        ws.cell(row, 2).border = BOX
        cell = _input(ws, row, 4, locked=kind == "locked")
        if kind == "locked":
            cell.value = own[field]
            cell.data_type = "s"
        if kind == "long":
            ws.row_dimensions[row].height = 48
        if kind == "yesno":
            _validation(ws, _range(L.LISTS_FIXED["yes_no"], sizes["yes_no"]), f"D{row}")
        if kind == "location":
            _validation(ws, _range(L.LISTS_LOCATION_COL, sizes["places"]), f"D{row}")

    row = L.SIGN_FIRST_ROW + len(L.SIGN_FIELDS) + 2
    _head(ws, row, 2, "Approval template")
    _head(ws, row, 4, "Signer selection")
    modes = {
        "creator": "Assessment creator",
        "chosen": "Chosen by assessor",
        "default": "Default signer",
        "fixed": "Fixed signer",
    }
    for index, step in enumerate(cfg.SIGNOFF_STEPS, start=1):
        title = _input(ws, row + index, 2, locked=True)
        title.value = f"{index}. {step['title']}"
        title.data_type = "s"
        detail = _input(ws, row + index, 4, locked=True)
        required = "Required" if step["required"] else "Optional"
        detail.value = f"{step['code']} — {required} — {modes[step['signer_mode']]}"
        detail.data_type = "s"
        ws.row_dimensions[row + index].height = 32
    note = ws.cell(row + len(cfg.SIGNOFF_STEPS) + 1, 2)
    note.value = (
        "Assign signers in the web BIA before submission. This is the saved template order."
    )
    note.alignment = WRAP
    ws.merge_cells(start_row=note.row, start_column=2, end_row=note.row, end_column=4)
    ws.row_dimensions[note.row].height = 32


def _ra(ws, sizes, c) -> None:
    layout = L.for_config(c)
    _title(ws, "RA Questionnaire", "Head count of the Group per grade; the total is calculated.")
    ws.column_dimensions["B"].width = 44
    ws.column_dimensions["D"].width = 18
    ws.column_dimensions["E"].width = 34
    _head(ws, 4, 2, "Grade")
    _head(ws, 4, 4, "Head count")
    _head(ws, 4, 5, "Please specify (Others)")
    for field, label in c.STAFF_GRADES.items():
        row = layout.RA_GRADE_ROWS[field]
        ws.cell(row, 2, label).border = BOX
        _input(ws, row, 4)
        grade = next(g for g in c.GRADES if g["code"] == field)
        if grade["requires_note"]:
            _input(ws, row, 5)
    _number_rule(ws, f"D{layout.RA_FIRST_ROW}:D{layout.RA_TOTAL_ROW - 1}")
    ws.cell(layout.RA_TOTAL_ROW, 2, "Total staff").font = BOLD
    total = _input(ws, layout.RA_TOTAL_ROW, 4, locked=True)
    total.value = f"=SUM(D{layout.RA_FIRST_ROW}:D{layout.RA_TOTAL_ROW - 1})"
    total.font = BOLD
    ws.cell(
        layout.RA_COMPLETED_ROW,
        2,
        "Is the Business Continuity Risk Assessment of the location done?",
    )
    ws.cell(layout.RA_COMPLETED_ROW, 2).alignment = WRAP
    _input(ws, layout.RA_COMPLETED_ROW, 4)
    _validation(ws, _range(L.LISTS_FIXED["yes_no"], sizes["yes_no"]), f"D{layout.RA_COMPLETED_ROW}")


def _part1(ws, sizes, c) -> None:
    L = for_config(c)
    _title(
        ws,
        "Part 1 - Impact assessment",
        "One row per business function (up to 30). Cumulative financial loss in IDR, and the "
        "regulatory / customer score (1-3) for each period.",
    )
    ws.column_dimensions["A"].width = 5
    _head(ws, L.P1_HEADER_ROW, 1, "No")
    _head(ws, L.P1_HEADER_ROW, L.P1_NAME_COL, "Business function", 38)
    for block, title in (
        (L.P1_LOSS_COL, "Cumulative financial loss (IDR)"),
        (L.P1_REG_COL, "Regulatory score (1-3)"),
        (L.P1_CUST_COL, "Customer service score (1-3)"),
    ):
        ws.merge_cells(
            start_row=L.P1_HEADER_ROW - 1,
            start_column=block,
            end_row=L.P1_HEADER_ROW - 1,
            end_column=block + len(c.PERIODS) - 1,
        )
        _head(ws, L.P1_HEADER_ROW - 1, block, title)
        for i, period in enumerate(c.PERIODS):
            _head(ws, L.P1_HEADER_ROW, block + i, period, 16 if block == L.P1_LOSS_COL else 9)
    _head(ws, L.P1_HEADER_ROW, L.P1_SUGGESTED_COL, "Suggested MTD", 16)
    for row in range(L.P1_FIRST_ROW, L.P1_LAST_ROW + 1):
        ws.cell(row, 1, row - L.P1_FIRST_ROW + 1).border = BOX
        for column in range(L.P1_NAME_COL, L.P1_SUGGESTED_COL + 1):
            cell = _input(ws, row, column)
            if L.P1_LOSS_COL <= column < L.P1_REG_COL:
                cell.number_format = "#,##0"
    ws.cell(L.P1_TOTAL_ROW, L.P1_NAME_COL, "Total cumulative loss").font = BOLD
    for i in range(len(c.PERIODS)):
        column = L.col(L.P1_LOSS_COL + i)
        cell = _input(ws, L.P1_TOTAL_ROW, L.P1_LOSS_COL + i, locked=True)
        cell.value = f"=SUM({column}{L.P1_FIRST_ROW}:{column}{L.P1_LAST_ROW})"
        cell.number_format, cell.font = "#,##0", BOLD
    first, last = L.col(L.P1_LOSS_COL), L.col(L.P1_REG_COL - 1)
    loss_cells = f"{first}{L.P1_FIRST_ROW}:{last}{L.P1_TOTAL_ROW}"
    red = PatternFill("solid", bgColor="FFC7CE")
    ws.conditional_formatting.add(
        loss_cells, CellIsRule(operator="greaterThan", formula=[str(c.LOSS_ALERT_IDR)], fill=red)
    )
    score_cells = (
        f"{L.col(L.P1_REG_COL)}{L.P1_FIRST_ROW}:{L.col(L.P1_SUGGESTED_COL - 1)}{L.P1_LAST_ROW}"
    )
    ws.conditional_formatting.add(
        score_cells,
        CellIsRule(
            operator="equal",
            formula=[str(c.SCORE_ALERT)],
            fill=PatternFill("solid", bgColor="FFEB9C"),
        ),
    )
    _number_rule(ws, loss_cells.rsplit(":", 1)[0] + f":{last}{L.P1_LAST_ROW}", "decimal")
    _validation(
        ws,
        _range(L.LISTS_FIXED["scores"], sizes["scores"]),
        score_cells,
    )
    suggested = L.col(L.P1_SUGGESTED_COL)
    _validation(
        ws,
        _range(L.LISTS_FIXED["suggested_mtd"], sizes["suggested_mtd"]),
        f"{suggested}{L.P1_FIRST_ROW}:{suggested}{L.P1_LAST_ROW}",
    )
    ws.freeze_panes = ws.cell(L.P1_FIRST_ROW, L.P1_LOSS_COL)


def _function_name(index: int) -> str:
    ref = f"'{L.P1}'!B{L.P1_FIRST_ROW + index}"
    return f'=IF({ref}="","",{ref})'


def _part2a(ws, sizes, c) -> None:
    L = for_config(c)
    _title(
        ws,
        "Part 2a - IT dependency",
        "Four rows per business function. Pick the system by name; its RTO and RPO come from the "
        "application master. Use Others for a system not in the list (fill its columns), or NA.",
    )
    cols = L.P2A_COLS
    heads = {
        "name": ("Business function", 34),
        "expected_mtd": ("Expected MTD", 14),
        "category": ("Business function category", 18),
        "application": ("IT application system", 40),
        "rto": ("RTO", 12),
        "rpo": ("RPO", 10),
        "workaround": ("Workaround available", 12),
        "backlog_hours": ("Time to clear backlog (hours)", 14),
        "system_usage": ("System usage", 20),
        "gaps": (
            "Workaround critical gaps (mandatory if RTO > MTD, no workaround and full dependency)",
            40,
        ),
        "other_name": ("Others: system name", 26),
        "other_rto": ("Others: RTO", 12),
        "other_rpo": ("Others: RPO", 12),
        "daat": ("DAAT (hours) - worked out by BIANCA", 18),
    }
    for name, (text, width) in heads.items():
        _head(ws, L.BLOCK_FIRST_ROW - 1, cols[name], text, width)
    ws.row_dimensions[L.BLOCK_FIRST_ROW - 1].height = 60
    ws.column_dimensions["A"].width = 5
    _head(ws, L.BLOCK_FIRST_ROW - 1, 1, "No")
    app_table = f"{L.LISTS}!$A$2:$C${sizes['apps'] + 1}"
    for index in range(c.MAX_FUNCTIONS):
        for slot in range(c.IT_SLOTS):
            row = L.block_row(index, slot)
            for column in range(2, cols["daat"] + 1):
                _input(
                    ws,
                    row,
                    column,
                    locked=column
                    in (cols["name"], cols["category"], cols["rto"], cols["rpo"], cols["daat"]),
                )
            ws.cell(row, cols["rto"]).value = _lookup(row, cols["application"], app_table, 2)
            ws.cell(row, cols["rpo"]).value = _lookup(row, cols["application"], app_table, 3)
        top = L.block_row(index)
        ws.cell(top, 1, index + 1)
        ws.cell(top, cols["name"]).value = _function_name(index)
        mtd = f"{L.col(cols['expected_mtd'])}{top}"
        table = f"'{L.CATEGORY}'!$A$2:$B${len(c.EXPECTED_MTD) + 1}"
        lookup = f"VLOOKUP({mtd},{table},2,FALSE)"
        ws.cell(top, cols["category"]).value = f'=IF({mtd}="","",IFERROR({lookup},""))'
    last = L.block_row(c.MAX_FUNCTIONS - 1, c.IT_SLOTS - 1)
    span = lambda key: f"{L.col(cols[key])}{L.BLOCK_FIRST_ROW}:{L.col(cols[key])}{last}"  # noqa: E731
    _validation(
        ws, _range(L.LISTS_FIXED["expected_mtd"], sizes["expected_mtd"]), span("expected_mtd")
    )
    _validation(ws, f"{L.LISTS}!$A$2:$A${sizes['apps'] + 1}", span("application"))
    _validation(ws, _range(L.LISTS_FIXED["yes_no"], sizes["yes_no"]), span("workaround"))
    _validation(
        ws, _range(L.LISTS_FIXED["system_usage"], sizes["system_usage"]), span("system_usage")
    )
    _number_rule(ws, span("backlog_hours"), "decimal")
    ws.freeze_panes = ws.cell(L.BLOCK_FIRST_ROW, cols["application"])


def _lookup(row: int, key_col: int, table: str, index: int) -> str:
    key = f"{L.col(key_col)}{row}"
    return f'=IF({key}="","",IFERROR(VLOOKUP({key},{table},{index},FALSE),""))'


def _part2b(ws, sizes, c) -> None:
    L = for_config(c)
    L.block_row = L.dependency_block_row
    _title(
        ws,
        "Part 2b - Non-IT dependency (internal and external)",
        "Four rows per business function: the upstream and the downstream side by side. "
        "Write NA in the name when there is none.",
    )
    cols = L.P2B_COLS
    ws.column_dimensions["A"].width = 5
    _head(ws, L.BLOCK_FIRST_ROW - 1, 1, "No")
    _head(ws, L.BLOCK_FIRST_ROW - 1, cols["name"], "Business function", 34)
    _head(ws, L.BLOCK_FIRST_ROW - 1, cols["planned_capacity"], "Function planned capacity", 14)
    labels = {
        "name": "name",
        "capacity": "planned capacity",
        "mtd": "MTD",
        "sla": "SLA",
        "outsourced": "outsourced",
        "material": "material",
    }
    for side, title in (("up", "Upstream"), ("down", "Downstream")):
        for field, label in labels.items():
            _head(
                ws,
                L.BLOCK_FIRST_ROW - 1,
                cols[f"{side}_{field}"],
                f"{title} {label}",
                22 if field == "name" else 13,
            )
    ws.row_dimensions[L.BLOCK_FIRST_ROW - 1].height = 45
    for index in range(c.MAX_FUNCTIONS):
        for slot in range(c.DEPENDENCY_SLOTS):
            row = L.block_row(index, slot)
            for column in range(2, max(cols.values()) + 1):
                _input(ws, row, column, locked=column == cols["name"])
        top = L.block_row(index)
        ws.cell(top, 1, index + 1)
        ws.cell(top, cols["name"]).value = _function_name(index)
    last = L.block_row(c.MAX_FUNCTIONS - 1, c.DEPENDENCY_SLOTS - 1)
    span = lambda key: f"{L.col(cols[key])}{L.BLOCK_FIRST_ROW}:{L.col(cols[key])}{last}"  # noqa: E731
    _validation(
        ws, _range(L.LISTS_FIXED["percentages"], sizes["percentages"]), span("planned_capacity")
    )
    for side in ("up", "down"):
        # Internal groups are suggestions. External dependencies can still be entered.
        _validation(
            ws,
            _range(L.LISTS_FIXED["groups"], sizes["groups"]),
            span(f"{side}_name"),
            allow_custom=True,
        )
        capacity = "capacity" if side == "up" else "downstream_capacity"
        _validation(ws, _range(L.LISTS_FIXED[capacity], sizes[capacity]), span(f"{side}_capacity"))
        _validation(
            ws,
            _range(L.LISTS_FIXED["dependency_mtd"], sizes["dependency_mtd"]),
            span(f"{side}_mtd"),
        )
        for field in ("outsourced", "material"):
            _validation(
                ws, _range(L.LISTS_FIXED["yes_no"], sizes["yes_no"]), span(f"{side}_{field}")
            )
    ws.freeze_panes = ws.cell(L.BLOCK_FIRST_ROW, cols["planned_capacity"])


def _one_row(ws, title: str, fields, sizes, c) -> None:
    L = for_config(c)
    _title(ws, title, "One row per business function.")
    cols = L.one_row_cols(fields)
    ws.column_dimensions["A"].width = 5
    _head(ws, L.ONE_ROW_FIRST - 1, 1, "No")
    _head(ws, L.ONE_ROW_FIRST - 1, L.ONE_ROW_NAME_COL, "Business function", 34)
    for name, label in fields:
        long = name in {
            "prioritization_strategy",
            "outstanding_strategy",
            "res_others",
            "vital_record",
            "vital_record_location",
            "description",
            "critical_timings",
            "critical_activity",
        }
        _head(ws, L.ONE_ROW_FIRST - 1, cols[name], label, 36 if long else 16)
    ws.row_dimensions[L.ONE_ROW_FIRST - 1].height = 32
    for index in range(c.MAX_FUNCTIONS):
        row = L.ONE_ROW_FIRST + index
        ws.cell(row, 1, index + 1)
        for column in range(L.ONE_ROW_NAME_COL, max(cols.values()) + 1):
            _input(ws, row, column, locked=column == L.ONE_ROW_NAME_COL)
        ws.cell(row, L.ONE_ROW_NAME_COL).value = _function_name(index)
    last = L.ONE_ROW_FIRST + c.MAX_FUNCTIONS - 1
    span = lambda key: f"{L.col(cols[key])}{L.ONE_ROW_FIRST}:{L.col(cols[key])}{last}"  # noqa: E731
    for key, source in (
        ("recovery_level", "expected_support_capacity"),
        ("alt_site_strategy", "alt_site"),
        ("frequency", "frequency"),
    ):
        if key in cols:
            _validation(ws, _range(L.LISTS_FIXED[source], sizes[source]), span(key))
    for key in (
        "total_staff",
        "staff_required",
        "seats_current",
        "seats_required",
        "res_pc",
        "res_phone",
        "res_fax",
        "res_copier",
    ):
        if key in cols:
            _number_rule(ws, span(key))
    ws.freeze_panes = ws.cell(L.ONE_ROW_FIRST, 3)
