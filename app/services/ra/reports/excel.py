"""The RA workbook download: the official workbook filled with one assessment.

The templates are the workbooks BCM fills in by hand — *HO Risk Assessment Location – Version
2025 – r4* for head office buildings and *Risk Assessment Location – Version 2025-2026 – Cabang
rev4* for branches — so the download looks exactly like them: same sheets, layout, heat maps,
drop-downs and print settings. Before filling, a copy of the template is cleaned of what belongs
to the sample it was saved with: reviewers' comments, the RA Report pivot cache and the links to
other people's files (their formulas now point at this workbook's own sheets).

Every input cell is written (blank when the assessment has none), the tables of the location
profile grow or shrink with its rows, and every formula is re-cached, so Excel shows the right
results straight away, also in Protected View.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from ....models import RaAssessment, RaFormulaVersion
from ....models.ra import LEVELS, REASONS
from ...reports.xlsx_editor import Copy, Formula, Row, SheetEditor, XlsxPackage
from ...reports.xlsx_styled import Cell, StyledSheet, estimate_height
from ...reports.xlsx_template import XlsxTemplate
from .context import (
    CALL_TREE_LABELS,
    RECOVERY_TEAM_LABELS,
    Contact,
    ReportData,
    blank_report_data,
    build_report_data,
    day_text,
)

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATES = Path(__file__).parent / "templates"
TEMPLATE_FILES = {
    "head_office": "ra_head_office_2025_r4.xlsx",
    "branch": "ra_branch_2025_r4.xlsx",
}

FRONT = "LRP (front)"
RATING = "LRP(rating)"


# --- layouts ---------------------------------------------------------------------------------

# Where each workbook keeps things. Rows of the hazards come from the template's "No." column.
LAYOUTS = {
    "head_office": {
        "name": "F10",
        "address": "M10",
        "region": None,
        "lic": "F13",
        "licom": "M13",
        "statement": "F16",
        "boxes": ("F17", "G17", "K17", "N17"),
        "wardens": (21, 25, 29, 33, 37),
        "more_wardens": 41,
        "hospital": 45,
        "police": 49,
        "fire_brigade": 53,
        "note": "D57",
        "no_column": "C",
        "short_column": "D",
        "name_column": "E",
        "inputs": {
            "historical": "G",
            "probability": "H",
            "monetary": "J",
            "human": "K",
            "reputation": "L",
            "infrastructure": "M",
            "residual_probability": "Q",
            "residual_monetary": "S",
            "residual_human": "T",
            "residual_reputation": "U",
            "residual_infrastructure": "V",
        },
        "mitigation": "O",
        "action": "X",
        "summary": "G54",
        "summary_prefix": "",
    },
    "branch": {
        "name": "F10",
        "address": "M10",
        "region": "F11",
        "lic": "F12",
        "licom": "M12",
        "statement": "F15",
        "boxes": ("F16", "G16", "K16"),
        "wardens": (20, 24, 28, 32, 36),
        "more_wardens": 40,
        "hospital": 44,
        "police": 48,
        "fire_brigade": 52,
        "note": "D56",
        "no_column": "D",
        "short_column": "E",
        "name_column": "F",
        "inputs": {
            "historical": "H",
            "probability": "I",
            "residual_monetary": "K",
            "residual_human": "L",
            "residual_reputation": "M",
            "residual_infrastructure": "N",
        },
        "mitigation": "P",
        "action": "Q",
        "summary": "H54",
        "summary_prefix": "RISK SUMMARY:\n\n",
    },
}
CONTACT_SLOTS = {
    "hospital": "Rumah Sakit",
    "police": "POLISI",
    "fire_brigade": "DAMKAR",
}


@cache
def _clean_template(kind: str) -> bytes:
    """The template without the sample's comments, pivot cache and external links."""
    package = XlsxPackage((TEMPLATES / TEMPLATE_FILES[kind]).read_bytes())
    package.drop_comments()
    package.drop_pivot_tables()
    package.drop_external_links()
    package.remove_pictures(FRONT, from_row=6)  # a signature in the sample's sign-off box
    return package.to_bytes()


def build_excel(assessment: RaAssessment) -> bytes:
    return render_excel(build_report_data(assessment))


def build_template(version: RaFormulaVersion) -> bytes:
    """The official workbook with nothing filled in, for Import from Excel: the same sheets,
    formulas and layout as an exported RA, on the version's hazards and sign-off steps."""
    return render_excel(blank_report_data(version))


def template_filename(version: RaFormulaVersion) -> str:
    prefix, name = ("RA", "HO") if version.kind == "head_office" else ("RAB", "Cabang")
    return f"{prefix}_Import-template_{name}_{version.code}.xlsx".replace(" ", "-")


def render_excel(data: ReportData) -> bytes:
    package = XlsxPackage(_clean_template(data.kind))
    layout = LAYOUTS[data.kind]
    _front(package.sheet(FRONT), data, layout)
    _rating(package.sheet(RATING), data, layout)
    if data.kind == "head_office":
        _ra_report(package.sheet("RA Report"), data)
        _occupants(package.sheet("LCP-Profil Pengguna Gedung"), data)
        last = _strategy(package.sheet("Strategi Keberlanjutan Bisnis"), data)
        package.set_print_area("Strategi Keberlanjutan Bisnis", f"$A$1:$I${last}")
        _recovery_team(package.sheet("LCP-Recovery Team Structure"), data)
        _call_tree(package.sheet("LCP-Call Tree"), data)
        _diagrams(package, data)
    title = f"Risk Assessment {data.ref_no} – {data.location_name}"
    if data.template:
        title = f"Risk Assessment import template – {data.formula_code}"
    package.set_properties(
        title=title,
        author="BCM Tools",
        when=data.generated_at,
    )
    return XlsxTemplate(package.to_bytes()).fill({}, styled_sheets=[details_sheet(data)])


# The details sheet (PRD, "Cells to add to the workbook"): the values the official form has no
# cell for, each in column C of a fixed row (label in B, format and example in D), so an upload
# reads them by cell. First in the workbook and the one that opens, as SCCA's details sheet.
DETAILS = {"head_office": "RA HO Details", "branch": "RA Branch Details"}
DETAILS_WIDTHS = [3.0, 44.0, 36.0, 52.0, 24.0, 12.0]
REASON_LIST = list(REASONS.values())
REASON_CELL, DATE_CELL, DUE_CELL, ID_CELL = "C16", "C17", "C18", "C4"
# The floor wardens after the fifth (Section B has five slots): headings in row 27, five more
# slots in rows 28 to 32.
WARDEN_HEAD, WARDEN_FIRST, WARDEN_LAST = 27, 28, 32


def _date_text(value) -> str:
    return f"{value:%d/%m/%Y}" if value else ""


def _decimal_text(value) -> str:
    return f"{value:.6f}" if value is not None else ""


def _details_cells(data: ReportData) -> dict[int, tuple[str, object, str, str]]:
    """Row -> (label, value, style, format and example), as in the PRD's table."""
    branch = data.kind == "branch"
    email = "name@cimbniaga.co.id"
    org = "As in the organisation list"
    rows: dict[int, tuple[str, object, str, str]] = {
        4: (
            "Branch ID" if branch else "Building ID",
            data.location_code or "",
            "set_by",
            f"{'BR-0001' if branch else 'HO-0001'}; blank for a new "
            f"{'branch' if branch else 'building'}. Filled in by the BCM Tools export",
        ),
        5: ("Province", data.province or "", "fill_in", "DKI Jakarta"),
        6: ("City / Regency", data.city or "", "fill_in", "Jakarta Selatan"),
        7: ("District", data.district or "", "fill_in", "Setiabudi"),
        8: ("Postal code", data.zip_code or "", "fill_in", "12920, formatted as text (5 digits)"),
        9: ("Directorate", data.directorate or "", "fill_in", org),
        10: (
            "Region" if branch else "Sub Directorate",
            data.sub_directorate or "",
            "fill_in",
            "As in the region directory" if branch else org,
        ),
        11: (
            "Area" if branch else "Group",
            data.org_group or "",
            "fill_in",
            "As in the region directory" if branch else org,
        ),
        12: ("Organization Level", data.org_level or "", "fill_in", org + ", e.g. D-2"),
        13: (
            "Latitude",
            _decimal_text(data.latitude),
            "fill_in",
            "-6.208800 (decimal degrees, WGS84)",
        ),
        14: (
            "Longitude",
            _decimal_text(data.longitude),
            "fill_in",
            "106.845600 (decimal degrees, WGS84)",
        ),
        16: (
            "Reason for assessment",
            data.reason or "",
            "fill_in",
            "Drop-down: " + ", ".join(REASON_LIST),
        ),
        17: (
            "Assessment date",
            _date_text(data.assessment_date),
            "fill_in",
            "Date, dd/mm/yyyy. The RA period is its year",
        ),
        18: (
            "Renewal date",
            _date_text(data.due_date),
            "fill_in",
            "Date, dd/mm/yyyy; only for a Structural change, at most a year after C17",
        ),
        19: (
            "Email BOSM" if branch else "Email Location Incident Coordinator (LIC)",
            data.lic_email or "",
            "fill_in",
            email,
        ),
        20: (
            "Email NRSOH" if branch else "Email Alternate Location Incident Commander (LICOM)",
            data.licom_email or "",
            "fill_in",
            email,
        ),
    }
    # Rows 21 to 24: the sign-off boxes 1 to 4, each under its step's title in RA configuration.
    for signoff in data.signoffs:
        if signoff.box and 1 <= signoff.box <= 4:
            rows[20 + signoff.box] = (
                f"Email {signoff.heading}",
                signoff.email or "",
                "fill_in",
                email,
            )
    return rows


def details_sheet(data: ReportData) -> StyledSheet:
    """RA HO Details / RA Branch Details, laid out as the PRD's "Cells to add to the workbook"."""
    _, b, c, d, *_ = DETAILS_WIDTHS
    noun = "branch" if data.kind == "branch" else "building"
    lines: dict[int, list[Cell | None]] = {}
    merges: list[str] = []
    heights: dict[int, float] = {}

    def band(row: int, text: str, last: str = "D") -> None:
        width = "BCDEF".index(last) + 1
        lines[row] = [None, Cell(text, "band"), *[Cell(None, "band") for _ in range(width - 1)]]
        merges.append(f"B{row}:{last}{row}")
        heights[row] = 24

    lines[1] = [None, Cell(DETAILS[data.kind], "title"), Cell(None, "title"), Cell(None, "title")]
    merges.append("B1:D1")
    heights[1] = 34
    lines[2] = [
        None,
        Cell(
            "Values the form has no cell for. Fill in column C; "
            "a blank cell is asked for on upload.",
            "subtitle",
        ),
        Cell(None, "subtitle"),
        Cell(None, "subtitle"),
    ]
    merges.append("B2:D2")
    heights[2] = 22
    lines[3] = [
        None,
        Cell("Field", "head"),
        Cell("Value", "head"),
        Cell("Format and example", "head"),
    ]
    heights[3] = 22
    band(15, "Assessment and sign-off")
    for row, (label, value, style, example) in _details_cells(data).items():
        lines[row] = [None, Cell(label, "label"), Cell(value, style), Cell(example, "note")]
        heights[row] = max(
            estimate_height(label, b * 0.85),
            estimate_height(value, c),
            estimate_height(example, d, 10),
        )
    band(
        WARDEN_HEAD - 1,
        f"Floor wardens after the fifth (the {noun}'s first five are in Section B)",
        "F",
    )
    lines[WARDEN_HEAD] = [
        None,
        *[Cell(text, "head") for text in ("No.", "Name", "Phone", "Group name", "Floor")],
    ]
    heights[WARDEN_HEAD] = 22
    extra = data.contacts_of("floor_warden")[5:]
    for offset, row in enumerate(range(WARDEN_FIRST, WARDEN_LAST + 1)):
        warden = extra[offset] if offset < len(extra) else None
        lines[row] = [
            None,
            Cell(offset + 6, "set_by"),
            *[
                Cell(value or "", "fill_in")
                for value in (
                    (warden.name, warden.phone, warden.group_name, warden.floor)
                    if warden
                    else (None, None, None, None)
                )
            ],
        ]
    rows = [lines.get(number, []) for number in range(1, max(lines) + 1)]
    return StyledSheet(
        name=DETAILS[data.kind],
        rows=rows,
        widths=DETAILS_WIDTHS,
        before=FRONT,
        merges=merges,
        heights=heights,
        lists=[(REASON_CELL, REASON_LIST)],
    )


DIAGRAM_SHEETS = {
    "recovery_team": "LCP-Recovery Team Structure",
    "call_tree": "LCP-Call Tree",
}


def _diagrams(package: XlsxPackage, data: ReportData) -> None:
    """A chart BCM uploaded in RA configuration replaces the workbook's picture."""
    for name, sheet in DIAGRAM_SHEETS.items():
        picture = data.diagrams.get(name)
        if picture is not None and picture.custom:
            package.replace_picture(
                sheet, picture.data, picture.extension, picture.width, picture.height
            )


# --- LRP (front) -----------------------------------------------------------------------------


def _number_or_text(value: str | None):
    if value is None or value == "":
        return None
    text = value.strip()
    return int(text) if text.isdigit() and len(text) < 6 else text


def _person(name: str | None, phone: str | None) -> str | None:
    if not name and not phone:
        return None
    return f"{name or ''} HP: {phone}" if phone else name


def _box(template: str | None, signoff) -> str:
    """A sign-off box in the workbook's own layout: heading, space to sign, the line, then
    name, designation and date. An approval in BCM Tools is written above the line."""
    lines = (template or "").split("\n")
    rule = next((line for line in lines if line.startswith("__")), "_" * 25)
    if signoff.skipped:
        space = ["Not required"]
    else:
        space = signoff.stamp_lines + ([f"Comment: {signoff.comment}"] if signoff.comment else [])
    space += [""] * (4 - len(space))
    return "\n".join(
        [
            "",
            f"{signoff.heading},",
            *space,
            rule,
            f"Name: {signoff.name or ''}",
            f"Designation: {signoff.designation or signoff.role_title}",
            f"Date: {day_text(signoff.signed_on)}",
        ]
    )


def _numbered(values: list[str | None]) -> str | None:
    if not any(values):
        return None
    if len(values) == 1:
        return values[0]
    return "\n".join(f"{index}. {value or '-'}" for index, value in enumerate(values, 1))


def _front(sheet: SheetEditor, data: ReportData, layout: dict) -> None:
    sheet.set(layout["name"], data.location_name or None)
    sheet.set(layout["address"], data.location_address)
    if layout["region"]:
        sheet.set(layout["region"], data.region)
    sheet.set(layout["lic"], _person(data.lic_name, data.lic_phone))
    sheet.set(layout["licom"], _person(data.licom_name, data.licom_phone))
    if data.signoff_statement:
        sheet.set(layout["statement"], data.signoff_statement)
    # Each step fills the box RA configuration gives it; a box without a step stays empty.
    placed = {signoff.box: signoff for signoff in data.signoffs if signoff.box}
    for box, ref in enumerate(layout["boxes"], start=1):
        signoff = placed.get(box)
        sheet.set(ref, _box(sheet.text(ref), signoff) if signoff else None)

    wardens = data.contacts_of("floor_warden")
    for index, row in enumerate(layout["wardens"], 1):
        warden = wardens[index - 1] if index <= len(wardens) else None
        sheet.set(
            f"D{row}", f"Floor Warden {index}\n{warden.name}" if warden else f"Floor Warden {index}"
        )
        sheet.set(f"F{row}", warden.phone if warden else None)
        sheet.set(f"F{row + 1}", warden.group_name if warden else None)
        sheet.set(f"F{row + 2}", _number_or_text(warden.floor) if warden else None)
        sheet.fit_row(row, minimum=sheet.row_height(row))
    more = layout["more_wardens"]
    extra = wardens[len(layout["wardens"]) :]
    sheet.set(f"D{more}", "Floor Warden 6 dst")
    sheet.set(f"F{more}", _numbered([_warden_line(w) for w in extra]) if extra else None)
    sheet.set(f"F{more + 1}", None)
    if data.kind == "branch":
        sheet.set(f"F{more + 2}", None)
    sheet.fit_row(more, minimum=sheet.row_height(more))

    for kind, label in CONTACT_SLOTS.items():
        row = layout[kind]
        contacts = data.contacts_of(kind)
        if len(contacts) <= 1:
            name = contacts[0].name if contacts else ""
            sheet.set(f"D{row}", f"{label} 1\n{name}".rstrip())
        else:
            names = "\n".join(f"{i}. {c.name}" for i, c in enumerate(contacts, 1))
            sheet.set(f"D{row}", f"{label}\n{names}")
        sheet.set(f"F{row}", _numbered([c.phone for c in contacts]))
        sheet.set(f"F{row + 1}", _numbered([c.address for c in contacts]))
        for offset in (0, 1):
            sheet.fit_row(row + offset, minimum=sheet.row_height(row + offset))

    others = data.contacts_of("other")
    if others:
        note = sheet.text(layout["note"]) or ""
        lines = "; ".join(_other_line(c) for c in others)
        sheet.set(layout["note"], f"{note}\nKontak lain: {lines}".strip())
        number = int(layout["note"][1:])
        sheet.fit_row(number, minimum=sheet.row_height(number))


def _warden_line(contact: Contact) -> str:
    details = [
        part
        for part in (contact.group_name, f"Lantai {contact.floor}" if contact.floor else None)
        if part
    ]
    text = contact.name
    if contact.phone:
        text += f" – HP {contact.phone}"
    if details:
        text += f" ({', '.join(details)})"
    return text


def _other_line(contact: Contact) -> str:
    details = [part for part in (contact.phone, contact.address) if part]
    return f"{contact.name} ({', '.join(details)})" if details else contact.name


# --- LRP(rating) -----------------------------------------------------------------------------


def _hazard_rows(sheet: SheetEditor, column: str) -> dict[int, int]:
    """Hazard number -> row, from the template's "No." column."""
    rows = {}
    for number in range(12, 60):
        text = sheet.text(f"{column}{number}")
        if text and text.strip().isdigit():
            rows[int(text)] = number
    return rows


def _rating(sheet: SheetEditor, data: ReportData, layout: dict) -> None:
    rows = _hazard_rows(sheet, layout["no_column"])
    for hazard in data.hazards:
        row = rows.get(hazard.no)
        if row is None:
            raise ValueError(f"The workbook template has no row for hazard {hazard.no}")
        sheet.set(f"{layout['short_column']}{row}", hazard.short_name)
        sheet.set(f"{layout['name_column']}{row}", hazard.name)
        for name, column in layout["inputs"].items():
            sheet.set(f"{column}{row}", hazard.value(name))
        sheet.set(f"{layout['mitigation']}{row}", hazard.mitigation)
        sheet.set(f"{layout['action']}{row}", hazard.action_text)
        sheet.fit_row(row, minimum=24)
    # The template leaves the summary to the workbook's reader (BCM Tools computes it).
    summary = None if data.template else layout["summary_prefix"] + data.risk_summary()
    sheet.set(layout["summary"], summary)


# --- RA Report (head office) -----------------------------------------------------------------


def _ra_report(sheet: SheetEditor, data: ReportData) -> None:
    """The workbook's pivot of RA Summary: per residual level, the heat-map cells that hold
    hazards, as formulas on RA Summary (rows 3-27 are the 25 cells, probability then impact)."""
    summary_rows: dict[str, list[int]] = {level: [] for level in LEVELS}
    summary = sheet.package.sheet("RA Summary")
    cells = data.heat_maps.get("residual", {})
    for number in range(3, 28):
        level = summary.text(f"C{number}")
        cell = ((number - 3) // 5 + 1, (number - 3) % 5 + 1)
        if level in summary_rows and cells.get(cell):
            summary_rows[level].append(number)
    items: list[Row | Copy] = [Copy(3, 3)]
    for index, level in enumerate(("Low", "Medium", "High"), 1):
        items.append(Row(4, {"A": str(index), "B": level}))
        for number in summary_rows[level]:
            items.append(
                Row(
                    5,
                    {"C": Formula(f"IF('RA Summary'!G{number}=\"\",\"\",'RA Summary'!G{number})")},
                )
            )
    sheet.rebuild(3, sheet.last_row(), items)


# --- LCP sheets (head office) ----------------------------------------------------------------


def _yes_no(value: bool | None, yes: str = "Ya", no: str = "Tidak") -> str | None:
    if value is None:
        return None
    return yes if value else no


def _occupants(sheet: SheetEditor, data: ReportData) -> None:
    items: list[Row | Copy] = []
    for unit in data.occupants or [None]:
        values = {}
        if unit is not None:
            values = {
                "B": _number_or_text(unit.floor),
                "C": unit.directorate,
                "D": unit.unit_name,
                "E": unit.employee_count,
                "F": unit.disabled_count,
                "G": unit.pregnant_count,
                "H": unit.pregnant_due_dates,
                "I": _yes_no(unit.shift_work),
                "J": unit.shift_times or ("N/A" if unit.shift_work is False else None),
                "K": unit.company,
            }
        items.append(Row(7, values))
    count = len(items)
    items.append(Row(47, {"E": Formula(f"SUM(E6:E{5 + count})")}, keep_values=True))
    items.append(Copy(48, 50))
    starts = sheet.rebuild(6, sheet.last_row(), items)
    _wrap_rows(sheet, starts[:count], "BCDHJK", minimum=13.4)


def _strategy(sheet: SheetEditor, data: ReportData) -> int:
    items: list[Row | Copy] = []
    for unit in data.occupants or [None]:
        values = {}
        if unit is not None:
            values = {
                "B": _number_or_text(unit.floor),
                "C": unit.directorate,
                "D": unit.unit_name,
                "E": unit.employee_count,
                "F": unit.mtd,
                "G": _yes_no(unit.has_bcp),
                "H": _yes_no(unit.alternate_site, "Y", "N"),
                "I": unit.remarks,
            }
        items.append(Row(9, values))
    count = len(items)
    items.append(Row(48, {}))
    items.append(Row(49, {"E": Formula(f"SUM(E8:E{7 + count})")}, keep_values=True))
    items.append(Copy(50, 51))
    starts = sheet.rebuild(8, sheet.last_row(), items)
    _wrap_rows(sheet, starts[:count], "BCDFI", minimum=13)
    return sheet.last_row()


def _recovery_team(sheet: SheetEditor, data: ReportData) -> None:
    members = {team: [] for team in RECOVERY_TEAM_LABELS}
    for member in data.recovery_team:
        members.setdefault(member.team, []).append(member)

    items: list[Row | Copy] = []
    vertical: list[tuple[int, int]] = []  # item indexes of a level-2 team (heading .. last)
    member_items: list[int] = []
    for team, (label, level) in RECOVERY_TEAM_LABELS.items():
        rows = members.get(team, [])
        if level == 1:
            for member in rows or [None]:
                member_items.append(len(items))
                items.append(Row(29, _member_values(member, level=1)))
            continue
        first = len(items)
        items.append(Row(36, {"B": 2, "C": f"{label}:"}))
        previous = None
        for member in rows:
            member_items.append(len(items))
            values = _member_values(member)
            # A role with several people is written once, above its people (as the workbook).
            if member.role == previous:
                values["C"] = None
            previous = member.role
            items.append(Row(29, values))
        vertical.append((first, len(items) - 1))
    starts = sheet.rebuild(29, sheet.last_row(), items)
    for first, last in vertical:
        if last > first:
            sheet.add_merge(f"B{starts[first]}:B{starts[last]}")
    _wrap_rows(sheet, [starts[index] for index in member_items], "CFIJ", minimum=13)


def _wrap_rows(sheet: SheetEditor, rows: list[int], columns: str, minimum: float) -> None:
    """Long names and divisions wrap instead of being cut off, and the rows grow to fit."""
    for number in rows:
        for column in columns:
            sheet.wrap(f"{column}{number}")
        sheet.fit_row(number, minimum=minimum)


def _member_values(member, level: int | None = None) -> dict:
    values: dict = {"B": level}
    if member is not None:
        values.update(
            {"C": member.role, "F": member.name, "I": member.mobile, "J": member.home_phone}
        )
    return values


def _call_tree(sheet: SheetEditor, data: ReportData) -> None:
    sections = {23: 1, 37: 2, 55: 3}  # title row of each level in the template
    entries = {level: [] for level in CALL_TREE_LABELS}
    for entry in data.call_tree:
        entries.setdefault(entry.level, []).append(entry)

    items: list[Row | Copy] = []
    groups: list[tuple[int, int]] = []  # item indexes sharing one caller
    data_items: list[int] = []
    for title, level in sections.items():
        if items:
            items.append(Row(36, {}))
        items.append(Copy(title, title + 2))
        rows = entries.get(level) or [None]
        start = len(items)
        previous = object()
        group_start = start
        for entry in rows:
            caller = entry.caller if entry else None
            same = entry is not None and caller and caller == previous
            if not same:
                if len(items) - 1 > group_start:
                    groups.append((group_start, len(items) - 1))
                group_start = len(items)
            values = {}
            if entry is not None:
                values = {
                    "B": None if same else caller,
                    "C": entry.contact_name,
                    "D": entry.division,
                    "E": entry.mobile,
                    "F": entry.home_phone,
                }
            data_items.append(len(items))
            items.append(Row(28, values))
            previous = caller
        if len(items) - 1 > group_start:
            groups.append((group_start, len(items) - 1))
    starts = sheet.rebuild(23, sheet.last_row(), items)
    for first, last in groups:
        sheet.add_merge(f"B{starts[first]}:B{starts[last]}")
    _wrap_rows(sheet, [starts[index] for index in data_items], "BCDEF", minimum=14.5)
