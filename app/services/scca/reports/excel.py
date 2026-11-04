"""Excel report: the SCCA Tools V4.2 workbook filled with a saved assessment.

The template is the official workbook (`templates/scca_tools_v4_2.xlsx`). Only its input
cells are written; the Computation, Formula and SCC_Result formulas are kept, so the file
calculates exactly like the workbook BCM hands out. To use a newer workbook, replace the
template and check the cell map below.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from ....models import SccaAssessment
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
    return render_excel(build_report_data(assessment))


def render_excel(data: ReportData) -> bytes:
    template = load_template()
    return template.fill(
        workbook_inputs(data, _rating_rows(template)), {DETAILS: details_rows(data)}
    )


DETAILS = "SCCA details"


def details_rows(data: ReportData) -> list[list[object]]:
    """The SCCA details sheet: what Manage holds that the V4.2 form has no cell for (ref. no.,
    code, reason, renewal date, contributor, steps without a box, the gap summary)."""
    rows: list[list[object]] = [
        ["SCCA details (BCM Tools)", ""],
        ["", "Values the SCCA Tools form has no cell for. Review notes are not included."],
        [],
        ["SCCA ref. no.", data.ref_no or "Draft"],
        ["Configuration version", data.formula_version],
        ["Status", data.status.replace("_", " ").capitalize()],
        ["Application code", data.application_code],
        ["Application name", data.application_name],
        ["Reason for assessment", data.assessment_reason],
        ["Assessment date", format_date(data.assessment_date)],
        ["Renewal (due) date", format_date(data.due_date)],
        ["Assessor (application owner)", data.application_owner or data.assessor],
        ["Contributor (IT support)", data.contributor or data.it_support],
        ["Final category", data.final_category or data.computed_category or ""],
    ]
    unboxed = [signoff for signoff in data.signoffs if not signoff.excel_box]
    if unboxed:
        rows += [[], ["Sign-off steps not on the form", ""]]
        for signoff in unboxed:
            who = " · ".join(
                part for part in (signoff.name, signoff.designation, signoff.sub_dir) if part
            )
            rows.append([signoff.title, f"{who or 'Not assigned'}  {signoff.stamp}".strip()])
    rows += [[], ["Gaps", ""]]
    rows += [["", line] for line in data.gaps] or [["", "No gaps."]]
    return rows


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
