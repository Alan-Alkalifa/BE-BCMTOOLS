"""A BIA written into the BIA workbook (Template BIA Ver 2.4): the same file the template download
gives (template.py, its lists refreshed from the database), with the BIA's answers in the cells
the upload reader reads (layout.py). The workbook's look, formulas and drop-downs are left as
they are, so the file reads back as an upload.

The whole BIA, or some of its functions: those go into the workbook's function rows in their
order (Function 1, 2, ...), with the Sign Off Page and the RA Questionnaire as they are. A
function with more than four IT systems or rows of upstreams / downstreams gets as many rows in
its block of Part 2a / Pt2b (MoM 8 Dec), inserted as Excel inserts them (workbook_rows.py).
"""

from __future__ import annotations

import re
from decimal import Decimal

from ...errors import ValidationFailed
from ...models import BiancaAssessment, BiancaFunction
from ...models.bianca import constants as c
from ..reports.xlsx_editor import XlsxPackage
from . import config, lookups, template, workbook_rows
from . import layout as L

MIME_TYPE = template.MIME_TYPE


def _location_label(location_id: int | None, mode: str | None, cfg) -> str | None:
    """Match the office choices in the workbook, including BIA-only location types."""
    if mode == "work_from_home":
        return cfg.OFFICE_LOCATION_LABELS[mode]
    place = lookups.location_by_id(location_id) if location_id else None
    label = lookups.location_dict(place)["label"] if place else None
    if mode == "hyspace":
        hyspace = cfg.OFFICE_LOCATION_LABELS[mode]
        return f"{hyspace}: {label}" if label else hyspace
    return label


def _application_label(row) -> str | None:
    """A system as the workbook's App. Systems list names it ("Name (CODE)"), or NA."""
    if row.application_id:
        app = lookups.application_by_id(row.application_id)
        if app is not None:
            return lookups.application_dict(app)["label"]
    return row.application_name


def _yes_no(value: bool | None) -> str | None:
    return None if value is None else ("Yes" if value else "No")


def _number(value):
    """A number as a number (Excel adds and compares them), anything else as it is."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"-?\d+(\.\d+)?", text):
            number = float(text)
            return int(number) if number.is_integer() else number
        return text or None
    return value


def _dependency_note(bia: BiancaAssessment, functions: list[BiancaFunction]) -> str | None:
    """Part 2b's one box (B131): the sheet's justification, then each upstream's and
    downstream's own, as justified on the web."""
    lines = [bia.justification_dependency.strip()] if bia.justification_dependency else []
    for number, fn in enumerate(functions, 1):
        for side, label in (("up", "Upstream"), ("down", "Downstream")):
            for row in fn.dependencies:
                text = getattr(row, f"{side}_justification")
                if text and text.strip():
                    name = getattr(row, f"{side}_name") or "?"
                    lines.append(f"Function {number} ({fn.name}), {label} {name}: {text.strip()}")
    return "\n".join(lines) or None


def _attestation_block(
    heading: str, role_label: str, name: str | None, title: str | None, when
) -> str:
    date_text = when.strftime("%d %b %Y") if when else ""
    sig_line = "tanda tangan di sini" + ("-" * 79)
    return (
        f"{heading}\n\n"
        f"{sig_line}\n"
        f"Nama ({role_label}): {name or ''}\n"
        f"Jabatan: {title or ''}\n"
        f"Tanggal: {date_text}"
    )


def _grow(package: XlsxPackage, functions: list[BiancaFunction]) -> dict[str, L.Blocks]:
    """Room in Part 2a / Pt2b for every IT system and row of upstreams / downstreams: a block
    with more than four gets the rows it needs, below its own (from the last function up, so the
    rows above stay where the template has them)."""
    blocks = {}
    for sheet, counts in (
        (L.P2A, [len(fn.it_dependencies) for fn in functions]),
        (L.P2B, [len(fn.dependencies) for fn in functions]),
    ):
        slots = L.SLOTS[sheet]
        template_rows = L.template_blocks(sheet)
        sizes = [slots] * c.MAX_FUNCTIONS
        for index, count in enumerate(counts):
            sizes[index] = max(slots, count)
        for index in reversed(range(len(counts))):
            extra = sizes[index] - slots
            if extra:
                last = template_rows.row(index, slots - 1)
                workbook_rows.insert_rows(package, sheet, last, extra)
        blocks[sheet] = L.template_blocks(sheet, sizes)
    return blocks


def _header(
    package: XlsxPackage,
    bia: BiancaAssessment,
    functions: list[BiancaFunction],
    cfg,
    blocks: dict[str, L.Blocks],
):
    sign = package.sheet(L.SIGN)
    for name, (ref, kind) in L.SIGN_CELLS.items():
        value = getattr(bia, name)
        if kind == "yesno":
            value = _yes_no(value)
        elif kind == "location":
            mode = getattr(bia, name.removesuffix("_id") + "_mode")
            value = _location_label(value, mode, cfg)
        elif name.endswith("_phone") and getattr(bia, f"{name}_2", None):
            # The additional phone is the one that works (the workbook has one box).
            value = getattr(bia, f"{name}_2")
        sign.set(ref, value or None)
    signoffs = {s.role: s for s in bia.signoffs}
    created_by = bia.created_by.display_name if bia.created_by else None
    maker_name = bia.bcm_coordinator or created_by
    maker_title = "BCM Coordinator / RTF" if maker_name else None
    sign.set(
        "D44",
        _attestation_block(
            "Dibuat oleh:", "BCM Coordinator/ RTF", maker_name, maker_title, bia.submitted_at
        ),
    )
    for role, cell, heading, role_label in (
        ("group_head", "F44", "Mengetahui:", "Group Head/ IMT"),
        ("head_of", "D46", "Disetujui oleh:", "Head of"),
        ("bcm_head", "F46", "Diterima oleh:", "BCM Head"),
    ):
        s = signoffs.get(role)
        signer_name = (s.name or (s.user.display_name if s.user else None)) if s else None
        signer_title = (
            (s.designation or role_label)
            if s and s.status == "approved"
            else (f"Pending ({role_label})" if s and s.status == "pending" else None)
        )
        sign.set(
            cell,
            _attestation_block(
                heading, role_label, signer_name, signer_title, s.decided_at if s else None
            ),
        )
    ra = package.sheet(L.RA)
    counts = bia.personnel_counts or {}
    for name, ref in L.RA_GRADE_CELLS.items():
        value = counts.get(name, getattr(bia, name, None))
        ra.set(ref, value if value is not None else None)
    note = (bia.personnel_notes or {}).get("staff_others") or getattr(
        bia, "staff_others_note", None
    )
    if note:
        ra.set(L.RA_OTHERS_NOTE_CELL, f"{L.RA_OTHERS_LABEL}: {note}")
    ra.set(L.RA_COMPLETED_CELL, _yes_no(bia.ra_completed))
    for name, (sheet, ref) in L.NOTE_CELLS.items():
        value = (
            _dependency_note(bia, functions)
            if name == "justification_dependency"
            else getattr(bia, name)
        )
        if sheet in blocks:  # below the blocks, which may have grown
            ref = L.note_ref(sheet, blocks[sheet])
        package.sheet(sheet).set(ref, value or None)


def _function(
    package: XlsxPackage, fn: BiancaFunction, index: int, blocks: dict[str, L.Blocks]
) -> None:
    p1 = package.sheet(L.P1)
    row = L.p1_row(index)
    p1.set(f"{L.P1_NAME_COL}{row}", fn.name)
    for values, columns, at in (
        (fn.loss, L.P1_LOSS_COLS, row),
        (fn.regulatory_scores, L.P1_SCORE_COLS, row),
        (fn.customer_scores, L.P1_SCORE_COLS, row + 1),
    ):
        padded = (list(values or []) + [None] * len(columns))[: len(columns)]
        for column, value in zip(columns, padded, strict=True):
            p1.set(f"{column}{at}", value)
    p1.set(f"{L.P1_SUGGESTED_COL}{row}", fn.suggested_mtd)

    p2a = package.sheet(L.P2A)
    p2a.set(f"{L.P2A_EXPECTED_COL}{blocks[L.P2A].row(index)}", fn.expected_mtd)
    for slot, dep in enumerate(fn.it_dependencies):
        r = blocks[L.P2A].row(index, slot)
        it_values = _it_values(dep)
        columns = L.P2A_OTHERS if dep.is_other else L.P2A_LISTED
        for key, column in columns.items():
            p2a.set(f"{column}{r}", _number(it_values.get(key)))

    p2b = package.sheet(L.P2B)
    p2b.set(f"{L.P2B_CAPACITY_COL}{blocks[L.P2B].row(index)}", fn.planned_capacity)
    for slot, dep in enumerate(fn.dependencies):
        r = blocks[L.P2B].row(index, slot)
        for key, column in L.P2B_COLS.items():
            p2b.set(f"{column}{r}", getattr(dep, key))

    for sheet_name, first, columns in (
        (L.P3, L.P3_FIRST_ROW, L.P3_COLS),
        (L.P4, L.P4_FIRST_ROW, L.P4_COLS),
    ):
        sheet = package.sheet(sheet_name)
        for key, column in columns.items():
            sheet.set(f"{column}{first + index}", _number(getattr(fn, key)))


def _it_values(dep) -> dict:
    """An IT system as the workbook writes it: a system of the list by its label, another one by
    its name with its RTO and RPO."""
    if dep.is_other:
        return {
            "application_name": dep.application_name,
            "rto": dep.rto,
            "rpo": dep.rpo,
            "workaround": dep.workaround,
            "backlog_hours": dep.backlog_hours,
            "system_usage": dep.system_usage,
            "gaps": dep.gaps,
        }
    return {
        "application": _application_label(dep),
        "workaround": dep.workaround,
        "backlog_hours": dep.backlog_hours,
        "system_usage": dep.system_usage,
        "gaps": dep.gaps,
    }


def pick_functions(bia: BiancaAssessment, numbers: list[int] | None) -> list[BiancaFunction]:
    """The functions to export: by their number (1-based, as the form lists them), or all."""
    functions = list(bia.functions)
    if numbers:
        wrong = [n for n in numbers if not 1 <= n <= len(functions)]
        if wrong:
            raise ValidationFailed({"functions": f"No function {wrong[0]} in this BIA."})
        functions = [functions[n - 1] for n in dict.fromkeys(numbers)]
    if len(functions) > c.MAX_FUNCTIONS:
        raise ValidationFailed(
            {
                "functions": f"The workbook holds {c.MAX_FUNCTIONS} functions: pick up to "
                f"{c.MAX_FUNCTIONS} at a time."
            }
        )
    return functions


def build_export(bia: BiancaAssessment, numbers: list[int] | None = None) -> bytes:
    """The BIA in the BIA workbook, with all its functions or those numbered."""
    functions = pick_functions(bia, numbers)
    cfg = config.load(bia)
    if not template.fits_workbook(cfg):
        raise ValidationFailed(
            {
                "functions": "This BIA's configuration no longer fits the BIA workbook "
                "(Template BIA Ver 2.4), so it can't be written into it."
            }
        )

    def fill(package: XlsxPackage) -> None:
        blocks = _grow(package, functions)
        _header(package, bia, functions, cfg, blocks)
        for index, fn in enumerate(functions):
            _function(package, fn, index, blocks)

    return template.build_template(bia, cfg, fill=fill)


def export_filename(bia: BiancaAssessment, functions: list[BiancaFunction]) -> str:
    def slug(text: str | None) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")

    name = f"BIA_{slug(bia.ref_no) or bia.id}"
    if bia.org_group:
        name += f"_{slug(bia.org_group)}"
    if len(functions) == 1 and len(bia.functions) > 1:
        name += f"_{slug(functions[0].name)[:40]}"
    elif len(functions) < len(bia.functions):
        name += f"_{len(functions)}-functions"
    return f"{name}.xlsx"
