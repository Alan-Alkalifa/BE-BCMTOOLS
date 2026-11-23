"""Where everything is in the BIANCA workbook.

One place, read by the template builder (template.py) and by the upload reader, so what is
written and what is read back can't drift apart. Sheet and header texts are also what tells an
upload is the BIANCA template, whatever the file is called.
"""

from __future__ import annotations

from openpyxl.utils import get_column_letter as letter

from ...models.bianca import constants as c

TEMPLATE_ID = "BIANCA-BIA-TEMPLATE"
TEMPLATE_VERSION = "1.1"

SIGN = "Sign Off Page"
RA = "RA Questionnaire"
P1 = "Part 1 Impact"
P2A = "Part 2a IT Dependency"
P2B = "Part 2b Non-IT Dependency"
P3 = "Part 3 Recovery"
P4 = "Part 4 Critical Timings"
CATEGORY = "BIA Category"
LISTS = "Lists"
META = "BIANCA"
NEEDED_SHEETS = (SIGN, RA, P1, P2A, P2B, P3, P4, CATEGORY, LISTS, META)

# --- Details sheet (hidden): what marks the file as the template ---------------------------
META_ROWS = ("template", "version", "directorate", "sub directorate", "group", "generated at")

# --- Sign Off Page: label in B, the answer in D --------------------------------------------
SIGN_FIRST_ROW = 5
SIGN_FIELDS: list[tuple[str, str, str]] = [
    # (field, label, kind): kind is text | long | location | yesno | locked
    ("directorate", "Directorate", "locked"),
    ("sub_directorate", "Sub Directorate", "locked"),
    ("org_group", "Group", "locked"),
    ("group_description", "Group description", "long"),
    ("main_location_id", "Main location", "location"),
    ("main_floor", "Main location floor", "text"),
    ("alt_location_id", "Alternate location", "location"),
    ("alt_floor", "Alternate location floor", "text"),
    ("recovery_strategy", "Recovery strategy", "long"),
    ("bcm_coordinator", "BCM Coordinator name", "text"),
    ("bcm_coordinator_nik", "BCM Coordinator NIK", "text"),
    ("bcm_coordinator_phone", "BCM Coordinator phone", "text"),
    ("bcm_coordinator_email", "BCM Coordinator email", "text"),
    ("bcm_alternate", "Alternate BCM Coordinator name", "text"),
    ("bcm_alternate_nik", "Alternate BCM Coordinator NIK", "text"),
    ("bcm_alternate_phone", "Alternate BCM Coordinator phone", "text"),
    ("bcm_alternate_email", "Alternate BCM Coordinator email", "text"),
    ("ra_considers_bc", "Does the risk assessment consider business continuity?", "yesno"),
    ("ra_tools", "Risk assessment tools (if yes)", "long"),
    ("ra_controls_included", "Are the controls included in the risk assessment?", "yesno"),
    (
        "ra_justification",
        "Justification (if neither of the two above is Yes)",
        "long",
    ),
    ("loss_formula", "Part 1: Formula for Calculating Potential Financial Loss", "long"),
    ("justification_regulatory", "Part 1: justification of the regulatory scores", "long"),
    ("justification_customer", "Part 1: justification of the customer scores", "long"),
    ("justification_rto", "Part 2a: justification when an RTO reaches the Expected MTD", "long"),
    ("justification_dependency", "Part 2b: justification of a lower capacity / longer MTD", "long"),
]
SIGN_LABEL_COL, SIGN_VALUE_COL = "B", "D"


def sign_row(field: str) -> int:
    names = [name for name, _, _ in SIGN_FIELDS]
    return SIGN_FIRST_ROW + names.index(field)


# --- RA Questionnaire: head count per grade in D, total in D10 (=SUM) ----------------------
RA_FIRST_ROW = 5
RA_GRADE_ROWS = {name: RA_FIRST_ROW + i for i, name in enumerate(c.STAFF_GRADES)}
RA_OTHERS_NOTE = "E9"
RA_TOTAL_ROW = RA_FIRST_ROW + len(c.STAFF_GRADES)
RA_COMPLETED_ROW = RA_TOTAL_ROW + 1
RA_VALUE_COL = "D"

# --- Part 1: one row per function ----------------------------------------------------------
P1_HEADER_ROW = 8
P1_FIRST_ROW = 9
P1_LAST_ROW = P1_FIRST_ROW + c.MAX_FUNCTIONS - 1
P1_TOTAL_ROW = P1_LAST_ROW + 1
P1_NAME_COL = 2
P1_LOSS_COL = 3  # C:J
P1_REG_COL = P1_LOSS_COL + len(c.PERIODS)  # K:R
P1_CUST_COL = P1_REG_COL + len(c.PERIODS)  # S:Z
P1_SUGGESTED_COL = P1_CUST_COL + len(c.PERIODS)  # AA

# --- Part 2a / 2b: four rows per function --------------------------------------------------
BLOCK_FIRST_ROW = 8


def block_row(index: int, slot: int = 0) -> int:
    """Sheet row of function `index` (0-based), slot `slot` (0-based) in Part 2a / 2b."""
    return BLOCK_FIRST_ROW + index * c.IT_SLOTS + slot


P2A_COLS = {
    "name": 2,  # formula: the function's name
    "expected_mtd": 3,
    "category": 4,  # formula: VLOOKUP
    "application": 5,  # "Name (CODE)", "Others" or "NA"
    "rto": 6,  # formula: the master's
    "rpo": 7,  # formula: the master's
    "workaround": 8,
    "backlog_hours": 9,
    "system_usage": 10,
    "gaps": 11,
    "other_name": 12,
    "other_rto": 13,
    "other_rpo": 14,
    "daat": 15,  # worked out by BIANCA after the upload
}
P2B_COLS = {
    "name": 2,
    "planned_capacity": 3,
    **{
        f"{side}_{field}": 4 + 6 * s + f
        for s, side in enumerate(("up", "down"))
        for f, field in enumerate(("name", "capacity", "mtd", "sla", "outsourced", "material"))
    },
}

# --- Part 3 and Part 4: one row per function ------------------------------------------------
ONE_ROW_FIRST = 8
P3_FIELDS = [
    ("total_staff", "Total staff"),
    ("staff_required", "Staff required"),
    ("recovery_level", "Recovery level"),
    ("prioritization_strategy", "Prioritization strategy"),
    ("outstanding_strategy", "Outstanding strategy"),
    ("alt_site_strategy", "Alternate site strategy"),
    ("seats_current", "Current seats"),
    ("seats_required", "Seats required"),
    ("res_pc", "PC"),
    ("res_phone", "Phone"),
    ("res_fax", "Fax"),
    ("res_copier", "Copier"),
    ("res_others", "Other resources"),
    ("vital_record", "Vital records"),
    ("vital_record_location", "Vital records location"),
]
P4_FIELDS = [
    ("description", "Function description"),
    ("frequency", "Frequency"),
    ("critical_timings", "Critical timings"),
    ("critical_activity", "Critical activity"),
]
ONE_ROW_NAME_COL = 2
ONE_ROW_FIRST_FIELD_COL = 3


def one_row_cols(fields) -> dict[str, int]:
    return {name: ONE_ROW_FIRST_FIELD_COL + i for i, (name, _) in enumerate(fields)}


def col(number: int) -> str:
    return letter(number)


# --- Lists sheet: the drop-down sources (applications and locations come from the DB) --------
LISTS_APP_COLS = ("A", "B", "C")  # label, RTO, RPO
LISTS_LOCATION_COL = "E"
LISTS_FIXED = {  # name -> column; the values are written from row 2
    "yes_no": "G",
    "suggested_mtd": "H",
    "expected_mtd": "I",
    "dependency_mtd": "J",
    "percentages": "K",
    "capacity": "L",
    "system_usage": "M",
    "alt_site": "N",
    "frequency": "O",
    "scores": "P",
    "downstream_capacity": "Q",
    "expected_support_capacity": "R",
    "groups": "S",
}
SYSTEM_OTHERS, SYSTEM_NA = "Others", "NA"


def for_config(cfg):
    """Request-local layout; never mutate module globals across concurrent uploads."""
    from types import SimpleNamespace

    values = {k: v for k, v in globals().items() if k.isupper()}
    values.update(col=col, sign_row=sign_row, one_row_cols=one_row_cols)
    grades = [g for g in cfg.GRADES if g["active"]]
    rows = {g["code"]: RA_FIRST_ROW + i for i, g in enumerate(grades)}
    count = len(cfg.PERIODS)
    values.update(
        RA_GRADE_ROWS=rows,
        RA_TOTAL_ROW=RA_FIRST_ROW + len(grades),
        RA_COMPLETED_ROW=RA_FIRST_ROW + len(grades) + 1,
        RA_OTHERS_NOTE=f"E{rows.get('staff_others', RA_FIRST_ROW)}",
        P1_LAST_ROW=P1_FIRST_ROW + cfg.MAX_FUNCTIONS - 1,
        P1_TOTAL_ROW=P1_FIRST_ROW + cfg.MAX_FUNCTIONS,
        P1_REG_COL=P1_LOSS_COL + count,
        P1_CUST_COL=P1_LOSS_COL + 2 * count,
        P1_SUGGESTED_COL=P1_LOSS_COL + 3 * count,
        block_row=lambda index, slot=0: BLOCK_FIRST_ROW + index * cfg.IT_SLOTS + slot,
        dependency_block_row=lambda index, slot=0: (
            BLOCK_FIRST_ROW + index * cfg.DEPENDENCY_SLOTS + slot
        ),
    )
    return SimpleNamespace(**values)
