"""Where everything is in the BIA workbook (Template BIA Ver 2.4, `templates/bianca_bia_v2_4.xlsx`).

The template BIANCA gives out IS that workbook: its sheets, formulas, notes and drop-downs, with
the drop-down lists refreshed from the database on every download (template.py). This module
is the one cell map, read by the template builder and by the upload reader, so what is written
and what is read back can't drift apart. To use a newer workbook, replace the file and check
the cells below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ...models.bianca import constants as c

TEMPLATE_PATH = Path(__file__).parent / "templates" / "bianca_bia_v2_4.xlsx"
TEMPLATE_ID = "BIANCA-BIA-TEMPLATE"
TEMPLATE_VERSION = "2.4"

SIGN = "Sign Off Page"
RA = "RA Questionaire"  # the workbook's spelling
P1 = "Part 1 Impact Assessment"
P2A = "Part 2a Identify IT Dependency"
P2B = "Pt2b Identify Non-IT Dependency"
P3 = "Part 3 Recovery Strategies "  # with the workbook's trailing space
P4 = "Part 4 Critical Timings"
# The hidden list sheets the drop-downs read, refreshed from the database on download.
OFFICES = "MST_Office Location"
APPS = "App. Systems"
MTD_TIME = "MST_MTD Time"
CATEGORY = "BIA Category"
GROUPS = "Master Group"
FREQUENCY = "MST Frecuency"
META = "BIANCA"
NEEDED_SHEETS = (SIGN, RA, P1, P2A, P2B, P3, P4)

# --- BIANCA (hidden, added on download): what marks the file as BIANCA's template ----------
META_ROWS = (
    "template", "version", "directorate", "sub directorate", "group", "generated at",
    "config_version_id", "config_version",
)  # fmt: skip

# --- Sign Off Page ---------------------------------------------------------------------------
# The organisation: written on download (and read when the file has no BIANCA sheet).
ORG_CELLS = {"directorate": "D7", "sub_directorate": "D8", "org_group": "G8"}
# field -> (cell, kind): text | long | location | yesno
SIGN_CELLS: dict[str, tuple[str, str]] = {
    "group_description": ("D10", "long"),
    "main_location_id": ("G12", "location"),
    "main_floor": ("G13", "text"),
    "alt_location_id": ("G17", "location"),
    "alt_floor": ("G18", "text"),
    "recovery_strategy": ("D20", "long"),
    "bcm_coordinator": ("D22", "text"),
    "bcm_coordinator_phone": ("G21", "text"),
    "bcm_coordinator_nik": ("D23", "text"),
    "bcm_coordinator_email": ("G23", "text"),
    "bcm_alternate": ("D24", "text"),
    "bcm_alternate_phone": ("G24", "text"),
    "bcm_alternate_nik": ("D25", "text"),
    "bcm_alternate_email": ("G25", "text"),
    "ra_considers_bc": ("G26", "yesno"),
    "ra_tools": ("G28", "long"),
    "ra_controls_included": ("G29", "yesno"),
    "ra_justification": ("G31", "long"),
}
# The workbook has one building box per location; BIANCA adds the floor in the box below it.
FLOOR_CELLS = ("G13", "G18")
BUILDING_CELLS = ("G12", "G17")
FLOOR_LABEL = "Nama Gedung (kotak oranye) dan Lantai (kotak di bawahnya)"
FLOOR_LABEL_CELLS = ("G11", "G16")
YES_NO_CELLS = ("G26", "G29")

# --- RA Questionaire: head count per grade in E (E13 is the "Non-executive" heading) ----------
RA_GRADE_CELLS = {
    "staff_senior": "E10",
    "staff_middle": "E11",
    "staff_manager": "E12",
    "staff_non_staff": "E14",
    "staff_others": "E15",
}
RA_COMPLETED_CELL = "G17"
# "Others (Please Specify)": the workbook has no box for who the others are, so the label cell
# is overwritten with them (anything but the label itself is read as the note).
RA_OTHERS_NOTE_CELL = "D15"
RA_OTHERS_LABEL = "Others (Please Specify)"

# --- Part 1: two rows per function (A: loss and regulatory score, B: customer score) --------
P1_FIRST_ROW = 10
P1_NAME_COL = "C"
P1_LOSS_COLS = tuple("DEFGHIJK")
P1_SCORE_COLS = tuple("MNOPQRST")
P1_SUGGESTED_COL = "U"
NOTE_CELLS = {
    "loss_formula": (P1, "B73"),
    "justification_regulatory": (P1, "L73"),
    "justification_customer": (P1, "L75"),
    "justification_rto": (P2A, "B132"),
    "justification_dependency": (P2B, "B131"),
}


def p1_row(index: int) -> int:
    """Part 1, row A of function `index` (0-based); row B is the next."""
    return P1_FIRST_ROW + 2 * index


# --- Part 2a and Part 2b: four rows per function -------------------------------------------
P2A_FIRST_ROW = 10
P2B_FIRST_ROW = 9
P2A_EXPECTED_COL = "E"
# A row is either a system of the list (G..N) or one typed under Others (O..V).
P2A_LISTED = {
    "application": "G",
    "workaround": "J",
    "backlog_hours": "K",
    "system_usage": "M",
    "gaps": "N",
}
P2A_OTHERS = {
    "application_name": "O",
    "rto": "P",
    "rpo": "Q",
    "workaround": "R",
    "backlog_hours": "S",
    "system_usage": "U",
    "gaps": "V",
}
P2B_CAPACITY_COL = "D"
P2B_COLS = {
    f"{side}_{field}": column
    for side, columns in (("up", "FGHIJK"), ("down", "LMNOPQ"))
    for field, column in zip(
        ("name", "capacity", "mtd", "sla", "outsourced", "material"), columns, strict=True
    )
}


def p2a_row(index: int, slot: int = 0) -> int:
    """The template's row (four a function); an export or a filled workbook may have more."""
    return P2A_FIRST_ROW + index * c.IT_SLOTS + slot


def p2b_row(index: int, slot: int = 0) -> int:
    return P2B_FIRST_ROW + index * c.DEPENDENCY_SLOTS + slot


# A function's block in Part 2a / Pt2b has four rows in the template and grows with its IT systems
# or upstreams / downstreams (MoM 8 Dec): an export inserts the rows, and so may whoever fills
# the workbook in Excel. The blocks are found by the defined names on their first row, which
# Excel moves with the rows; the sheet's justification box comes three rows after the last block.
BLOCK_NAMES = {P2A: "MTD_{}", P2B: "Planned_Capacity{}"}
NOTE_NAMES = {P2A: "Justification_RTO", P2B: "Planned_Capacity_Justification_Section"}
NOTE_GAP = 3
_NAMED_ROW = re.compile(r"!\$?[A-Z]{1,3}\$?(\d+)$")


SLOTS = {P2A: c.IT_SLOTS, P2B: c.DEPENDENCY_SLOTS}
FIRST_ROWS = {P2A: P2A_FIRST_ROW, P2B: P2B_FIRST_ROW}


@dataclass(frozen=True)
class Blocks:
    """The first row and the number of rows of each function's block on Part 2a or Pt2b."""

    sheet: str
    starts: tuple[int, ...]
    sizes: tuple[int, ...]

    def row(self, index: int, slot: int = 0) -> int:
        return self.starts[index] + slot

    def rows(self, index: int) -> range:
        return range(self.starts[index], self.starts[index] + self.sizes[index])

    @property
    def last_row(self) -> int:
        return self.starts[-1] + self.sizes[-1] - 1


def template_blocks(sheet: str, sizes: list[int] | None = None) -> Blocks:
    """The blocks of `sheet` with these sizes (the template's four rows when left out)."""
    sizes = sizes or [SLOTS[sheet]] * c.MAX_FUNCTIONS
    starts, at = [], FIRST_ROWS[sheet]
    for size in sizes:
        starts.append(at)
        at += size
    return Blocks(sheet, tuple(starts), tuple(sizes))


def named_row(reference: str | None) -> int | None:
    """The row a defined name points at ("'Part 2a ...'!$E$10" -> 10), None if it's broken."""
    match = _NAMED_ROW.search((reference or "").strip()) if reference else None
    return int(match.group(1)) if match and "#REF" not in reference.upper() else None  # type: ignore[union-attr]


def blocks_from_names(sheet: str, names: dict[str, str | None]) -> Blocks:
    """The blocks of a filled workbook, from its defined names (name -> reference). A workbook
    whose names don't make sense is read as the template is laid out."""
    starts = [
        named_row(names.get(BLOCK_NAMES[sheet].format(i + 1))) for i in range(c.MAX_FUNCTIONS)
    ]
    note = named_row(names.get(NOTE_NAMES[sheet]))
    if any(start is None for start in starts) or note is None:
        return template_blocks(sheet)
    ends = [*starts[1:], note - NOTE_GAP + 1]
    sizes = [end - start for start, end in zip(starts, ends, strict=True)]  # type: ignore[operator]
    if any(size < 1 for size in sizes):
        return template_blocks(sheet)
    return Blocks(sheet, tuple(starts), tuple(sizes))  # type: ignore[arg-type]


def note_ref(sheet: str, blocks: Blocks) -> str:
    """The justification box of Part 2a / Pt2b, below its blocks."""
    _sheet, ref = NOTE_CELLS[_NOTE_FIELDS[sheet]]
    return f"{ref.rstrip('0123456789')}{blocks.last_row + NOTE_GAP}"


_NOTE_FIELDS = {P2A: "justification_rto", P2B: "justification_dependency"}


# --- Part 3 and Part 4: one row per function -----------------------------------------------
P3_FIRST_ROW = 10
P3_COLS = {
    "total_staff": "G",
    "staff_required": "H",
    "recovery_level": "I",
    "prioritization_strategy": "J",
    "outstanding_strategy": "K",
    "alt_site_strategy": "L",
    "seats_current": "M",
    "seats_required": "N",
    "res_pc": "O",
    "res_phone": "P",
    "res_fax": "Q",
    "res_copier": "R",
    "res_others": "S",
    "vital_record": "T",
    "vital_record_location": "U",
}
P4_FIRST_ROW = 8
P4_COLS = {
    "description": "D",
    "frequency": "E",
    "critical_timings": "F",
    "critical_activity": "G",
}

# --- The list sheets refreshed on download -------------------------------------------------
# MST_Office Location: from row 4, B no, C "Name (CODE)", D address, E kind, F remarks.
OFFICES_FIRST_ROW = 4
# App. Systems: from row 6 (NA first), B "Name (CODE)", C name, D category, E RTO, F RPO.
APPS_FIRST_ROW = 6
SYSTEM_NA = "NA"

# --- the "More" sheets of the exports of 7 Dec (read back only; exports now grow the blocks) --
# One IT system, or one upstream and downstream, a row, with the function's number (Part 1,
# column B) in column A.
P2A_MORE = "Part 2a More IT Dependency"
P2B_MORE = "Pt2b More Non-IT Dependency"
MORE_FIRST_ROW = 4
MORE_LAST_ROW = 3 + 30 * 50  # every function at the web's limit
P2A_MORE_COLS = {
    "function": "A",
    "function_name": "B",
    "application": "C",
    "application_name": "D",
    "rto": "E",
    "rpo": "F",
    "workaround": "G",
    "backlog_hours": "H",
    "system_usage": "I",
    "gaps": "J",
}
_DEP_FIELDS = ("name", "capacity", "mtd", "sla", "outsourced", "material")
P2B_MORE_COLS = {
    "function": "A",
    "function_name": "B",
    **{
        f"{side}_{field}": column
        for side, columns in (("up", "CDEFGH"), ("down", "IJKLMN"))
        for field, column in zip(_DEP_FIELDS, columns, strict=True)
    },
}
# The lists of the BIA configuration (Administration > BIA configuration), each a column of a
# list sheet from `first row`: (sheet, column, first row, configuration list).
CONFIG_LISTS = (
    ("MST_MTD Time", "C", 4, "SUGGESTED_MTD"),
    ("MST_MTD Time", "D", 4, "EXPECTED_MTD"),  # Part 2a, Expected MTD
    ("MST_MTD Time", "E", 4, "DEPENDENCY_MTD"),  # Part 2b, upstream / downstream MTD
    ("MST_Generic Value", "E", 4, "GENERIC_VALUES"),
    ("MST_Generic Value", "F", 4, "UPSTREAM_CAPACITY"),
    ("MST_Generic Value", "G", 4, "DOWNSTREAM_CAPACITY"),
    ("MST_Generic Value", "H", 4, "EXPECTED_SUPPORT_CAPACITY"),
    ("MST_Generic Value", "I", 4, "PERCENTAGES"),  # planned capacity of each function
    ("MST System Usage", "C", 4, "SYSTEM_USAGE"),
    ("MST Recovery Strategy", "C", 4, "ALT_SITE_STRATEGIES"),
    ("MST Frecuency", "A", 2, "FREQUENCIES"),
)
# BIA Category: from row 3, B the MTD, C its category.
CATEGORY_FIRST_ROW = 3
# Master Group: from row 2, A the groups (upstream / downstream names).
GROUPS_FIRST_ROW = 2
