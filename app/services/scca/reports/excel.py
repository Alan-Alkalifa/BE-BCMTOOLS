"""Excel report: the SCCA Tools V4.2 workbook filled with a saved assessment.

The template is the official workbook (`templates/scca_tools_v4_2.xlsx`). Only its input
cells are written; the Computation, Formula and SCC_Result formulas are kept, so the file
calculates exactly like the workbook BCM hands out. To use a newer workbook, replace the
template and check the cell map below.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from ....models import SccaAssessment, SccaFormulaVersion
from ...reports.xlsx_styled import Cell, StyledSheet, estimate_height
from ...reports.xlsx_template import XlsxTemplate
from .context import (
    PLEASE_SELECT,
    ReportData,
    build_report_data,
    format_date,
    hours_text,
    percent_number,
)

TEMPLATE_PATH = Path(__file__).parent / "templates" / "scca_tools_v4_2.xlsx"
MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

RATING = "SCC_Rating"
A3 = "A3 Interdependency"
RESULT = "SCC_Result"
SWITCHES = "MY EAS Guideline"

HEADER_CELLS = {
    "application_name": "C1",
    "application_description": "C2",
    "assessment_date": "C3",
    "application_owner": "C4",
    "it_support": "C5",
    "business_stakeholders": "C6",
    "assessor": "C7",
}
# First and last row of each A3 block, and the columns B..J in order.
A3_BLOCKS = {"upstream": (9, 58), "downstream": (60, 109)}
A3_COLUMNS = (
    ("B", "system_name"),
    ("C", "criticality_category"),
    ("D", "rto"),
    ("E", "rpo"),
    ("F", "dr_capacity"),
    ("G", "processing_mode"),
    ("H", "dependency"),
    ("I", "workaround"),
    ("J", "gaps"),
)
# SCC_Result recovery blocks: (kind, field) -> cell.
RECOVERY_CELLS = {
    ("current_it", "availability_sla"): "O21",
    ("current_it", "rto"): "P21",
    ("current_it", "rpo"): "Q21",
    ("current_it", "ha"): "O23",
    ("current_it", "dr_capacity"): "P23",
    ("current_it", "instance_type"): "Q23",
    ("business", "availability_sla"): "O26",
    ("business", "mtd"): "P26",
    ("business", "rto"): "Q26",
    ("business", "rpo"): "O29",
    ("business", "dr_capacity"): "P29",
    ("regulatory", "mtd"): "O32",
    ("regulatory", "rto"): "P32",
    ("regulatory", "rpo"): "Q32",
    ("final", "availability_sla"): "L35",
    ("final", "mtd"): "M35",
    ("final", "rto"): "N35",
    ("final", "rpo"): "L37",
    ("final", "ha"): "M37",
    ("final", "dr_capacity"): "N37",
    ("cimbn_standard", "availability_sla"): "O35",
    ("cimbn_standard", "rto"): "P35",
    ("cimbn_standard", "rpo"): "Q35",
    ("cimbn_standard", "ha"): "O37",
    ("cimbn_standard", "dr_capacity"): "P37",
    ("cimbn_standard", "dr_type"): "Q37",
}
PERCENT_FIELDS = {"availability_sla"}
PERCENT_DR_KINDS = {"current_it", "business", "cimbn_standard"}
HOUR_FIELDS = {"mtd", "rto"}
APPLICATION_CELLS = {
    "country": "L29",
    "vendor_name": "M29",
    "deployment_model": "N29",
    "customer_facing": "Q29",
    "business_days": "L31",
    "business_hours": "M31",
}
# Sign-off boxes on the form, numbered 1-8 (each step's `excel_box` in its configuration
# version): box -> (column, name row, designation row, sub-dir row or None). Box 4 (Service
# Level Mgt. in V4.2) has no Sub Dir/ Dir line, so it joins the designation. A step without a
# box (the BCM reviewer in V4.2) appears in the PDF only. The row above each name (40 and 48,
# the signature space) gets the approval stamp, or "Not required" for a skipped step.
SIGNOFF_BOXES = {
    1: ("E", 42, 44, 45),
    2: ("G", 42, 44, 45),
    3: ("I", 42, 44, 45),
    4: ("L", 42, 44, None),
    5: ("E", 50, 52, 53),
    6: ("G", 50, 52, 53),
    7: ("I", 50, 52, 53),
    8: ("L", 50, 52, 53),
}


@cache
def load_template() -> XlsxTemplate:
    return XlsxTemplate.from_path(TEMPLATE_PATH)


def build_excel(assessment: SccaAssessment) -> bytes:
    return render_excel(build_report_data(assessment), assessment.formula_version)


def render_excel(data: ReportData, version: SccaFormulaVersion, kind: str = "export") -> bytes:
    """The form built from `version` (workbook_builder), filled with `data`. `kind` is
    "template" or "export", recorded in the workbook's `_meta` sheet."""
    from .workbook_builder import prepare

    template = load_template()
    build = prepare(version, kind)
    inputs = {**build.inputs, **workbook_inputs(data, _rating_rows(template))}
    for key in build.formulas:
        inputs.pop(key, None)
    details = details_sheet(data, build.lists.ranges, draft=version.status == "draft")
    return template.fill(
        inputs,
        styled_sheets=[*build.styled_sheets, details],
        formulas=build.formulas,
        data_sheets=build.data_sheets,
        finish=build.finish,
    )


DETAILS = "SCCA details"
DETAILS_TITLE = "SCCA details (BCM Tools)"
DETAILS_WIDTHS = [36.0, 46.0, 64.0]
DRAFT_TEXT = "DRAFT – not for upload"


def _field_rows(data: ReportData) -> list[tuple[str, object, str, str]]:
    """(label, value, style, how BCM Tools uses it) for the main block of the details sheet."""
    return [
        ("SCCA ref. no.", data.ref_no or "Draft", "set_by", "Given by BCM Tools. Leave as it is."),
        (
            "Configuration version",
            data.formula_version,
            "set_by",
            "The version of the form. An upload is refused when it differs. Do not change.",
        ),
        (
            "Status",
            data.status.replace("_", " ").capitalize(),
            "set_by",
            "At the time of download.",
        ),
        (
            "Application code",
            data.application_code,
            "fill_in",
            "Finds the application in the application list. Fill in when the name differs.",
        ),
        (
            "Application name",
            data.application_name,
            "set_by",
            "Read from SCC_Rating (Nama Aplikasi) on upload.",
        ),
        (
            "Reason for assessment",
            data.assessment_reason,
            "fill_in",
            "One of the reasons in SCCA configuration (for example New or Renewal).",
        ),
        ("Assessment date", format_date(data.assessment_date), "set_by", "Read from SCC_Rating."),
        (
            "Renewal (due) date",
            format_date(data.due_date),
            "fill_in",
            "Optional, dd-Mmm-yyyy. BCM Tools checks it against the renewal rules.",
        ),
        (
            "Assessor (application owner)",
            data.application_owner or data.assessor,
            "set_by",
            "Read from SCC_Rating.",
        ),
        (
            "Contributor (IT support)",
            data.contributor or data.it_support,
            "set_by",
            "Read from SCC_Rating.",
        ),
        (
            "Final category",
            data.final_category or data.computed_category or "",
            "set_by",
            "Worked out on SCC_Result. Not read on upload.",
        ),
        *_dr_question_rows(data),
    ]


DR_QUESTIONS = (
    ("DR: alternate business process (Yes/No)", "alt", "Asked when DR is not mandatory."),
    ("DR: alternate business process, description", "alt_note", "Required when Yes."),
    ("DR: business accepts running without DR (Yes/No)", "accepts", "Asked when no alternate."),
    ("DR: acceptance justification", "accept_note", "Required when Yes."),
    ("DR: accepted by (business owner)", "accepted_by", "Required when Yes."),
)
DR_LIST_ROWS = {"alt", "accepts"}


def _dr_question_rows(data: ReportData) -> list[tuple[str, object, str, str]]:
    inputs = (data.dr or {}).get("inputs") or {}
    asked = {
        "alt": (data.dr_questions or {}).get("alt"),
        "accepts": (data.dr_questions or {}).get("accepts"),
    }
    rows = []
    for label, key, use in DR_QUESTIONS:
        question = f"{asked[key]} " if asked.get(key) else ""
        rows.append((label, inputs.get(key, ""), "fill_in", f"DR Decision Tree. {question}{use}"))
    return rows


def details_sheet(
    data: ReportData, list_ranges: dict[str, str] | None = None, draft: bool = False
) -> StyledSheet:
    """The SCCA details sheet, first in the workbook: what Manage holds that the V4.2 form has
    no cell for (ref. no., code, reason, renewal date, contributor, steps without a box, the gap
    summary). Column A is the label and column B the value, which an upload reads back."""
    a, b, c = DETAILS_WIDTHS
    rows: list[list[Cell | None]] = []
    merges: list[str] = []
    heights: dict[int, float] = {}

    def add(*cells: Cell | None, merge: str | None = None, height: float | None = None) -> int:
        rows.append(list(cells))
        number = len(rows)
        if merge:
            merges.append(f"{merge.split(':')[0]}{number}:{merge.split(':')[1]}{number}")
        if height:
            heights[number] = height
        return number

    def band(text: str) -> None:
        add(Cell(text, "band"), Cell(None, "band"), Cell(None, "band"), merge="A:C", height=24)

    add(
        Cell(DETAILS_TITLE, "title"),
        Cell(None, "title"),
        Cell(None, "title"),
        merge="A:C",
        height=34,
    )
    if draft:
        add(
            Cell(DRAFT_TEXT, "draft"),
            Cell(None, "draft"),
            Cell(None, "draft"),
            merge="A:C",
            height=24,
        )
    note = "Values the SCCA Tools form has no cell for. Review notes are not included."
    add(
        Cell(note, "subtitle"),
        Cell(None, "subtitle"),
        Cell(None, "subtitle"),
        merge="A:C",
        height=22,
    )
    add(
        Cell("Yellow: fill in or check", "legend_fill_in"),
        Cell("Grey: set by BCM Tools", "legend_set_by"),
        height=22,
    )
    add()
    band("Assessment")
    add(
        Cell("Field", "head"),
        Cell("Value", "head"),
        Cell("How BCM Tools uses it", "head"),
        height=22,
    )
    for label, value, style, use in _field_rows(data):
        add(
            Cell(label, "label"),
            Cell(value, style),
            Cell(use, "note"),
            height=max(
                estimate_height(label, a * 0.85),
                estimate_height(value, b),
                estimate_height(use, c, 10),
            ),
        )

    ranges = list_ranges or {}
    yes_no: list[str] | str = ranges.get("yes_no") or ["Yes", "No"]
    dr_list_labels = {q[0] for q in DR_QUESTIONS if q[1] in DR_LIST_ROWS}
    lists: list[tuple[str, list[str] | str]] = []
    for index, row in enumerate(rows):
        first_cell = row[0].value if row and row[0] else None
        if first_cell in dr_list_labels:
            lists.append((f"B{index + 1}", yes_no))
        elif first_cell == "Reason for assessment" and ranges.get("assessment_reason"):
            lists.append((f"B{index + 1}", ranges["assessment_reason"]))

    _a3_references(data, add, band, a, b, c)
    _dr_section(data, add, band, a, b, c)

    unboxed = [signoff for signoff in data.signoffs if not signoff.excel_box]
    if unboxed:
        add()
        band("Sign-off steps not on the form")
        add(
            Cell("Step", "head"),
            Cell("Signed by", "head"),
            Cell(None, "head"),
            merge="B:C",
            height=22,
        )
        for signoff in unboxed:
            who = " · ".join(
                part for part in (signoff.name, signoff.designation, signoff.sub_dir) if part
            )
            text = f"{who or 'Not assigned'}  {signoff.stamp}".strip()
            add(
                Cell(signoff.title, "label"),
                Cell(text, "text"),
                Cell(None, "text"),
                merge="B:C",
                height=max(estimate_height(signoff.title, a), estimate_height(text, b + c)),
            )

    add()
    band("Gaps")
    for line in data.gaps or ["No gaps."]:
        add(
            Cell(None, "text"),
            Cell(line, "text"),
            Cell(None, "text"),
            merge="B:C",
            height=estimate_height(line, b + c),
        )
    return StyledSheet(
        name=DETAILS,
        rows=rows,
        widths=DETAILS_WIDTHS,
        before=RATING,
        merges=merges,
        heights=heights,
        lists=lists,
    )


def _a3_references(data: ReportData, add, band, a: float, b: float, c: float) -> None:
    """The A3 applications with their code and the final SCCA their values come from (the V4.2
    A3 sheet has one cell for the name)."""
    groups = ("upstream", "downstream")
    if not any(getattr(data, group) for group in groups):
        return
    add()
    band("A3 interdependency: application, SCCA REF. NO. and FINAL DATE")
    add(
        Cell("Application name (code)", "head"),
        Cell("SCCA REF. NO.", "head"),
        Cell("FINAL DATE", "head"),
        height=22,
    )
    for group in groups:
        for number, item in enumerate(getattr(data, group), start=1):
            name = f"{group.capitalize()} {number}: {item['system_name']}"
            ref = item["scca_ref"] or "—"
            final_date = (item["scca_final_date"] or "—") if item["scca_ref"] else "—"
            add(
                Cell(name, "label"),
                Cell(ref, "text"),
                Cell(final_date, "text"),
                height=max(estimate_height(name, a * 0.85), estimate_height(ref, b)),
            )


def _dr_section(data: ReportData, add, band, a: float, b: float, c: float) -> None:
    """The DR decision: outcome, suggested DR (Lampiran 10) and the information of the category
    (Lampiran 8). Never read on upload: the system works them out again."""
    dr = data.dr
    if not dr:
        return
    add()
    band("DR decision" + (f" · {dr['category']}" if dr["category"] else ""))
    lines: list[tuple[str, str]] = []
    if dr["note"]:
        lines.append(("Status", dr["note"]))
    if dr["mtd"]:
        lines.append(("MTD (Lampiran 8)", dr["mtd"]))
    if dr["outcome"]:
        lines += [("Outcome", dr["outcome"]), ("Reason", dr["reason"])]
    lines += list(dr["answers"])
    if dr["suggested"]:
        lines.append((dr["suggested_title"], ""))
        lines += list(dr["suggested"])
    if dr["info"]:
        lines.append(("Information (Lampiran 8)", ""))
        lines += list(dr["info"])
    for label, value in lines:
        add(
            Cell(label, "label"),
            Cell(value, "set_by" if value else "text"),
            Cell(None, "set_by" if value else "text"),
            merge="B:C",
            height=max(estimate_height(label, a), estimate_height(value, b + c)),
        )
    add(
        Cell(dr["footnote"], "note"), Cell(None, "note"), Cell(None, "note"), merge="A:C", height=22
    )


def _rating_rows(template: XlsxTemplate) -> dict[str, int]:
    """Question code -> row on SCC_Rating, read from column B of the template."""
    rows = {}
    for (sheet, ref), value in template.values.items():
        if sheet == RATING and ref.startswith("B") and isinstance(value, str):
            code = value.strip()
            if len(code) == 2 and code[0] in "CIAP" and code[1].isdigit():
                rows[code] = int(ref[1:])
    return rows


def workbook_inputs(data: ReportData, rating_rows: dict[str, int]) -> dict:
    cells: dict[tuple[str, str], object] = {}

    for attr, ref in HEADER_CELLS.items():
        cells[(RATING, ref)] = getattr(data, attr) or None

    for question in data.questions:
        row = rating_rows.get(question.code)
        if row is None:
            continue
        cells[(RATING, f"E{row}")] = question.rating_label or PLEASE_SELECT
        cells[(RATING, f"F{row}")] = question.justification or None

    for direction, (first, last) in A3_BLOCKS.items():
        items = getattr(data, direction)
        for offset, row in enumerate(range(first, last + 1)):
            item = items[offset] if offset < len(items) else None
            for column, key in A3_COLUMNS:
                value = _a3_value(key, item[key]) if item else None
                cells[(A3, f"{column}{row}")] = value

    for (kind, field), ref in RECOVERY_CELLS.items():
        cells[(RESULT, ref)] = _recovery_value(kind, field, data.recovery.get(kind, {}).get(field))
    for attr, ref in APPLICATION_CELLS.items():
        cells[(RESULT, ref)] = getattr(data, attr) or None

    cells[(RESULT, "I20")] = data.justification or None
    cells[(RESULT, "H24")] = data.override_category if data.override_type else None
    if data.cim_ref_no:
        cells[(RESULT, "J25")] = data.cim_ref_no
    cells[(SWITCHES, "B32")] = data.override_type == "upgrade"
    cells[(SWITCHES, "B33")] = data.override_type == "downgrade"

    for signoff in data.signoffs:
        if signoff.excel_box not in SIGNOFF_BOXES:
            continue
        column, name_row, designation_row, sub_dir_row = SIGNOFF_BOXES[signoff.excel_box]
        cells[(RESULT, f"{column}{name_row - 2}")] = signoff.stamp or None
        designation = signoff.designation
        if sub_dir_row is None and signoff.sub_dir:
            designation = f"{designation} ({signoff.sub_dir})" if designation else signoff.sub_dir
        cells[(RESULT, f"{column}{name_row}")] = f"Name: {signoff.name}"
        cells[(RESULT, f"{column}{designation_row}")] = f"Designation: {designation}"
        if sub_dir_row is not None:
            cells[(RESULT, f"{column}{sub_dir_row}")] = f"Sub Dir/ Dir: {signoff.sub_dir}"
    return cells


def _a3_value(key: str, value: str) -> object:
    if not value:
        return None
    if key == "rto":
        return hours_text(value)
    if key == "dr_capacity":
        return percent_number(value)
    return value


def _recovery_value(kind: str, field: str, value: str | None) -> object:
    if value is None or value == "":
        return None
    if field in PERCENT_FIELDS or (field == "dr_capacity" and kind in PERCENT_DR_KINDS):
        return percent_number(value)
    if field in HOUR_FIELDS:
        return hours_text(value)
    return value
