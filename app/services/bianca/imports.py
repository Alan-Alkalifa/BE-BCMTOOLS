"""Upload Excel: a BIA read from the BIANCA template.

The file must be the template BIANCA gave out (`template.py`), whatever it is called: that is
read from its content (the hidden `BIANCA` sheet, the sheets and their headers), never from the
filename. It must be the template of the uploader's own Group. Every cell the form requires
must be filled (the same check as Submit, `completeness.problems`); while anything is missing
or wrong the upload is refused and lists what, with the sheet and cell where it can.

Not taken from the file: what the workbook works out (category, totals, DAAT), the RTO and RPO
of an application system picked from the master (they come from the database), the status.
Values are never corrected silently: a value that can't be read is a problem, not a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaConfigVersion, User
from ...schemas.bianca.assessment import AssessmentIn
from ..scca.imports import MAX_BYTES, open_book
from . import assessments, completeness, config, lookups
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
    sheet = book[L.META]
    return {_text(sheet.cell(i, 1).value) or "": _text(sheet.cell(i, 2).value) for i in range(1, 9)}


def _template_problem(book, user: User) -> str | None:
    missing = [name for name in L.NEEDED_SHEETS if name not in book.sheetnames]
    if missing:
        return "This isn't the BIANCA template: it has no " + ", ".join(missing) + " sheet."
    meta = _meta(book)
    if meta.get("template") != L.TEMPLATE_ID:
        return "This isn't the BIANCA template. Download it again from Manage BIA."
    if meta.get("version") not in {"1.0", L.TEMPLATE_VERSION}:
        return (
            f"This is version {meta.get('version')} of the template; "
            f"the current one is {L.TEMPLATE_VERSION}. Download it again."
        )
    if _text(book[L.P1].cell(L.P1_HEADER_ROW, L.P1_NAME_COL).value) != "Business function":
        return "The template was restructured (Part 1 headers changed). Download it again."
    own = (user.directorate, user.sub_directorate, user.org_group)
    made = (meta.get("directorate"), meta.get("sub directorate"), meta.get("group"))
    if tuple(x or None for x in made) != tuple(x or None for x in own):
        return (
            f"This template was made for Group {meta.get('group') or '-'}, not for your Group "
            f"({user.org_group}). Download your own template."
        )
    return None


# --- reading ------------------------------------------------------------------------------


def _yes_no(value):
    return YES_NO.get(value.lower()) if value else None


def _ref(col: int | str, row: int) -> str:
    return f"{L.col(col) if isinstance(col, int) else col}{row}"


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


def _location(reading: Reading, sheet, row: int, label: str | None) -> int | None:
    if not label:
        return None
    code = _label_code(label)
    place = next((p for p in lookups.locations(code or label, limit=50) if p.code == code), None)
    if place is None:
        reading.error(
            f"Location '{label}' isn't in the office location list.", sheet.title, f"D{row}"
        )
        return None
    return place.id


def _read_header(reading: Reading, book) -> None:
    L = reading.layout
    sheet = book[L.SIGN]
    data: dict = {}
    for name, _, kind in L.SIGN_FIELDS:
        if kind == "locked":
            continue
        row = L.sign_row(name)
        raw = _value(sheet, f"{L.SIGN_VALUE_COL}{row}")
        if kind == "yesno":
            data[name] = _yes_no(raw)
            if raw and data[name] is None:
                reading.error("Pick Yes or No.", L.SIGN, f"D{row}")
        elif kind == "location":
            data[name] = _location(reading, sheet, row, raw)
        else:
            data[name] = raw
    ra = book[L.RA]
    data["personnel_counts"] = {
        name: _clean("staff_count", ra[f"{L.RA_VALUE_COL}{row}"].value)
        for name, row in L.RA_GRADE_ROWS.items()
    }
    data["personnel_notes"] = {name: _value(ra, f"E{row}") for name, row in L.RA_GRADE_ROWS.items()}
    data["staff_others_note"] = _value(ra, L.RA_OTHERS_NOTE)
    raw = _value(ra, f"{L.RA_VALUE_COL}{L.RA_COMPLETED_ROW}")
    data["ra_completed"] = _yes_no(raw)
    if raw and data["ra_completed"] is None:
        reading.error("Pick Yes or No.", L.RA, f"D{L.RA_COMPLETED_ROW}")
    reading.payload.update({k: v for k, v in data.items() if v is not None})


def _read_function(reading: Reading, book, index: int) -> dict | None:
    L, c = reading.layout, reading.cfg
    p1 = book[L.P1]
    row = L.P1_FIRST_ROW + index
    name = _text(p1.cell(row, L.P1_NAME_COL).value)
    if name is None:
        _check_orphans(reading, book, index)
        return None
    count = len(c.PERIODS)

    def span(start: int):
        cells = [p1.cell(row, start + i).value for i in range(count)]
        return [_clean("loss", v) if not isinstance(v, str) else _text(v) for v in cells]

    fn: dict = {
        "name": name,
        "loss": span(L.P1_LOSS_COL),
        "regulatory_scores": span(L.P1_REG_COL),
        "customer_scores": span(L.P1_CUST_COL),
        "suggested_mtd": _text(p1.cell(row, L.P1_SUGGESTED_COL).value),
    }
    fn.update(_read_part2a(reading, book, index))
    fn.update(_read_part2b(reading, book, index))
    for sheet_name, fields in ((L.P3, L.P3_FIELDS), (L.P4, L.P4_FIELDS)):
        sheet = book[sheet_name]
        for key, column in L.one_row_cols(fields).items():
            fn[key] = _clean(key, sheet.cell(L.ONE_ROW_FIRST + index, column).value)
    return {k: v for k, v in fn.items() if v is not None}


def _read_part2a(reading: Reading, book, index: int) -> dict:
    L, c = reading.layout, reading.cfg
    sheet, cols = book[L.P2A], L.P2A_COLS
    top = L.block_row(index)
    out: dict = {"expected_mtd": _text(sheet.cell(top, cols["expected_mtd"]).value)}
    rows = []
    for slot in range(c.IT_SLOTS):
        r = L.block_row(index, slot)

        def cell(key, r=r):
            return sheet.cell(r, cols[key]).value

        system = _text(cell("application"))
        if system is None:
            if any(_text(cell(k)) for k in ("workaround", "backlog_hours", "system_usage", "gaps")):
                reading.error(
                    "Pick the IT application system for this row.",
                    L.P2A, _ref(cols["application"], r),
                )  # fmt: skip
            continue
        row: dict = {
            "workaround": _text(cell("workaround")),
            "backlog_hours": _clean("backlog_hours", cell("backlog_hours")),
            "system_usage": _text(cell("system_usage")),
            "gaps": _text(cell("gaps")),
        }
        if system.upper() == L.SYSTEM_NA.upper():
            row["application_name"] = "NA"
        elif system.lower() == L.SYSTEM_OTHERS.lower():
            row.update(
                application_name=_text(cell("other_name")), is_other=True,
                rto=_text(cell("other_rto")), rpo=_text(cell("other_rpo")),
            )  # fmt: skip
        else:
            code = _label_code(system)
            app = next((a for a in lookups.applications(code, limit=50)
                        if a.application_code == code), None) if code else None  # fmt: skip
            if app is None:
                reading.error(
                    f"System '{system}' isn't in the application list.",
                    L.P2A, _ref(cols["application"], r),
                )  # fmt: skip
                continue
            row["application_id"] = app.id
        rows.append({k: v for k, v in row.items() if v is not None})
    out["it_dependencies"] = rows
    return out


def _read_part2b(reading: Reading, book, index: int) -> dict:
    L, c = reading.layout, reading.cfg
    sheet, cols = book[L.P2B], L.P2B_COLS
    top = L.dependency_block_row(index)
    out: dict = {
        "planned_capacity": _clean(
            "planned_capacity", sheet.cell(top, cols["planned_capacity"]).value
        )
    }
    rows = []
    for slot in range(c.DEPENDENCY_SLOTS):
        r = L.dependency_block_row(index, slot)
        row = {
            key: _clean(key, sheet.cell(r, col).value)
            for key, col in cols.items()
            if key.startswith(("up_", "down_"))
        }
        row = {k: v for k, v in row.items() if v is not None}
        if row:
            rows.append(row)
    out["dependencies"] = rows
    return out


def _check_orphans(reading: Reading, book, index: int) -> None:
    """Data on a function row whose name (Part 1, column B) is empty."""
    L = reading.layout
    checks = (
        (L.P1, [L.P1_FIRST_ROW + index], range(L.P1_LOSS_COL, L.P1_SUGGESTED_COL + 1)),
        (L.P3, [L.ONE_ROW_FIRST + index], range(3, 3 + len(L.P3_FIELDS))),
        (L.P4, [L.ONE_ROW_FIRST + index], range(3, 3 + len(L.P4_FIELDS))),
    )
    for name, rows, columns in checks:
        for r in rows:
            for col in columns:
                if _text(book[name].cell(r, col).value) is not None:
                    reading.error(
                        f"Row for function {index + 1} has data but no function name "
                        "(Part 1, column B).",
                        name, _ref(col, r),
                    )  # fmt: skip
                    return


def read_workbook(data: bytes, user: User) -> Reading:
    book = open_book(data)
    reading = Reading()
    if (message := _template_problem(book, user)) is not None:
        reading.error(message)
        return reading
    reading.is_template = True
    meta = _meta(book)
    version_id = meta.get("config_version_id")
    if meta.get("version") == "1.0" or version_id in (None, "0"):
        version = (
            db.session.scalar(
                db.select(BiancaConfigVersion).where(BiancaConfigVersion.code == "V1")
            )
            or config.seed()
        )
    else:
        version = (
            db.session.get(BiancaConfigVersion, int(version_id))
            if version_id and version_id.isdigit()
            else None
        )
    if version is None or version.status not in {"active", "retired"}:
        reading.error("The workbook's published configuration version is unavailable.")
        return reading
    reading.cfg = config.Configuration(version.payload, version.id, version.code)
    reading.layout = L.for_config(reading.cfg)
    if meta.get("version") == L.TEMPLATE_VERSION:
        if meta.get("config_version") != version.code:
            reading.error("The workbook configuration code and ID do not match.")
            return reading
        for i, period in enumerate(reading.cfg.PERIODS):
            for start in (
                reading.layout.P1_LOSS_COL,
                reading.layout.P1_REG_COL,
                reading.layout.P1_CUST_COL,
            ):
                if _text(book[L.P1].cell(L.P1_HEADER_ROW, start + i).value) != period:
                    reading.error("The impact headers do not match the workbook configuration.")
                    return reading
        for code, row in reading.layout.RA_GRADE_ROWS.items():
            if _text(book[L.RA].cell(row, 2).value) != reading.cfg.STAFF_GRADES[code]:
                reading.error("The personnel categories do not match the workbook configuration.")
                return reading
    reading.payload["config_version_id"] = version.id
    _read_header(reading, book)
    functions = [
        fn for i in range(reading.cfg.MAX_FUNCTIONS) if (fn := _read_function(reading, book, i))
    ]
    reading.payload["functions"] = functions
    return reading


# --- building the BIA ---------------------------------------------------------------------


def _schema_problems(error: ValidationError) -> list[Problem]:
    out = []
    for item in error.errors():
        where = " > ".join(str(x) for x in item["loc"])
        out.append(Problem("error", f"{where}: {item['msg']}"))
    return out


def _build(data: bytes, user: User, bia: BiancaAssessment | None):
    """Read the file and put it on a new draft (or `bia`); returns (bia, reading). Nothing is
    committed: the caller commits or rolls back."""
    reading = read_workbook(data, user)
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
    for message in completeness.problems(bia):
        reading.error(message)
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


def preview(data: bytes, user: User, bia: BiancaAssessment | None = None) -> dict:
    bia, reading = _build(data, user, bia)
    db.session.rollback()
    return summary(reading, bia)


def import_new(data: bytes, user: User) -> tuple[BiancaAssessment | None, dict]:
    bia, reading = _build(data, user, None)
    if reading.errors:
        db.session.rollback()
        return None, summary(reading, None)
    db.session.commit()
    return bia, summary(reading, bia)


def import_into(bia: BiancaAssessment, data: bytes, user: User) -> tuple[bool, dict]:
    done, reading = _build(data, user, bia)
    if reading.errors:
        db.session.rollback()
        return False, summary(reading, None)
    db.session.commit()
    return done is not None, summary(reading, bia)


__all__ = ["MAX_BYTES", "import_into", "import_new", "preview", "read_workbook"]
