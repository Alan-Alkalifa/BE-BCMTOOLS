"""The SCCA Tools workbook of a configuration version.

`excel.render_excel` fills the official V4.2 form (charts, tick boxes and print layout stay
as BCM hands them out); this module makes that form follow a configuration version:

- the questions, components and guides on SCC_Rating, the step title of each sign-off box,
  the level bands, the matrix and the CIMBN standard texts;
- the weights, CIA mix and thresholds on the Formula sheet, and the C, I, A and PoLoss score
  formulas, written from the version's weight sets (any trigger set the version has);
- every drop-down from the version's lists, on the very hidden Lists sheet;
- a read-only Configuration sheet with every versioned setting, and the very hidden `_meta`
  sheet (version, status, configuration hash, cell map) the upload reader checks;
- sheet protection (input cells stay editable), and the DRAFT marking for a draft version.

Live settings (reminders, default and fixed signers, the comments switch) are not part of a
version and are not written.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache, partial
from pathlib import Path

from openpyxl.utils.cell import get_column_letter

from ....models import SccaFormulaVersion
from ....models.scca import CATEGORIES
from ...reports import xlsx_finish
from ...reports.xlsx_styled import Cell, StyledSheet, estimate_height
from .. import config as scca_config
from .. import dr
from ..calculator import DIMENSIONS
from . import excel, layout
from .context import PLEASE_SELECT, hours_text, percent_number

DRAFT_COLOR = "FFC00000"
DRAFT_TEXT = "DRAFT – not for upload"
FORMULA = "Formula"
COMPUTATION = "Computation"
CIMBN = "CIMBN Recovery Architecture"
INTRO = "Introduction"

# Lists sheet columns: one per choice list (the values the form writes and the reader takes).
LIST_COLUMNS = (
    "category",
    "hours",
    "rpo",
    "ha",
    "instance_type",
    "dr_type",
    "dr_capacity",
    "processing_mode",
    "dependency",
    "deployment_model",
    "business_days",
    "business_hours",
    "assessment_reason",
    "yes_no",
)
RECOVERY_LIST = {
    "mtd": "hours",
    "rto": "hours",
    "rpo": "rpo",
    "ha": "ha",
    "instance_type": "instance_type",
    "dr_type": "dr_type",
}
A3_LIST = {
    "criticality_category": "category",
    "rto": "hours",
    "rpo": "rpo",
    "processing_mode": "processing_mode",
    "dependency": "dependency",
}
APPLICATION_LIST = {
    "deployment_model": "deployment_model",
    "business_days": "business_days",
    "business_hours": "business_hours",
    "customer_facing": "yes_no",
}
# The cells of the Formula sheet that hold the V4.2 weight sets (display; the score formulas
# read the Lists sheet, so a set the V4.2 layout has no column for still counts).
FORMULA_SET_COLUMNS = {
    "C": {"TYPE0": "D", "C1=5": "E", "C2=5": "F", "C3=5": "G", "C4=5": "H", "C5=5": "I"},
    "I": {"TYPE0": "L"},
    "A": {"TYPE0": "O"},
    "P": {"TYPE0": "L", "P3=5": "M"},
}
FORMULA_FIRST_ROW = {"C": 4, "I": 4, "A": 4, "P": 16}
FORMULA_LABEL_COLUMN = {"C": "C", "I": "K", "A": "N", "P": "K"}
COMPUTATION_LABELS = {"C": ("B", 5), "I": ("L", 5), "A": ("Q", 5), "P": ("B", 31)}
# Computation cells that get a formula written from the version: dimension -> (raw, weighted).
SCORE_CELLS = {"C": ("C20", "D20"), "I": ("C21", "D21"), "A": ("C22", "D22"), "P": ("D37", None)}
CIA_WEIGHT_ROWS = {"C": 16, "I": 17, "A": 18}


@cache
def builder_hash() -> str:
    """A short hash of the form and the code that builds it: a cached template is rebuilt
    after either changes."""
    digest = hashlib.sha256()
    here = Path(__file__).parent
    for path in (
        excel.TEMPLATE_PATH,
        here / "workbook_builder.py",
        here / "excel.py",
        here / "layout.py",
    ):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:8]


def config_hash(version: SccaFormulaVersion) -> str:
    """A short hash of everything the version holds (cache key and `_meta`)."""
    data = json.dumps(scca_config.payload(version), sort_keys=True, default=str)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


@dataclass
class _Lists:
    """The very hidden Lists sheet: drop-down values and the formula data."""

    rows: list[list[object]] = field(default_factory=lambda: [[]])
    ranges: dict[str, str] = field(default_factory=dict)
    weights: dict[tuple[str, str], str] = field(default_factory=dict)
    standards: dict[str, str] = field(default_factory=dict)  # field -> column range

    def _put(self, column: int, values: Sequence[object]) -> None:
        while len(self.rows) < len(values) + 1:
            self.rows.append([])
        for offset, value in enumerate(values, start=1):
            row = self.rows[offset]
            while len(row) < column:
                row.append(None)
            row[column - 1] = value

    def add_column(self, name: str, values: Sequence[object]) -> str:
        column = max(len(row) for row in self.rows) + 1
        header = self.rows[0]
        header += [None] * (column - len(header))
        header[column - 1] = name
        self._put(column, values or [""])
        letter = get_column_letter(column)
        last = 1 + max(len(values), 1)
        self.ranges[name] = f"{layout.LISTS}!${letter}$2:${letter}${last}"
        return self.ranges[name]


def _list_values(cfg, name: str) -> list[str]:
    if name == "yes_no":
        return ["Yes", "No"]
    items = cfg.items(name)
    if name == "hours":
        return [hours_text(item.report) for item in items]
    return [item.report for item in items]


def _build_lists(version: SccaFormulaVersion, cfg) -> _Lists:
    lists = _Lists()
    for name in LIST_COLUMNS:
        lists.add_column(name, _list_values(cfg, name))
    for question in sorted(version.questions, key=lambda q: q.sort_order):
        options = sorted(question.options, key=lambda o: -o.rating)
        lists.add_column(f"rating_{question.code}", [PLEASE_SELECT, *[o.label for o in options]])

    # Weights: scope | question | weight, one row each.
    start = max(len(r) for r in lists.rows) + 2
    lists.rows[0] += [None] * (start + 2 - len(lists.rows[0]))
    lists.rows[0][start - 1 : start + 2] = ["weight_scope", "weight_key", "weight"]
    weights = sorted(version.weights, key=lambda w: (w.scope, w.key))
    for index, weight in enumerate(weights, start=2):
        while len(lists.rows) < index:
            lists.rows.append([])
        row = lists.rows[index - 1]
        row += [None] * (start + 2 - len(row))
        row[start - 1 : start + 2] = [weight.scope, weight.key, float(weight.weight)]
        lists.weights[(weight.scope, weight.key)] = (
            f"{layout.LISTS}!${get_column_letter(start + 2)}${index}"
        )

    # CIMBN standard per category, for the lookup on SCC_Result.
    first = start + 4
    columns = ("category", "availability_sla", "rto", "rpo", "ha", "dr_capacity", "dr_type")
    by_category = {s.category: s for s in version.recovery_standards}
    table: list[list[object]] = []
    for category in CATEGORIES:
        standard = by_category.get(category)
        if standard is None:
            table.append([category, *[""] * 6])
            continue
        uptime = float(standard.uptime_min_pct) / 100 if standard.uptime_min_pct else ""
        rto = ""
        if standard.rto_to_h is not None:
            number = float(standard.rto_to_h)
            rto = hours_text(str(int(number)) if number.is_integer() else str(number))
        capacity = percent_number(standard.dr_capacity) if standard.dr_capacity else ""
        table.append(
            [
                category,
                uptime,
                rto,
                standard.rpo or "",
                standard.ha or "",
                "" if capacity is None else capacity,
                standard.dr_type or "",
            ]
        )
    for offset, name in enumerate(columns):
        column = first + offset
        lists.rows[0] += [None] * (column - len(lists.rows[0]))
        lists.rows[0][column - 1] = f"standard_{name}"
        for index, values in enumerate(table, start=2):
            while len(lists.rows) < index:
                lists.rows.append([])
            row = lists.rows[index - 1]
            row += [None] * (column - len(row))
            row[column - 1] = values[offset]
        letter = get_column_letter(column)
        lists.standards[name] = f"{layout.LISTS}!${letter}$2:${letter}${1 + len(CATEGORIES)}"
    return lists


# --- formulas --------------------------------------------------------------------------------


def _rating_ref(code: str) -> str:
    return f"{excel.RATING}!$M${layout.RATING_ROWS[code]}"


def _set_sum(lists: _Lists, scope: str, codes: list[str]) -> str:
    terms = "+".join(f"{_rating_ref(code)}*{lists.weights[(scope, code)]}" for code in codes)
    return f"({terms})/{COMPUTATION}!$C$1"


def score_formula(version: SccaFormulaVersion, lists: _Lists, dim: str) -> str:
    """The raw score of a dimension from the version's weight sets, as the calculator works
    it out: a single set `D`, or `D:TYPE0` replaced by the first `D:<code>=5` set whose
    question is rated at the top."""
    codes = [
        q.code for q in sorted(version.questions, key=lambda q: q.sort_order) if q.dimension == dim
    ]
    scopes = {scope for scope, _key in lists.weights}
    if dim in scopes:
        return _set_sum(lists, dim, codes)
    formula = _set_sum(lists, f"{dim}:TYPE0", codes)
    triggers = [code for code in codes if f"{dim}:{code}=5" in scopes]
    for code in reversed(triggers):
        branch = _set_sum(lists, f"{dim}:{code}=5", codes)
        formula = f"IF({_rating_ref(code)}={COMPUTATION}!$C$1,{branch},{formula})"
    return formula


def _cimbn_formulas(lists: _Lists) -> dict[tuple[str, str], str]:
    category = f"IF('{excel.SWITCHES}'!$B$32,$H$24,IF('{excel.SWITCHES}'!$B$33,$H$24,$G$23))"
    keys = lists.standards["category"]
    formulas = {}
    for (kind, name), ref in excel.RECOVERY_CELLS.items():
        if kind != "cimbn_standard" or name not in lists.standards:
            continue
        found = f"INDEX({lists.standards[name]},MATCH({category},{keys},0))"
        formulas[(excel.RESULT, ref)] = f'IFERROR(IF({found}="","",{found}),"")'
    return formulas


def formulas(version: SccaFormulaVersion, lists: _Lists) -> dict[tuple[str, str], str]:
    result: dict[tuple[str, str], str] = {}
    for dim in DIMENSIONS:
        raw, weighted = SCORE_CELLS[dim]
        result[(COMPUTATION, raw)] = score_formula(version, lists, dim)
        if weighted:
            cia = lists.weights.get(("CIA", dim))
            result[(COMPUTATION, weighted)] = f"{raw}*{cia}" if cia else f"{raw}*0"
    result.update(_cimbn_formulas(lists))
    return result


# --- values on the form ----------------------------------------------------------------------


def _band(level: int, rows: dict[int, float], name: str) -> str:
    low = round(rows[level] * 100)
    high = round(rows[level + 1] * 100) - 1 if level + 1 in rows else 100
    if level > 1:
        low = max(low, 0)
    return f"{level}-{name}\n( {low} - {high} % )"


def config_cells(version: SccaFormulaVersion, cfg) -> dict[tuple[str, str], object]:
    """The cells of the form that come from the version, not from an SCCA."""
    cells: dict[tuple[str, str], object] = {}
    questions = sorted(version.questions, key=lambda q: q.sort_order)
    for question in questions:
        row = layout.RATING_ROWS.get(question.code)
        if row is None:
            continue
        cells[(excel.RATING, f"A{row}")] = question.component or None
        cells[(excel.RATING, f"C{row}")] = question.question or None
        guides = {option.rating: option.guidance for option in question.options}
        for rating, column in layout.GUIDE_COLUMNS.items():
            cells[(excel.RATING, f"{column}{row}")] = guides.get(rating) or None

    # Labels of the questions on the Formula and Computation sheets.
    for dim in DIMENSIONS:
        dim_questions = [q for q in questions if q.dimension == dim]
        column, first = FORMULA_LABEL_COLUMN[dim], FORMULA_FIRST_ROW[dim]
        label_col, label_row = COMPUTATION_LABELS[dim]
        for offset, question in enumerate(dim_questions):
            cells[(FORMULA, f"{column}{first + offset}")] = question.label
            cells[(COMPUTATION, f"{label_col}{label_row + offset}")] = question.label

    # Weight sets the V4.2 layout has a column for, the CIA mix, thresholds and the matrix.
    weights: dict[str, dict[str, float]] = {}
    for weight in version.weights:
        weights.setdefault(weight.scope, {})[weight.key] = float(weight.weight)
    for dim, columns in FORMULA_SET_COLUMNS.items():
        codes = [q.code for q in questions if q.dimension == dim]
        first = FORMULA_FIRST_ROW[dim]
        for name, column in columns.items():
            scope = f"{dim}:{name}"
            values = weights.get(scope) or (weights.get(dim) if name == "TYPE0" else None) or {}
            for offset, code in enumerate(codes):
                cells[(FORMULA, f"{column}{first + offset}")] = values.get(code)
    for dim, row in CIA_WEIGHT_ROWS.items():
        cells[(FORMULA, f"D{row}")] = weights.get("CIA", {}).get(dim)

    thresholds: dict[str, dict[int, float]] = {}
    for threshold in version.thresholds:
        thresholds.setdefault(threshold.kind, {})[threshold.level] = float(threshold.min_score)
    for level in range(1, 6):
        row = 31 - level  # level 5 on row 26 ... level 1 on row 30
        cells[(FORMULA, f"C{row}")] = thresholds.get("POLOSS", {}).get(level)
        cells[(FORMULA, f"E{row}")] = thresholds.get("CIA", {}).get(level)
    for matrix in version.matrix:
        row = 34 + (matrix.poloss_level - 1) * 5 + (matrix.cia_level - 1)
        cells[(FORMULA, f"F{row}")] = matrix.category

    # Level bands on the categorisation chart of SCC_Result.
    if len(thresholds.get("POLOSS", {})) == 5:
        for level in range(1, 6):
            cells[(excel.RESULT, f"D{34 - level}")] = _band(level, thresholds["POLOSS"], "PoLoss")
    if len(thresholds.get("CIA", {})) == 5:
        for level, column in zip(range(1, 6), "EFGHI", strict=True):
            cells[(excel.RESULT, f"{column}34")] = _band(level, thresholds["CIA"], "CIA")

    # The step title of each sign-off box; a box no step uses is left empty.
    used = {step.excel_box: step.title for step in cfg.steps if step.excel_box}
    for box, (column, name_row, _designation, _sub_dir) in excel.SIGNOFF_BOXES.items():
        cells[(excel.RESULT, f"{column}{name_row - layout.TITLE_OFFSET}")] = used.get(box)

    # CIMBN Recovery Architecture: the text bands per category.
    by_category = {s.category: s for s in version.recovery_standards}
    for category, column in zip(CATEGORIES, "BCDEF", strict=True):
        standard = by_category.get(category)
        if standard is None:
            continue
        cells[(CIMBN, f"{column}3")] = cfg.report("category", category)
        cells[(CIMBN, f"{column}5")] = standard.mtd or None
        cells[(CIMBN, f"{column}6")] = standard.rto or None
        cells[(CIMBN, f"{column}7")] = standard.uptime or None
    return cells


def validations(version: SccaFormulaVersion, lists: _Lists) -> dict[str, list[tuple[str, str]]]:
    """Sheet -> (cells, list range) drop-downs."""
    found: dict[str, list[tuple[str, str]]] = {
        excel.RATING: [],
        excel.A3: [],
        excel.RESULT: [],
        excel.SWITCHES: [("C34:C35", lists.ranges["category"])],
        INTRO: [("I202:I206", lists.ranges["category"])],
    }
    for question in version.questions:
        row = layout.RATING_ROWS.get(question.code)
        if row is not None:
            found[excel.RATING].append((f"E{row}", lists.ranges[f"rating_{question.code}"]))
    for column, key in excel.A3_COLUMNS:
        if key in A3_LIST:
            refs = " ".join(f"{column}{a}:{column}{b}" for a, b in excel.A3_BLOCKS.values())
            found[excel.A3].append((refs, lists.ranges[A3_LIST[key]]))
    for (kind, name), ref in excel.RECOVERY_CELLS.items():
        if kind == "cimbn_standard":
            continue
        if name in RECOVERY_LIST:
            found[excel.RESULT].append((ref, lists.ranges[RECOVERY_LIST[name]]))
        elif name == "dr_capacity" and kind == "final":
            found[excel.RESULT].append((ref, lists.ranges["dr_capacity"]))
    for name, ref in excel.APPLICATION_CELLS.items():
        if name in APPLICATION_LIST:
            found[excel.RESULT].append((ref, lists.ranges[APPLICATION_LIST[name]]))
    found[excel.RESULT].append(("H24", lists.ranges["category"]))
    return found


# --- the Configuration sheet -----------------------------------------------------------------

WIDTHS = [34.0, 46.0, 64.0]


def _note_text(note: dict, version: SccaFormulaVersion) -> str:
    params = note.get("params") or {}
    question = params.get("question")
    if note["kind"] == "follows":
        then = " and ".join(params.get("then") or [])
        return f"{question} rated {params.get('rating')} means {then} get the same rating."
    if note["kind"] == "a3":
        return f"{question}: the highest category among the Full dependencies on A3."
    if note["kind"] == "i4":
        edges = params.get("from") or []
        bands = []
        for index, edge in enumerate(edges):
            low = edges[index - 1] if index else 0
            bands.append(f"{low}–{edge - 1} → {index + 1}")
        if edges:
            bands.append(f"≥{edges[-1]} → {len(edges) + 1}")
        return f"{question} from the number of interfaces: " + ", ".join(bands) + "."
    return f"{question}: {note['kind']} {json.dumps(params, ensure_ascii=False)}"


def _flat(value: object) -> str:
    if isinstance(value, dict):
        return "; ".join(f"{k}: {_flat(v)}" for k, v in value.items())
    if isinstance(value, list | tuple):
        return ", ".join(_flat(v) for v in value)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return "" if value is None else str(value)


def configuration_sheet(version: SccaFormulaVersion, cfg, draft: bool, digest: str) -> StyledSheet:
    a, b, c = WIDTHS
    rows: list[list[Cell | None]] = []
    merges: list[str] = []
    heights: dict[int, float] = {}

    def add(*cells: Cell | None, merge: str | None = None, height: float | None = None) -> None:
        rows.append(list(cells))
        number = len(rows)
        if merge:
            low, high = merge.split(":")
            merges.append(f"{low}{number}:{high}{number}")
        if height:
            heights[number] = height

    def band(text: str, style: str = "band") -> None:
        add(Cell(text, style), Cell(None, style), Cell(None, style), merge="A:C", height=24)

    def line(label: str, value: object, note: object = "") -> None:
        text, extra = _flat(value), _flat(note)
        add(
            Cell(label, "label"),
            Cell(text, "set_by"),
            Cell(extra, "note"),
            height=max(
                estimate_height(label, a * 0.85),
                estimate_height(text, b),
                estimate_height(extra, c, 10),
            ),
        )

    def head(*titles: str) -> None:
        add(*[Cell(t, "head") for t in titles], height=22)

    add(
        Cell(f"SCCA configuration {version.code}", "title"),
        Cell(None, "title"),
        Cell(None, "title"),
        merge="A:C",
        height=34,
    )
    if draft:
        band(DRAFT_TEXT, "draft")
    add(
        Cell("Every setting of this version, as the form uses it. Read only.", "subtitle"),
        Cell(None, "subtitle"),
        Cell(None, "subtitle"),
        merge="A:C",
        height=22,
    )

    band("Version")
    line("Code", version.code)
    line("Name", version.name)
    line("Status", version.status.capitalize())
    line("Based on", version.based_on.code if version.based_on else "")
    line(
        "Published",
        version.published_at.strftime("%d %b %Y %H:%M UTC") if version.published_at else "",
    )
    line("Note", version.notes or "")
    line("Renewal period (months)", cfg.renewal_months)
    line("Configuration hash", digest, "Changes whenever a setting of this version changes.")

    band("Choice lists")
    head("List", "Value on the form", "Code · rules")
    for name, label in scca_config.LIST_LABELS.items():
        for item in cfg.items(name, active_only=False):
            rules = ", ".join(f"{k} {_flat(v)}" for k, v in (item.attrs or {}).items())
            status = "" if item.active else " · inactive"
            line(label, item.report, f"{item.code}{status}" + (f" · {rules}" if rules else ""))

    band("Assessment windows")
    for item in cfg.items("assessment_reason", active_only=False):
        line(f"Availability · {item.label}", item.attrs.get("availability") or "all_year")
    windows = sorted(version.windows, key=lambda w: w.starts_on)
    if not windows:
        line("Windows", "None")
    for window in windows:
        reasons = ", ".join(cfg.label("assessment_reason", r) for r in window.reasons or [])
        detail = (
            f"{reasons} · grace {window.grace_days or 0} days · reminders "
            f"{', '.join(str(d) for d in window.reminder_days or []) or '—'}"
        )
        if window.due_by:
            detail += f" · due by {window.due_by:%d %b %Y}"
        line(window.name, f"{window.starts_on:%d %b %Y} – {window.ends_on:%d %b %Y}", detail)

    band("Questions")
    head("Question", "Label · component", "Ratings it allows")
    for question in sorted(version.questions, key=lambda q: q.sort_order):
        allowed = ", ".join(o.label for o in sorted(question.options, key=lambda o: -o.rating))
        line(question.code, f"{question.label} · {question.component}", allowed)

    band("Sign-off steps")
    head("Step", "Title", "Rules")
    for index, step in enumerate(cfg.steps, start=1):
        step_rules = [
            "mandatory" if step.mandatory else "optional",
            f"signer {step.signer_mode}",
        ]
        if step.signer_roles:
            step_rules.append("roles " + ", ".join(step.signer_roles))
        step_rules.append(f"box {step.excel_box}" if step.excel_box else "no box on the form")
        line(f"{index}. {step.short}", step.title, " · ".join(step_rules))

    band("Formula")
    head("Weight set", "Weights", "")
    by_scope: dict[str, list[str]] = {}
    for weight in sorted(version.weights, key=lambda w: (w.scope, w.key)):
        by_scope.setdefault(weight.scope, []).append(f"{weight.key} {float(weight.weight):g}")
    for scope, values in by_scope.items():
        line(scope, ", ".join(values))
    for kind in ("CIA", "POLOSS"):
        rows_ = sorted((t for t in version.thresholds if t.kind == kind), key=lambda t: -t.level)
        line(
            f"{kind} level from",
            ", ".join(f"L{t.level} ≥ {float(t.min_score):g}" for t in rows_),
        )
    head("PoLoss level", "Category by CIA level 1 → 5", "")
    matrix = {(m.cia_level, m.poloss_level): m.category for m in version.matrix}
    for poloss in range(5, 0, -1):
        line(f"{poloss}-PoLoss", " · ".join(matrix.get((cia, poloss), "") for cia in range(1, 6)))

    band("Recovery standards (CIMBN)")
    head("Category", "MTD · RTO · uptime", "RPO · HA · DR capacity · DR type")
    for standard in sorted(version.recovery_standards, key=lambda s: s.sort_order or 0):
        line(
            cfg.report("category", standard.category),
            " · ".join(p for p in (standard.mtd, standard.rto, standard.uptime) if p),
            " · ".join(
                p for p in (standard.rpo, standard.ha, standard.dr_capacity, standard.dr_type) if p
            ),
        )

    band("Rating notes")
    if not cfg.notes:
        line("Notes", "None")
    for note in cfg.notes:
        line((note.get("params") or {}).get("question") or note["kind"], _note_text(note, version))

    band("DR decision")
    settings = dr.config_of(version)
    for key, value in settings["settings"].items():
        line(key.replace("_", " ").capitalize(), value)
    for index, entry in enumerate(settings["catalogue"], start=1):
        line(f"DR type catalogue {index} (Lampiran 10)", entry.get("suggested_dr"), entry)
    for category, values in (settings.get("characteristics") or {}).items():
        line(f"Characteristics · {category} (Lampiran 8)", "", values)

    band("Not in this workbook")
    line(
        "Live settings",
        "Reminders and escalation, default and fixed signers, comments on every tab",
        "They are not part of a version and can change at any time.",
    )
    return StyledSheet(
        name=layout.CONFIGURATION,
        rows=rows,
        widths=WIDTHS,
        before="",  # last
        merges=merges,
        heights=heights,
        tab_color=DRAFT_COLOR if draft else "FF7F7F7F",
    )


# --- putting it together ---------------------------------------------------------------------


@dataclass
class Build:
    """What `excel.render_excel` hands to `XlsxTemplate.fill` for a version."""

    inputs: dict[tuple[str, str], object]
    formulas: dict[tuple[str, str], str]
    data_sheets: dict[str, list[list[object]]]
    styled_sheets: list[StyledSheet]
    finish: Callable[[dict[str, bytes]], None]
    details_lists: list[tuple[str, str]]
    lists: _Lists


def prepare(version: SccaFormulaVersion, kind: str) -> Build:
    cfg = scca_config.for_version(version)
    draft = version.status == "draft"
    digest = config_hash(version)
    lists = _build_lists(version, cfg)
    meta = layout.meta_rows(version.code, version.status, digest, kind)
    return Build(
        inputs=config_cells(version, cfg),
        formulas=formulas(version, lists),
        data_sheets={layout.LISTS: lists.rows, layout.META: meta},
        styled_sheets=[configuration_sheet(version, cfg, draft, digest)],
        finish=partial(_finish, validations=validations(version, lists), draft=draft),
        details_lists=[],
        lists=lists,
    )


def _finish(members: dict[str, bytes], validations: dict, draft: bool) -> None:
    parts = xlsx_finish.sheet_parts(members)
    for sheet, entries in validations.items():
        if sheet in parts:
            xlsx_finish.set_validations(members, parts[sheet], entries)
    hidden = {layout.LISTS: "veryHidden", layout.META: "veryHidden"}
    xlsx_finish.set_sheet_states(members, hidden)
    visible = [part for name, part in parts.items() if name not in hidden]
    unlocked = {
        parts[sheet]: refs for sheet, refs in layout.input_cells().items() if sheet in parts
    }
    designed = [parts[name] for name in (excel.DETAILS, layout.CONFIGURATION) if name in parts]
    xlsx_finish.protect(members, visible, unlocked, keep=designed)
    xlsx_finish.protect_structure(members)
    if draft:
        xlsx_finish.mark_sheets(members, visible, DRAFT_COLOR, DRAFT_TEXT)
