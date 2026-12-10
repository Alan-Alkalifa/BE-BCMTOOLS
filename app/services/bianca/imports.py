"""Upload Excel: a BIA read from the BIA workbook (Template BIA Ver 2.4).

The file is recognised by its content, never its name: the workbook's sheets and Part 1 headers,
and the hidden `BIANCA` sheet of the template BIANCA gives out (template.py), which carries the
Group it was downloaded for. A copy of the workbook filled without that sheet is read too, its
Group then taken from the Sign Off Page (D7, D8, G8). The Group must be in the organisation
list; uploaded into a draft, it must be the draft's. Cells are read where layout.py says.

Every cell the form requires must be filled (the same check as Submit, `completeness.problems`);
while anything is missing or wrong the upload is refused and lists what, with the sheet and cell
where it can. Not taken from the file: what the workbook works out (category, totals, DAAT), the
RTO and RPO of an application system picked from the list (they come from the database), the
status. Values are never corrected silently: a value that can't be read is a problem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaConfigVersion, User
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import AssessmentIn
from ..scca.imports import MAX_BYTES, open_book
from . import (
    assessments,
    completeness,
    config,
    function_master,
    imports_compact,
    location_choices,
    lookups,
)
from . import layout as L

CODE_SUFFIX = re.compile(r"\(([^()]+)\)\s*$")
YES_NO = {"yes": True, "no": False}
PERCENT_FIELDS = {"planned_capacity", "recovery_level", "up_capacity", "down_capacity"}
INT_FIELDS = {
    "total_staff", "staff_required", "seats_current", "seats_required",
    "res_pc", "res_phone", "res_fax", "res_copier",
}  # fmt: skip


@dataclass
class Problem:
    level: str  # error | warning
    message: str
    sheet: str | None = None
    cell: str | None = None

    def as_dict(self) -> dict:
        return {
            "level": self.level,
            "message": self.message,
            "sheet": self.sheet,
            "cell": self.cell,
        }


@dataclass
class Reading:
    payload: dict = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
    is_template: bool = False
    cfg: config.Configuration | None = None
    layout: object = None

    def error(self, message: str, sheet: str | None = None, cell: str | None = None) -> None:
        self.problems.append(Problem("error", message, sheet, cell))

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.level == "error"]


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _value(sheet, ref: str):
    return _text(sheet[ref].value)


# --- recognising the template -------------------------------------------------------------


def _meta(book) -> dict[str, str | None]:
    if L.META not in book.sheetnames:
        return {}
    sheet = book[L.META]
    return {_text(sheet.cell(i, 1).value) or "": _text(sheet.cell(i, 2).value) for i in range(1, 9)}


def _org(book, meta: dict) -> tuple[str | None, str | None, str | None]:
    """The template's Group: from the BIANCA sheet, or (a copy of the workbook filled without
    it) from the Sign Off Page."""
    if meta:
        keys = ("directorate", "sub directorate", "group")
        return tuple(meta.get(key) or None for key in keys)  # type: ignore[return-value]
    sign = book[L.SIGN]
    return tuple(_value(sign, ref) for ref in L.ORG_CELLS.values())  # type: ignore[return-value]


def _template_problem(book, bia: BiancaAssessment | None) -> str | None:
    missing = [name for name in L.NEEDED_SHEETS if name not in book.sheetnames]
    if missing:
        return "This isn't the BIA workbook: it has no " + ", ".join(missing) + " sheet."
    meta = _meta(book)
    if meta:
        if meta.get("template") != L.TEMPLATE_ID:
            return "This isn't the BIANCA template. Download it again from Manage BIA."
        if meta.get("version") != L.TEMPLATE_VERSION:
            return (
                f"This is an older BIANCA template (version {meta.get('version')}); the current "
                f"one is the BIA workbook ver {L.TEMPLATE_VERSION}. Download it again."
            )
    title = _text(book[L.P1]["B1"].value) or ""
    header = _text(book[L.P1]["B7"].value) or ""
    if "BUSINESS IMPACT ANALYSIS" not in title.upper() or "BUSINESS FUNCTION" not in header.upper():
        return "This isn't the BIA workbook (Part 1 was restructured). Download the template."
    made = _org(book, meta)
    group = made[2] or "-"
    if bia is not None:
        own = (bia.directorate, bia.sub_directorate, bia.org_group)
        if made != tuple(x or None for x in own):
            return (
                f"This workbook is for Group {group}, not for this BIA's Group "
                f"({bia.org_group or '-'}). Download the template from this BIA."
            )
    elif not lookups.org_exists(*made):
        where = "of this template" if meta else "on the Sign Off Page (D7, D8, G8)"
        return (
            f"The Directorate, Sub Directorate and Group {where} ({group}) aren't in the "
            "organisation list. Download the template for your Group."
        )
    return None


# --- reading ------------------------------------------------------------------------------


def _yes_no(value):
    return YES_NO.get(value.lower()) if value else None


def _clean(name: str, value):
    """A cell as the schema wants it: numbers as numbers, '70%' kept, 0.7 read as 70%."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            return None
    if name in PERCENT_FIELDS and isinstance(value, int | float):
        return f"{round(value * 100)}%"
    if isinstance(value, float) and (name in INT_FIELDS or name.startswith("staff_")):
        return int(value) if value == int(value) else value
    return value


def _label_code(label: str | None) -> str | None:
    match = CODE_SUFFIX.search(label or "")
    return match.group(1).strip() if match else None


def _read_header(reading: Reading, book) -> None:
    sign = book[L.SIGN]
    data: dict = {}
    selected_locations: dict = {}
    for name, (ref, kind) in L.SIGN_CELLS.items():
        raw = _value(sign, ref)
        if kind == "yesno":
            data[name] = _yes_no(raw)
            if raw and data[name] is None:
                reading.error("Pick Yes or No.", L.SIGN, ref)
        elif kind == "location":
            try:
                selected_locations.update(location_choices.read_choice(raw, name, reading.cfg))
            except ValueError as exc:
                reading.error(str(exc), L.SIGN, ref)
        else:
            value = sign[ref].value
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            data[name] = str(value).strip() if raw else None  # a phone or NIK may be a number
    ra = book[L.RA]
    for name, ref in L.RA_GRADE_CELLS.items():
        data[name] = _clean(name, ra[ref].value)
    note = _value(ra, L.RA_OTHERS_NOTE_CELL) or ""
    if note.lower() != L.RA_OTHERS_LABEL.lower():
        note = re.sub(r"^others\s*(\(please specify\))?\s*[:\-]?\s*", "", note, flags=re.I)
        data["staff_others_note"] = note or None
    # The head counts per grade of the BIA configuration (the workbook has these five).
    known = {grade["code"] for grade in reading.cfg.GRADES} if reading.cfg else set()
    data["personnel_counts"] = {
        name: data[name] for name in L.RA_GRADE_CELLS if name in known
    } or None
    if data.get("staff_others_note") and "staff_others" in known:
        data["personnel_notes"] = {"staff_others": data["staff_others_note"]}
    raw = _value(ra, L.RA_COMPLETED_CELL)
    data["ra_completed"] = _yes_no(raw)
    if raw and data["ra_completed"] is None:
        reading.error("Pick Yes or No.", L.RA, L.RA_COMPLETED_CELL)
    blocks = _blocks(book)
    for name, (sheet, ref) in L.NOTE_CELLS.items():
        if sheet in blocks:  # below the blocks, which may have grown
            ref = L.note_ref(sheet, blocks[sheet])
        data[name] = _value(book[sheet], ref)
    # Someone in the user directory (by email, else NIK) is linked as if picked on the web.
    person = lookups.find_person(data.get("bcm_coordinator_email"), data.get("bcm_coordinator_nik"))
    if person is not None:
        data["bcm_coordinator_id"] = person.id
    # The Alternates: the workbook's one set of cells, comma-separated when there are several.
    data["bcm_alternates"] = _alternates(data)
    for name in ("", "_nik", "_phone", "_phone_2", "_email"):
        data.pop(f"bcm_alternate{name}", None)
    reading.payload.update({k: v for k, v in data.items() if v is not None})
    reading.payload.update(selected_locations)
    for prefix in ("main", "alt"):
        reading.payload[f"{prefix}_floor"] = data.get(f"{prefix}_floor")


def _alternates(data: dict) -> list[dict]:
    """The Alternate BCM Coordinators of the Sign Off Page's cells: one, or several separated by
    commas (as the export writes them); each linked to the directory by email, else NIK."""

    def split(name: str) -> list[str]:
        value = data.get(f"bcm_alternate{name}")
        return [part.strip() for part in str(value).split(",")] if value else []

    names, niks, phones, phones_2, emails = (
        split(name) for name in ("", "_nik", "_phone", "_phone_2", "_email")
    )
    count = max(len(names), len(niks), len(emails))
    if count > 1 and not (len(names) == len(niks) == len(emails) == count):
        # Not one value per person: keep the cells as they are, as one Alternate.
        names, niks, emails = [", ".join(names)], [", ".join(niks)], [", ".join(emails)]
        phones, phones_2, count = [", ".join(phones)], [", ".join(phones_2)], 1

    def at(values: list[str], index: int) -> str | None:
        return (values[index] or None) if index < len(values) else None

    rows = []
    for index in range(count):
        row = {
            "name": at(names, index),
            "nik": at(niks, index),
            "phone": at(phones, index),
            "phone_2": at(phones_2, index),
            "email": at(emails, index),
        }
        person = lookups.find_person(row["email"], row["nik"])
        row["user_id"] = person.id if person is not None else None
        rows.append(row)
    return rows


def _cells(sheet, row: int, columns) -> list:
    return [sheet[f"{column}{row}"].value for column in columns]


def _blocks(book) -> dict[str, L.Blocks]:
    """Each function's rows in Part 2a and Pt2b: four in the template, more where the export
    or whoever filled the workbook added rows to a function's block (found by the names Excel
    moves with the rows)."""
    names = {name: defined.attr_text for name, defined in book.defined_names.items()}
    return {sheet: L.blocks_from_names(sheet, names) for sheet in (L.P2A, L.P2B)}


def _read_function(reading: Reading, book, index: int, blocks: dict[str, L.Blocks]) -> dict | None:
    from .reference import imported_frequency

    p1 = book[L.P1]
    row = L.p1_row(index)
    name = _value(p1, f"{L.P1_NAME_COL}{row}")
    if name is None:
        _check_orphans(reading, book, index, blocks)
        return None

    def numbers(values):
        return [_clean("loss", v) if not isinstance(v, str) else _text(v) for v in values]

    fn: dict = {
        "name": name,
        "loss": numbers(_cells(p1, row, L.P1_LOSS_COLS)),
        "regulatory_scores": numbers(_cells(p1, row, L.P1_SCORE_COLS)),
        "customer_scores": numbers(_cells(p1, row + 1, L.P1_SCORE_COLS)),
        "suggested_mtd": _value(p1, f"{L.P1_SUGGESTED_COL}{row}"),
    }
    fn.update(_read_part2a(reading, book, index, blocks[L.P2A]))
    fn.update(_read_part2b(book, index, blocks[L.P2B]))
    for sheet_name, first, columns in ((L.P3, L.P3_FIRST_ROW, L.P3_COLS),
                                       (L.P4, L.P4_FIRST_ROW, L.P4_COLS)):  # fmt: skip
        sheet = book[sheet_name]
        for key, column in columns.items():
            fn[key] = _clean(key, sheet[f"{column}{first + index}"].value)
    fn["frequency"] = imported_frequency(fn.get("frequency"), reading.cfg)
    return {k: v for k, v in fn.items() if v is not None}


def _application(reading: Reading, label: str, ref: str, sheet: str = L.P2A) -> dict | None:
    if label.upper() == L.SYSTEM_NA:
        return {"application_name": "NA"}
    code = _label_code(label)
    apps = lookups.applications(code or label, limit=50)
    app = next(
        (a for a in apps if (a.application_code == code if code else a.application_name == label)),
        None,
    )
    if app is None:
        reading.error(f"System '{label}' isn't in the application list.", sheet, ref)
        return None
    return {"application_id": app.id}


def _read_part2a(reading: Reading, book, index: int, blocks: L.Blocks) -> dict:
    sheet = book[L.P2A]
    top = blocks.row(index)
    out: dict = {"expected_mtd": _value(sheet, f"{L.P2A_EXPECTED_COL}{top}")}
    rows = []
    for r in blocks.rows(index):
        for columns, others in ((L.P2A_LISTED, False), (L.P2A_OTHERS, True)):
            values = {key: sheet[f"{column}{r}"].value for key, column in columns.items()}
            key = "application_name" if others else "application"
            label = _text(values.pop(key))
            if label is None:
                if any(_text(v) for v in values.values()):
                    where = "Others (column O)" if others else "the system (column G)"
                    reading.error(f"Fill {where} for this row.", L.P2A, f"{columns[key]}{r}")
                continue
            row: dict = {
                "workaround": _text(values.get("workaround")),
                "backlog_hours": _clean("backlog_hours", values.get("backlog_hours")),
                "system_usage": _text(values.get("system_usage")),
                "gaps": _text(values.get("gaps")),
            }
            if others:
                row.update(
                    application_name=label, is_other=True,
                    rto=_text(values.get("rto")), rpo=_text(values.get("rpo")),
                )  # fmt: skip
            else:
                system = _application(reading, label, f"{columns[key]}{r}")
                if system is None:
                    continue
                row.update(system)
            rows.append({k: v for k, v in row.items() if v is not None})
    out["it_dependencies"] = rows
    return out


def _read_part2b(book, index: int, blocks: L.Blocks) -> dict:
    sheet = book[L.P2B]
    top = blocks.row(index)
    out: dict = {
        "planned_capacity": _clean("planned_capacity", sheet[f"{L.P2B_CAPACITY_COL}{top}"].value)
    }
    rows = []
    for r in blocks.rows(index):
        row = {key: _clean(key, sheet[f"{column}{r}"].value) for key, column in L.P2B_COLS.items()}
        row = {k: v for k, v in row.items() if v is not None}
        if row:
            rows.append(row)
    out["dependencies"] = rows
    return out


def _more_function(reading: Reading, sheet_name: str, sheet, row: int, by_number: dict):
    """The function a row of a "More" sheet is for (its number in column A), or None."""
    raw = sheet[f"A{row}"].value
    number = int(raw) if isinstance(raw, int | float) and raw == int(raw) else None
    if number is None and isinstance(raw, str) and raw.strip().isdigit():
        number = int(raw.strip())
    if number is None:
        reading.error("Give the function's number (Part 1, column B).", sheet_name, f"A{row}")
        return None
    if number not in by_number:
        reading.error(
            f"Function {number} has no name in Part 1 (or isn't there).", sheet_name, f"A{row}"
        )
        return None
    return by_number[number]


def _read_more(reading: Reading, book, by_number: dict[int, dict]) -> None:
    """The "More" sheets of the exports of 7 Dec: IT systems and dependencies past a function's
    four rows of Part 2a / Pt2b, added after them. Exports now grow the blocks instead (MoM 8
    Dec), and a workbook without these sheets has none; the limits are checked either way."""
    if L.P2A_MORE in book.sheetnames:
        sheet = book[L.P2A_MORE]
        cols = L.P2A_MORE_COLS
        for r in range(L.MORE_FIRST_ROW, min(sheet.max_row, L.MORE_LAST_ROW) + 1):
            values = {key: sheet[f"{column}{r}"].value for key, column in cols.items()}
            values.pop("function_name")
            number = values.pop("function")
            listed, other = _text(values.pop("application")), _text(values.pop("application_name"))
            rest = {k: v for k, v in values.items() if _text(v) is not None}
            if number is None and listed is None and other is None and not rest:
                continue
            fn = _more_function(reading, L.P2A_MORE, sheet, r, by_number)
            if fn is None:
                continue
            if (listed is None) == (other is None):
                reading.error(
                    "One system a row: from the list in column C, or not in the list in column D.",
                    L.P2A_MORE, f"C{r}",
                )  # fmt: skip
                continue
            item: dict = {
                "workaround": _text(values.get("workaround")),
                "backlog_hours": _clean("backlog_hours", values.get("backlog_hours")),
                "system_usage": _text(values.get("system_usage")),
                "gaps": _text(values.get("gaps")),
            }
            if other is not None:
                item.update(
                    application_name=other, is_other=True,
                    rto=_text(values.get("rto")), rpo=_text(values.get("rpo")),
                )  # fmt: skip
            elif listed is not None:
                system = _application(reading, listed, f"{cols['application']}{r}", L.P2A_MORE)
                if system is None:
                    continue
                item.update(system)
            fn.setdefault("it_dependencies", []).append(
                {k: v for k, v in item.items() if v is not None}
            )
    if L.P2B_MORE in book.sheetnames:
        sheet = book[L.P2B_MORE]
        for r in range(L.MORE_FIRST_ROW, min(sheet.max_row, L.MORE_LAST_ROW) + 1):
            row = {
                key: _clean(key, sheet[f"{column}{r}"].value)
                for key, column in L.P2B_MORE_COLS.items()
                if key not in ("function", "function_name")
            }
            row = {k: v for k, v in row.items() if v is not None}
            if not row and sheet[f"A{r}"].value is None:
                continue
            fn = _more_function(reading, L.P2B_MORE, sheet, r, by_number)
            if fn is not None and row:
                fn.setdefault("dependencies", []).append(row)
    for number, fn in by_number.items():
        if len(fn.get("it_dependencies", [])) > c.MAX_IT_SYSTEMS:
            reading.error(
                f"Function {number} has {len(fn['it_dependencies'])} IT systems: up to"
                f" {c.MAX_IT_SYSTEMS}.",
                L.P2A,
            )
        if len(fn.get("dependencies", [])) > c.MAX_DEPENDENCY_ROWS:
            reading.error(
                f"Function {number} has {len(fn['dependencies'])} rows of upstreams and"
                f" downstreams: up to {c.MAX_DEPENDENCY_ROWS}.",
                L.P2B,
            )


def _check_orphans(reading: Reading, book, index: int, blocks: dict[str, L.Blocks]) -> None:
    """Data on a function whose name (Part 1, column C) is empty."""
    row = L.p1_row(index)
    places = [
        (L.P1, [f"{col}{row}" for col in (*L.P1_LOSS_COLS, *L.P1_SCORE_COLS, L.P1_SUGGESTED_COL)]
         + [f"{col}{row + 1}" for col in L.P1_SCORE_COLS]),
        (L.P2A, [f"{col}{r}" for r in blocks[L.P2A].rows(index)
                 for col in ("E", *L.P2A_LISTED.values(), *L.P2A_OTHERS.values())]),
        (L.P2B, [f"{col}{r}" for r in blocks[L.P2B].rows(index)
                 for col in (L.P2B_CAPACITY_COL, *L.P2B_COLS.values())]),
        (L.P3, [f"{col}{L.P3_FIRST_ROW + index}" for col in L.P3_COLS.values()]),
        (L.P4, [f"{col}{L.P4_FIRST_ROW + index}" for col in L.P4_COLS.values()]),
    ]  # fmt: skip
    for name, refs in places:
        sheet = book[name]
        for ref in refs:
            if _text(sheet[ref].value) is not None:
                reading.error(
                    f"Function {index + 1} has data but no name (Part 1, cell "
                    f"{L.P1_NAME_COL}{row}).",
                    name, ref,
                )  # fmt: skip
                return


def _load_config(reading: Reading, book, bia: BiancaAssessment | None) -> None:
    """The BIA configuration the workbook was made with (the BIANCA sheet records it): its
    lists are what the cells are checked against. Into a BIA, it must be that BIA's version; a
    copy of the workbook without the BIANCA sheet is read with the BIA's (or the active) one."""
    meta = _meta(book)
    version_id = meta.get("config_version_id")
    if version_id and version_id.isdigit() and int(version_id) > 0:
        version = db.session.get(BiancaConfigVersion, int(version_id))
        if version is None or version.status not in {"active", "retired"}:
            reading.error(
                "The BIA configuration this template was made with isn't available. "
                "Download the template again."
            )
            return
        if bia is not None and bia.config_version_id not in (None, version.id):
            reading.error(
                "This template was made with another BIA configuration than this BIA's. "
                "Download the template from this BIA."
            )
            return
        reading.cfg = config.Configuration(version.payload, version.id, version.code)
    else:
        reading.cfg = config.load(bia)
    reading.payload["config_version_id"] = reading.cfg.version_id


def read_workbook(
    data: bytes, bia: BiancaAssessment | None = None, user: User | None = None
) -> Reading:
    """Read a filled BIA workbook. For a new BIA its Group is the workbook's (`bia` None); into
    an existing BIA, the workbook must be for that BIA's Group. A compact template (1.x, made
    for a configuration the BIA workbook cannot hold) uses the same organization rules."""
    book = open_book(data)
    if imports_compact.L.P1 in book.sheetnames and L.P1 not in book.sheetnames:
        # Match the full template: an existing assessment keeps its organization.
        # A new assessment may select any complete path in the BIA organization master.
        result = imports_compact.read_workbook(data, bia)
        if result.is_template and not result.errors and bia is None:
            org = _org(book, _meta(book))
            if not lookups.org_exists(*org):
                result.error(
                    "The organization of this template is unavailable. Choose its group again."
                )
            else:
                result.payload.update(dict(zip(assessments.ORG_FIELDS, org, strict=True)))
        return result  # type: ignore[return-value]
    reading = Reading()
    if (message := _template_problem(book, bia)) is not None:
        reading.error(message)
        return reading
    reading.is_template = True
    if bia is None:
        org = _org(book, _meta(book))
        reading.payload.update(dict(zip(assessments.ORG_FIELDS, org, strict=True)))
    _load_config(reading, book, bia)
    if reading.errors:
        return reading
    _read_header(reading, book)
    blocks = _blocks(book)
    by_number = {
        i + 1: fn
        for i in range(c.MAX_FUNCTIONS)
        if (fn := _read_function(reading, book, i, blocks))
    }
    _read_more(reading, book, by_number)
    reading.payload["functions"] = list(by_number.values())
    return reading


# --- building the BIA ---------------------------------------------------------------------


def _schema_problems(error: ValidationError) -> list[Problem]:
    out = []
    for item in error.errors():
        where = " > ".join(str(x) for x in item["loc"])
        out.append(Problem("error", f"{where}: {item['msg']}"))
    return out


def _build(
    data: bytes, user: User, bia: BiancaAssessment | None, use_master: dict[int, int] | None = None
):
    """Read the file and put it on a new draft (or `bia`); returns (bia, reading). Nothing is
    committed: the caller commits or rolls back. `use_master`: the functions (by number) that
    take a Master business function's content instead of the file's."""
    reading = read_workbook(data, bia, user)
    if reading.errors:
        return None, reading
    try:
        content = AssessmentIn.model_validate(reading.payload)
    except ValidationError as error:
        reading.problems.extend(_schema_problems(error))
        return None, reading
    try:
        if bia is None:
            bia = assessments.create(content, user, input_method="excel", configuration=reading.cfg)
        else:
            assessments.update(bia, content, user)
            bia.input_method = "excel"
    except ValidationFailed as error:
        for field_name, message in error.details.items():
            reading.error(f"{field_name}: {message}")
        return None, reading
    try:
        function_master.use_master(bia, use_master or {})
    except ValidationFailed as error:
        for field_name, message in error.details.items():
            reading.error(f"{field_name}: {message}")
        return None, reading
    for message in completeness.problems(bia, files=False):
        reading.error(message)
    if completeness.ORG_STRUCTURE_MISSING in completeness.problems(bia):
        reading.problems.append(
            Problem(
                "warning", "Attach the Group's organisation structure on the web before Submit."
            )
        )
    for message in completeness.warnings(bia):
        reading.problems.append(Problem("warning", message))
    return bia, reading


def summary(reading: Reading, bia: BiancaAssessment | None) -> dict:
    return {
        "is_template": reading.is_template,
        "can_import": not reading.errors,
        "functions": len(reading.payload.get("functions", [])),
        "problems": [p.as_dict() for p in reading.problems],
        "errors": len(reading.errors),
        "warnings": len(reading.problems) - len(reading.errors),
    }


def preview(data: bytes, user: User, into: BiancaAssessment | None = None) -> dict:
    """What an import would do, without keeping anything (`into`: the BIA it would replace),
    with the file's functions that are in the Master business function already."""
    into_id = into.id if into is not None else None
    bia, reading = _build(data, user, into)
    db.session.rollback()
    out = summary(reading, bia)
    function_master.fill_once()
    names = [fn.get("name") or "" for fn in reading.payload.get("functions", [])]
    out["master_matches"] = function_master.matches(names, into_id)
    return out


def import_new(
    data: bytes, user: User, use_master: dict[int, int] | None = None
) -> tuple[BiancaAssessment | None, dict]:
    bia, reading = _build(data, user, None, use_master)
    if reading.errors:
        db.session.rollback()
        return None, summary(reading, None)
    db.session.commit()
    return bia, summary(reading, bia)


def import_into(
    bia: BiancaAssessment, data: bytes, user: User, use_master: dict[int, int] | None = None
) -> tuple[bool, dict]:
    done, reading = _build(data, user, bia, use_master)
    if reading.errors:
        db.session.rollback()
        return False, summary(reading, None)
    db.session.commit()
    return done is not None, summary(reading, bia)


__all__ = ["MAX_BYTES", "import_into", "import_new", "preview", "read_workbook"]
