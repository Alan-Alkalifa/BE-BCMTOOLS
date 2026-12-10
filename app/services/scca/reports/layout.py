"""Where things sit in the SCCA Tools workbook that BCM Tools builds.

The question codes (C1..P4) and the eight sign-off boxes are fixed in every configuration
version, so every version uses the V4.2 positions. The map is written into each workbook (the
very hidden `_meta` sheet) with the version it was built from; the upload reader checks it.
A workbook without `_meta` (made before 10 Dec 2026, or the official V4.2 form) is read with
the same positions.
"""

from __future__ import annotations

import json

from . import excel

META = "_meta"
LISTS = "Lists"
CONFIGURATION = "Configuration"
BUILDER_VERSION = 1

# SCC_Rating: question code -> row (V4.2).
RATING_ROWS = {
    **{f"C{n}": 11 + n for n in range(1, 6)},
    **{f"I{n}": 19 + n for n in range(1, 6)},
    **{f"A{n}": 27 + n for n in range(1, 5)},
    **{f"P{n}": 35 + n for n in range(1, 5)},
}
# Guide columns on SCC_Rating, by rating.
GUIDE_COLUMNS = {5: "G", 4: "H", 3: "I", 2: "J", 1: "K"}
# SCC_Result: the step title of each sign-off box sits three rows above the name.
TITLE_OFFSET = 3


def input_cells() -> dict[str, list[str]]:
    """Sheet -> the cells a user fills in (left editable when the sheets are protected)."""
    rating = list(excel.HEADER_CELLS.values())
    for row in RATING_ROWS.values():
        rating += [f"E{row}", f"F{row}"]
    a3 = [f"B{first}:J{last}" for first, last in excel.A3_BLOCKS.values()]
    result = [
        ref for (kind, _field), ref in excel.RECOVERY_CELLS.items() if kind != "cimbn_standard"
    ]
    result += list(excel.APPLICATION_CELLS.values())
    result += ["I20", "H24", "J25"]
    for column, name_row, designation_row, sub_dir_row in excel.SIGNOFF_BOXES.values():
        result += [f"{column}{name_row - 2}", f"{column}{name_row}", f"{column}{designation_row}"]
        if sub_dir_row:
            result.append(f"{column}{sub_dir_row}")
    return {
        excel.RATING: rating,
        excel.A3: a3,
        excel.RESULT: result,
        excel.SWITCHES: ["B32", "B33"],
    }


def cell_map() -> dict:
    """The positions the upload reader uses, as written to `_meta`."""
    return {
        "header": excel.HEADER_CELLS,
        "rating_rows": RATING_ROWS,
        "rating_cells": {"rating": "E", "justification": "F"},
        "a3_blocks": {key: list(value) for key, value in excel.A3_BLOCKS.items()},
        "a3_columns": dict(excel.A3_COLUMNS),
        "recovery": {f"{kind}.{field}": ref for (kind, field), ref in excel.RECOVERY_CELLS.items()},
        "application": excel.APPLICATION_CELLS,
        "override": {"justification": "I20", "category": "H24", "ref_no": "J25"},
        "switches": {"upgrade": "B32", "downgrade": "B33"},
        "signoff_boxes": {str(box): list(cells) for box, cells in excel.SIGNOFF_BOXES.items()},
    }


def meta_rows(version_code: str, status: str, config_hash: str, kind: str) -> list[list]:
    """The `_meta` sheet: key in column A, value in column B."""
    return [
        ["key", "value"],
        ["builder", "BCM Tools SCCA workbook"],
        ["builder_version", BUILDER_VERSION],
        ["version", version_code],
        ["status", status],
        ["config_hash", config_hash],
        ["kind", kind],
        ["cell_map", json.dumps(cell_map(), separators=(",", ":"))],
    ]


def read_meta(book) -> dict[str, str] | None:
    """The `_meta` values of an openpyxl workbook, or None when it has none."""
    if META not in book.sheetnames:
        return None
    sheet = book[META]
    values = {}
    for row in sheet.iter_rows(min_row=2, max_col=2, values_only=True):
        if row[0]:
            values[str(row[0])] = "" if row[1] is None else str(row[1])
    return values
