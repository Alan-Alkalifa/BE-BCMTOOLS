"""Upload Excel: an SCCA read from the SCCA Tools workbook.

The workbook is the one the Excel report fills (`reports/excel.py`): the same sheets and cells,
read back. `GET /api/scca/imports/template` gives it empty on the active configuration; a
workbook BCM Tools exported reads back to the same SCCA.

`read_workbook` turns a workbook into what an SCCA stores, without saving anything, and lists
what it couldn't take as notes with their sheet and cell: an *error* stops the upload, a
*warning* doesn't (the value is left out or converted, and says so). Values are never corrected
silently.

Not taken from the workbook, whatever it holds: the CIMBN recovery architecture standard block
(the configuration's), an interdependency's category, RTO, RPO and DR capacity (the linked
application's current final SCCA's), the computed scores and category (calculated here), the
status and the approvals.

A user's upload (`preview`, `run_import`, `apply_to_draft`) must be the BCM Tools template of
the active configuration, and always gives a draft, through the same services and checks as the
forms. Administration > SCCA migration (`migration.py`) reads signed workbooks with this reader.
"""

from __future__ import annotations

import io
import re
import warnings as python_warnings
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

import openpyxl
from flask import current_app
from pydantic import ValidationError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import Application, SccaAssessment, SccaFormulaVersion, User
from ...models.scca import CATEGORIES, RECOVERY_KINDS
from ...schemas.scca.assessment import (
    AnswerIn,
    AssessmentCreate,
    AssessmentUpdate,
    InterdependencyIn,
    RecoveryValueIn,
)
from ..admin import applications
from ..sanitize import clean_text
from . import assessments
from . import config as scca_config
from .calculator import calculate, missing_codes
from .formula import load_config
from .recovery import FIELD_LISTS, PERCENT_DR_CAPACITY_KINDS
from .reports import excel, layout, workbook_builder
from .reports.context import PLEASE_SELECT, ReportData, build_report_data
from .workdays import local_today

MAX_BYTES = 10 * 1024 * 1024
# What a workbook may hold once unzipped. openpyxl keeps every cell in memory (about 25 bytes of
# RAM per byte of sheet XML), and XML compresses well: a 100 KB upload can unzip to 45 MB of
# cells and take 1.2 GB of RAM. The SCCA Tools workbook is about 1.2 MB unzipped, its sheet XML
# well under 1 MB, so these leave plenty of room for filled-in workbooks.
MAX_UNZIPPED_BYTES = 64 * 1024 * 1024
MAX_XML_BYTES = 12 * 1024 * 1024
TOO_BIG_UNZIPPED = (
    "This workbook is too large once opened. Delete unused sheets, rows and pictures, or use"
    " the BCM Tools template, then upload again."
)
DETAILS_TITLE = "SCCA details (BCM Tools)"
NEEDED_SHEETS = (excel.RATING, excel.A3, excel.RESULT)
EMPTY_WORDS = {"", "-", "–", "—", "n/a", "tba", "tbd", "none", "nil", PLEASE_SELECT.lower()}
YES = {"yes", "y", "ya", "true"}
NO = {"no", "n", "tidak", "false"}
HOURS = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:h|hr|hrs|hour|hours|jam)?\.?\s*$", re.IGNORECASE)
CODE_SUFFIX = re.compile(r"^(?P<name>.*?)\s*\((?P<code>[^()]+)\)\s*$")
DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%m-%Y", "%d %B %Y")
HEADER_LABELS = {
    "application_name": "Application name",
    "application_description": "Application description",
    "assessment_date": "Assessment date",
    "application_owner": "Application owner",
    "it_support": "IT support",
    "business_stakeholders": "Business stakeholders",
    "assessor": "Assessor",
    "country": "Country",
    "vendor_name": "Vendor name",
    "deployment_model": "Deployment model",
    "customer_facing": "Customer facing",
    "business_days": "Business days",
    "business_hours": "Business hours",
}
REQUIRED_HEADER = (
    "business_stakeholders",
    "country",
    "vendor_name",
    "deployment_model",
    "customer_facing",
    "business_days",
    "business_hours",
)
A3_LISTS = {"rto": "hours", "rpo": "rpo", "processing_mode": "processing_mode"}
A3_LISTS["dependency"] = "dependency"
RECOVERY_LABELS = {
    "availability_sla": "Availability/SLA (%)",
    "mtd": "MTD (hours)",
    "rto": "RTO (hours)",
    "rpo": "RPO",
    "ha": "HA (Prod / DR)",
    "dr_capacity": "DR capacity (%)",
    "instance_type": "Instance",
    "dr_type": "DR type",
}
KIND_LABELS = {
    "current_it": "Current IT committed values",
    "business": "Business requirements",
    "regulatory": "Regulatory requirements",
    "final": "Final system characteristics",
}


@dataclass
class Note:
    level: str  # error | warning | info
    sheet: str
    cell: str | None
    message: str


@dataclass
class Signer:
    box: int
    name: str | None
    designation: str | None
    sub_dir: str | None


@dataclass
class Workbook:
    """What a workbook holds, in the application's own values."""

    is_template: bool = False
    template_version: str | None = None
    # The very hidden `_meta` sheet BCM Tools writes since 10 Dec 2026 (version, status,
    # configuration hash, cell map); None for older workbooks and the official form.
    meta: dict | None = None
    # False: not the V4.2 form (other sheets or questions); only the header was read.
    layout_ok: bool = True
    layout_problem: str | None = None
    header: dict = field(default_factory=dict)
    # From the SCCA details sheet of a BCM Tools workbook, when filled in.
    application_code: str | None = None
    assessment_reason: str | None = None
    due_date: date | None = None
    # The DR Decision Tree answers of the SCCA details sheet (the outcome is never read).
    dr: dict = field(default_factory=dict)
    answers: list[dict] = field(default_factory=list)
    interdependencies: list[dict] = field(default_factory=list)
    recovery: list[dict] = field(default_factory=list)
    override_type: str | None = None
    override_category: str | None = None
    justification: str | None = None
    cim_ref_no: str | None = None
    signers: list[Signer] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)

    def note(self, level: str, sheet: str, cell: str | None, message: str) -> None:
        self.notes.append(Note(level, sheet, cell, message))

    @property
    def errors(self) -> list[Note]:
        return [note for note in self.notes if note.level == "error"]


# --- cells -----------------------------------------------------------------------------------


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = clean_text(str(value)) if not isinstance(value, datetime | date) else str(value)
    text = (text or "").strip()
    return None if text.lower() in EMPTY_WORDS else text


def _date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _number_text(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else str(round(number, 3))


def _percent(value) -> tuple[str | None, bool]:
    """(the percentage as text, whether it could be read). A percent cell holds 0.995."""
    if value is None or isinstance(value, bool):
        return None, True
    if isinstance(value, int | float):
        number = float(value) * 100 if 0 <= float(value) <= 1 else float(value)
        return _number_text(round(number, 3)), True
    text = _text(value)
    if text is None:
        return None, True
    try:
        return _number_text(float(text.replace("%", "").replace(",", ".").strip())), True
    except ValueError:
        return None, False


def _item(cfg, name: str, text: str):
    """The list item `text` names: by its code, its label or its report text."""
    wanted = text.strip().lower()
    for row in cfg.items(name, active_only=False):
        if wanted in {row.code.lower(), row.label.lower(), row.report.lower()}:
            return row
    return None


def _choice(cfg, name: str, value) -> tuple[str | None, str | None]:
    """(the code, the problem). Hours also read "4", "4 jam", "4 hrs" as the 4-hour item."""
    text = _text(value)
    if text is None:
        return None, None
    found = _item(cfg, name, text)
    if found is None and name == "hours":
        match = HOURS.match(text)
        if match:
            found = _item(cfg, name, _number_text(float(match.group(1).replace(",", "."))))
    if found is not None:
        return found.code, None
    accepted = ", ".join(row.label for row in cfg.items(name))
    return None, f'"{_short(text)}" is not one of: {accepted}.'


def _short(text: str, length: int = 60) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


def _flag(value) -> bool | None:
    if isinstance(value, bool):
        return value
    text = (_text(value) or "").lower()
    return True if text in YES else False if text in NO else None


class _Sheet:
    def __init__(self, sheet, name: str):
        self.sheet, self.name = sheet, name

    def __call__(self, ref: str):
        return self.sheet[ref].value


# --- reading ---------------------------------------------------------------------------------


def open_book(data: bytes):
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a workbook of 10 MB or less."})
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValidationFailed(
            {
                "file": "This workbook is password protected or an old .xls file. Save it as "
                ".xlsx without a password."
            }
        )
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ValidationFailed({"file": "Use the .xlsx workbook."})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if any(info.filename.lower().endswith("vbaproject.bin") for info in members):
            raise ValidationFailed(
                {"file": "This workbook has macros (.xlsm). Save it as .xlsx and upload again."}
            )
        # The sizes come from the zip's directory; zipfile stops at the stated size and fails
        # the CRC check on more, so a member can't unzip to more than it says.
        unzipped = sum(info.file_size for info in members)
        xml = sum(
            info.file_size
            for info in members
            if info.filename.lower().endswith((".xml", ".rels", ".vml"))
        )
        if unzipped > MAX_UNZIPPED_BYTES or xml > MAX_XML_BYTES:
            raise ValidationFailed({"file": TOO_BIG_UNZIPPED})
    try:
        with python_warnings.catch_warnings():
            python_warnings.simplefilter("ignore")
            return openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as error:  # noqa: BLE001 (any unreadable file is the same answer)
        raise ValidationFailed({"file": "This file can't be read as an Excel workbook."}) from error


def _details(book) -> dict[str, object]:
    """The SCCA details sheet BCM Tools adds: label (column A) -> value (column B)."""
    if excel.DETAILS not in book.sheetnames:
        return {}
    sheet = book[excel.DETAILS]
    if _text(sheet["A1"].value) != DETAILS_TITLE:
        return {}
    rows = {"__title__": DETAILS_TITLE}
    for row in sheet.iter_rows(min_row=2, max_row=60, max_col=2):
        label = _text(row[0].value)
        if label:
            rows[label.lower()] = row[1].value
    return rows


DR_LABELS = {
    "dr_alt_process": "dr: alternate business process (yes/no)",
    "dr_alt_process_note": "dr: alternate business process, description",
    "dr_business_accepts": "dr: business accepts running without dr (yes/no)",
    "dr_accept_note": "dr: acceptance justification",
    "dr_accepted_by": "dr: accepted by (business owner)",
}


def _dr_answers(details: dict) -> dict:
    """The two DR questions and their texts; a blank or unclear answer stays unanswered."""
    values: dict = {}
    for name, label in DR_LABELS.items():
        text = _text(details.get(label))
        if text is None:
            continue
        if name in {"dr_alt_process", "dr_business_accepts"}:
            lowered = text.lower()
            if lowered in YES:
                values[name] = True
            elif lowered in NO:
                values[name] = False
        else:
            values[name] = text[:2000]
    return values


def _rating_rows(sheet) -> dict[str, int]:
    rows = {}
    for row in range(1, min(sheet.max_row, 200) + 1):
        code = sheet[f"B{row}"].value
        if isinstance(code, str) and re.fullmatch(r"[CIAP]\d", code.strip()):
            rows[code.strip()] = row
    return rows


def _layout_problem(book, version: SccaFormulaVersion) -> str | None:
    missing = [name for name in NEEDED_SHEETS if name not in book.sheetnames]
    if missing:
        return "It has no " + ", ".join(missing) + " sheet."
    found = set(_rating_rows(book[excel.RATING]))
    wanted = {question.code for question in version.questions}
    if found != wanted:
        return (
            f"Its SCC_Rating sheet has {len(found)} questions, not the {len(wanted)} of "
            f"{version.code}: it is another version of the form."
        )
    return None


def read_workbook(data: bytes, version: SccaFormulaVersion) -> Workbook:
    book = open_book(data)
    cfg = scca_config.for_version(version)
    result = Workbook()
    result.meta = layout.read_meta(book)
    details = _details(book)
    if details:
        result.is_template = True
        result.template_version = _text(details.get("configuration version"))
        result.application_code = _text(details.get("application code"))
        reason = _text(details.get("reason for assessment"))
        if reason:
            found = _item(cfg, "assessment_reason", reason)
            result.assessment_reason = found.code if found else None
        result.due_date = _date(details.get("renewal (due) date"))
        result.dr = _dr_answers(details)
    result.layout_problem = _layout_problem(book, version)
    result.layout_ok = result.layout_problem is None
    if excel.RATING in book.sheetnames:
        _read_header(_Sheet(book[excel.RATING], excel.RATING), result)
    if not result.layout_ok:
        return result
    _read_answers(book[excel.RATING], result, version)
    _read_interdependencies(book[excel.A3], result, cfg)
    outcome = _Sheet(book[excel.RESULT], excel.RESULT)
    _read_application(outcome, result, cfg)
    _read_recovery(outcome, result, cfg)
    _read_override(outcome, book, result)
    _read_signers(outcome, result, cfg)
    return result


def _read_header(sheet: _Sheet, result: Workbook) -> None:
    for name, ref in excel.HEADER_CELLS.items():
        value = sheet(ref)
        if name == "assessment_date":
            parsed = _date(value)
            if parsed is None and _text(value):
                result.note(
                    "error",
                    sheet.name,
                    ref,
                    f'Assessment date "{_short(_text(value))}" is not a date: '
                    "use e.g. 16-Sep-2026.",
                )
            result.header[name] = parsed
        else:
            result.header[name] = _text(value)


def _read_answers(sheet, result: Workbook, version: SccaFormulaVersion) -> None:
    rows = _rating_rows(sheet)
    for question in version.questions:
        row = rows[question.code]
        raw = _text(sheet[f"E{row}"].value)
        justification = _text(sheet[f"F{row}"].value)
        if raw is None:
            if justification:
                result.note(
                    "warning",
                    excel.RATING,
                    f"E{row}",
                    f"{question.code} has a justification but no rating: left out.",
                )
            continue
        rating = None
        labels = {option.label.strip().lower(): option.rating for option in question.options}
        if raw.lower() in labels:
            rating = labels[raw.lower()]
        else:
            match = re.match(r"^\s*([1-5])\b", raw)
            rating = int(match.group(1)) if match else None
        allowed = {option.rating for option in question.options}
        if rating is None or rating not in allowed:
            accepted = ", ".join(
                option.label for option in sorted(question.options, key=lambda o: -o.rating)
            )
            result.note(
                "error",
                excel.RATING,
                f"E{row}",
                f'{question.code}: "{_short(raw)}" is not a rating. Pick one of: {accepted}.',
            )
            continue
        if justification and len(justification) > 2000:
            result.note(
                "error",
                excel.RATING,
                f"F{row}",
                f"{question.code}: the justification is longer than 2,000 characters.",
            )
            continue
        result.answers.append(
            {"code": question.code, "rating": rating, "justification": justification}
        )


def split_name(text: str) -> tuple[str, str | None]:
    """ "CIMB One (CIMBONE)" -> ("CIMB One", "CIMBONE"); the export prints the code this way."""
    match = CODE_SUFFIX.match(text)
    if match and match.group("name") and " " not in match.group("code").strip():
        return match.group("name").strip(), match.group("code").strip()
    return text.strip(), None


def _read_interdependencies(sheet, result: Workbook, cfg) -> None:
    for direction, (first, last) in excel.A3_BLOCKS.items():
        for row in range(first, last + 1):
            cells = {key: sheet[f"{column}{row}"].value for column, key in excel.A3_COLUMNS}
            name = _text(cells["system_name"])
            if name is None:
                if any(_text(cells[key]) for key in ("rto", "rpo", "dependency", "workaround")):
                    result.note(
                        "warning",
                        excel.A3,
                        f"B{row}",
                        "This row has values but no application name: left out.",
                    )
                continue
            item = {"direction": direction, "row": row, "system_name": name}
            category = _text(cells["criticality_category"])
            item["criticality_category"] = next(
                (c for c in CATEGORIES if category and c.lower() == category.lower()), None
            )
            for key, name_of_list in A3_LISTS.items():
                column = next(c for c, k in excel.A3_COLUMNS if k == key)
                code, problem = _choice(cfg, name_of_list, cells[key])
                if problem:
                    level = "warning" if key in {"rto", "rpo"} else "error"
                    result.note(level, excel.A3, f"{column}{row}", f"{name}: {problem}")
                item[key] = code
            percent, readable = _percent(cells["dr_capacity"])
            if not readable:
                result.note(
                    "warning", excel.A3, f"F{row}", f"{name}: the DR capacity is not a number."
                )
            item["dr_capacity"] = percent
            item["workaround"] = _text(cells["workaround"])
            result.interdependencies.append(item)


def _read_application(sheet: _Sheet, result: Workbook, cfg) -> None:
    for name, ref in excel.APPLICATION_CELLS.items():
        value = sheet(ref)
        if name == "customer_facing":
            flag = _flag(value)
            if flag is None and _text(value):
                result.note(
                    "error",
                    sheet.name,
                    ref,
                    f'Customer facing "{_short(_text(value))}": Yes or No.',
                )
            result.header[name] = flag
        elif name in assessments.CHOICE_FIELDS:
            code, problem = _choice(cfg, assessments.CHOICE_FIELDS[name], value)
            if problem:
                result.note("error", sheet.name, ref, f"{HEADER_LABELS[name]}: {problem}")
            result.header[name] = code
        else:
            result.header[name] = _text(value)


def _read_recovery(sheet: _Sheet, result: Workbook, cfg) -> None:
    rows: dict[str, dict] = {}
    for (kind, name), ref in excel.RECOVERY_CELLS.items():
        if kind == "cimbn_standard":
            continue  # the configuration's, never the workbook's
        value = sheet(ref)
        label = f"{KIND_LABELS[kind]} · {RECOVERY_LABELS[name]}"
        if name in FIELD_LISTS:
            parsed, problem = _choice(cfg, FIELD_LISTS[name], value)
        elif name == "dr_capacity" and kind == "final":
            parsed, problem = _choice(cfg, "dr_capacity", value)
        elif name == "availability_sla" or (
            name == "dr_capacity" and kind in PERCENT_DR_CAPACITY_KINDS
        ):
            parsed, readable = _percent(value)
            problem = None if readable else "Must be a number from 0 to 100."
            if parsed is not None and not 0 <= float(parsed) <= 100:
                parsed, problem = None, "Must be a number from 0 to 100."
        else:
            parsed, problem = _text(value), None
        if problem:
            result.note("error", sheet.name, ref, f"{label}: {problem}")
        if parsed is not None:
            rows.setdefault(kind, {"kind": kind})[name] = parsed
    result.recovery = [rows[kind] for kind in RECOVERY_KINDS if kind in rows]


def _read_override(sheet: _Sheet, book, result: Workbook) -> None:
    result.justification = _text(sheet("I20"))
    result.cim_ref_no = _text(sheet("J25"))
    category = _text(sheet("H24"))
    upgrade = downgrade = False
    if excel.SWITCHES in book.sheetnames:
        upgrade = book[excel.SWITCHES]["B32"].value is True
        downgrade = book[excel.SWITCHES]["B33"].value is True
    if upgrade and downgrade:
        result.note("error", excel.RESULT, "H20", "Tick Upgrade or Downgrade, not both.")
        return
    if not (upgrade or downgrade):
        if category:
            result.note(
                "warning",
                excel.RESULT,
                "H24",
                "A new category is typed in but neither Upgrade nor Downgrade is ticked: the "
                "calculated category is kept.",
            )
        return
    found = next((c for c in CATEGORIES if category and c.lower() == category.lower()), None)
    if found is None:
        result.note(
            "error",
            excel.RESULT,
            "H24",
            "Upgrade or Downgrade is ticked: type the new category ("
            + ", ".join(CATEGORIES)
            + ").",
        )
        return
    result.override_type = "upgrade" if upgrade else "downgrade"
    result.override_category = found


def _after_colon(value) -> str | None:
    text = _text(value)
    if text is None:
        return None
    return _text(text.split(":", 1)[1]) if ":" in text else text


def _read_signers(sheet: _Sheet, result: Workbook, cfg) -> None:
    for box, (column, name_row, designation_row, sub_dir_row) in excel.SIGNOFF_BOXES.items():
        name = _after_colon(sheet(f"{column}{name_row}"))
        if not name:
            continue
        result.signers.append(
            Signer(
                box=box,
                name=name,
                designation=_after_colon(sheet(f"{column}{designation_row}")),
                sub_dir=_after_colon(sheet(f"{column}{sub_dir_row}")) if sub_dir_row else None,
            )
        )


# --- the template ----------------------------------------------------------------------------


def build_template(version: SccaFormulaVersion, application: Application | None = None) -> bytes:
    """The SCCA Tools workbook of `version` with nothing filled in (the header of
    `application` when one is given, from its latest SCCA), carrying the SCCA details sheet
    that marks it as the BCM Tools template."""
    blank = SccaAssessment(formula_version=version, application_name="", status="draft")
    last = applications.latest_assessment(application) if application is not None else None
    if application is not None:
        blank.application_code = application.application_code
        blank.application_name = application.application_name
        blank.application_description = application.description
    if last is not None:
        for name in ("application_description", "business_stakeholders", *REQUIRED_HEADER):
            setattr(blank, name, getattr(last, name))
    try:
        with db.session.no_autoflush:
            data: ReportData = build_report_data(blank)
    finally:
        if blank in db.session:
            db.session.expunge(blank)
    data.ref_no = "Template"
    data.gaps = []
    return excel.render_excel(data, version, kind="template")


def version_template(version: SccaFormulaVersion) -> bytes:
    """The blank template of `version`. A published version never changes, so its file is
    kept on disk (config SCCA_TEMPLATE_CACHE, default instance/scca_templates; empty turns it
    off), keyed by the version, its configuration hash, the builder and the day (the template
    carries the date). A draft is built on every download."""
    if version.status == "draft":
        return build_template(version)
    setting = current_app.config.get("SCCA_TEMPLATE_CACHE")
    if setting == "":
        return build_template(version)
    folder = Path(setting or Path(current_app.instance_path) / "scca_templates")
    name = re.sub(r"[^A-Za-z0-9.]+", "-", version.code)
    key = f"{workbook_builder.config_hash(version)}-{workbook_builder.builder_hash()}"
    path = folder / f"{name}-{key}-{local_today():%Y%m%d}.xlsx"
    try:
        return path.read_bytes()
    except OSError:
        pass
    data = build_template(version)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
    except OSError:
        current_app.logger.warning("SCCA template cache not writable: %s", folder)
    return data


def version_template_filename(version: SccaFormulaVersion) -> str:
    """SCCA_Template_<version>[_DRAFT]_<YYYYMMDD>.xlsx (the day in WIB)."""
    code = re.sub(r"[^A-Za-z0-9.]+", "-", version.code)
    draft = "_DRAFT" if version.status == "draft" else ""
    return f"SCCA_Template_{code}{draft}_{local_today():%Y%m%d}.xlsx"


def template_filename(version: SccaFormulaVersion, application: Application | None = None) -> str:
    code = re.sub(r"[^A-Za-z0-9]+", "-", application.application_code) if application else ""
    return f"SCCA_Upload-template_{version.code}{'_' + code if code else ''}.xlsx"


# --- matching --------------------------------------------------------------------------------


def match_application(name: str | None, code: str | None = None) -> Application | None:
    """The application a workbook names: by its code, or by exactly its name."""
    if code:
        found = applications.by_code(code)
        if found is not None:
            return found
    if not name:
        return None
    plain, suffix = split_name(name)
    if suffix:
        found = applications.by_code(suffix)
        if found is not None:
            return found
    for wanted in dict.fromkeys((name, plain)):
        found = applications.by_code(wanted)
        if found is not None:
            return found
        rows = db.session.scalars(
            db.select(Application).where(
                db.func.lower(Application.application_name) == wanted.strip().lower()
            )
        ).all()
        if len(rows) == 1:
            return rows[0]
    return None


def link_items(
    rows: Workbook | list[dict], own: Application | None, cfg, need_final: bool = True
) -> tuple[list[InterdependencyIn], list[dict]]:
    """The interdependency rows (of a workbook) that can be saved, and a view of every row
    for the review: `status` ready or left_out with the `reason`."""
    items: list[InterdependencyIn] = []
    view: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for row in rows.interdependencies if isinstance(rows, Workbook) else rows:
        application = match_application(row["system_name"])
        reason = None
        if application is None:
            reason = "Not in the application list."
        elif own is not None and application.id == own.id:
            reason = "This is the SCCA's own application."
        elif not application.is_active:
            reason = f"{application.application_code} is inactive."
        elif (row["direction"], application.id) in seen:
            reason = f"{application.application_code} is listed twice."
        else:
            values = applications.characteristics(application, cfg)
            if values["final"] is None and need_final:
                reason = (
                    f"{application.application_code} has no final SCCA yet: only an application "
                    "with a final SCCA can be added."
                )
        entry = {
            "direction": row["direction"],
            "cell": f"B{row['row']}",
            "name": row["system_name"],
            "application": (
                {
                    "id": application.id,
                    "application_code": application.application_code,
                    "application_name": application.application_name,
                }
                if application
                else None
            ),
            "status": "left_out" if reason else "ready",
            "reason": reason,
        }
        view.append(entry)
        if reason:
            continue
        seen.add((row["direction"], application.id))
        items.append(
            InterdependencyIn(
                direction=row["direction"],
                application_id=application.id,
                system_name=application.application_name,
                criticality_category=row["criticality_category"],
                rto=row["rto"],
                rpo=row["rpo"],
                dr_capacity=row["dr_capacity"],
                processing_mode=row["processing_mode"],
                dependency=row["dependency"],
                workaround=row["workaround"],
            )
        )
    return items, view


# --- a user's upload -------------------------------------------------------------------------


def _check_template(result: Workbook, version: SccaFormulaVersion) -> None:
    """Upload Excel takes only a template or export BCM Tools built from `version`: not one of
    a draft version (D1), not one of another version, and not one made before templates
    followed the configuration (D2; SCCA migration still reads those)."""
    again = "Download the current template (New assessment > Upload Excel) and fill that in."
    if not result.is_template:
        raise ValidationFailed({"file": f"This isn't the BCM Tools SCCA template. {again}"})
    meta = result.meta
    if meta is None:
        raise ValidationFailed(
            {
                "file": "This template was made before templates followed the SCCA "
                f"configuration. {again}"
            }
        )
    if meta.get("status") == "draft":
        raise ValidationFailed(
            {
                "file": f"This template is for draft {meta.get('version') or '?'}. Download the "
                "template of the active version."
            }
        )
    if meta.get("version") != version.code:
        raise ValidationFailed(
            {
                "file": f"This template is for configuration {meta.get('version') or '?'}; this "
                f"SCCA uses {version.code}. {again}"
            }
        )
    if result.template_version != version.code:
        raise ValidationFailed(
            {
                "file": f"This template is for configuration {result.template_version or '?'}; "
                f"the current one is {version.code}. {again}"
            }
        )
    if not result.layout_ok:
        raise ValidationFailed(
            {"file": f"The template's layout was changed. {result.layout_problem} {again}"}
        )


def _note_view(notes: list[Note]) -> list[dict]:
    order = {"error": 0, "warning": 1, "info": 2}
    return [asdict(note) for note in sorted(notes, key=lambda n: order[n.level])]


def preview(
    data: bytes,
    filename: str | None,
    version: SccaFormulaVersion,
    application: Application | None = None,
    draft: SccaAssessment | None = None,
    check_date: bool = True,
) -> dict:
    """What the workbook holds and what is wrong with it; saves nothing."""
    result = read_workbook(data, version)
    _check_template(result, version)
    return review(result, filename, len(data), version, application, draft, check_date)


def review(
    result: Workbook,
    filename: str | None,
    size: int,
    version: SccaFormulaVersion,
    application: Application | None = None,
    draft: SccaAssessment | None = None,
    check_date: bool = True,
    need_final_links: bool = True,
) -> dict:
    cfg = scca_config.for_version(version)
    config = load_config(version)
    notes = list(result.notes)
    own = application or (draft.application if draft is not None else None)
    named = match_application(result.header.get("application_name"), result.application_code)
    if own is not None and result.header.get("application_name") and named is not own:
        notes.append(
            Note(
                "warning",
                excel.RATING,
                "C1",
                f'The workbook is for "{_short(result.header["application_name"])}", not '
                f"{own.application_name}: check it is the right file.",
            )
        )
    when = result.header.get("assessment_date")
    if draft is None:
        if when is None and not any(n.cell == "C3" for n in notes):
            notes.append(Note("error", excel.RATING, "C3", "Assessment date: required."))
        elif when is not None and check_date:
            problem = assessments.assessment_date_problem(when)
            if problem:
                notes.append(Note("error", excel.RATING, "C3", problem))
        for name in REQUIRED_HEADER:
            ref = excel.APPLICATION_CELLS.get(name) or excel.HEADER_CELLS.get(name)
            sheet = excel.RESULT if name in excel.APPLICATION_CELLS else excel.RATING
            if result.header.get(name) in (None, "") and not any(
                n.cell == ref and n.sheet == sheet for n in notes
            ):
                notes.append(Note("error", sheet, ref, f"{HEADER_LABELS[name]}: required."))

    ratings = {row["code"]: row["rating"] for row in result.answers}
    missing = missing_codes(config, ratings)
    unjustified = [row["code"] for row in result.answers if not row["justification"]]
    if missing:
        notes.append(
            Note(
                "warning",
                excel.RATING,
                None,
                f"{len(missing)} question{'s' if len(missing) != 1 else ''} not rated "
                f"({', '.join(missing)}): rate them in the form before you submit.",
            )
        )
    if unjustified:
        notes.append(
            Note(
                "warning",
                excel.RATING,
                None,
                "Justification missing: " + ", ".join(unjustified) + ". Required before Submit.",
            )
        )
    outcome = calculate(config, ratings) if not missing else None
    _items, links = link_items(result, own, cfg, need_final_links)
    for link in links:
        if link["status"] == "left_out":
            direction = "Upstream" if link["direction"] == "upstream" else "Downstream"
            notes.append(
                Note(
                    "warning",
                    excel.A3,
                    link["cell"],
                    f"{direction} {link['name']} is left out. {link['reason']}",
                )
            )
    if links:
        notes.append(
            Note(
                "info",
                excel.A3,
                None,
                "Category, RTO, RPO and DR capacity of each application come from its current "
                "final SCCA, not from the workbook.",
            )
        )
    notes.append(
        Note(
            "info",
            excel.RESULT,
            "O35",
            "The CIMBN recovery architecture standard block comes from the configuration, "
            "not from the workbook.",
        )
    )
    filled = {row["kind"]: len(row) - 1 for row in result.recovery}
    return {
        "file": {"name": filename, "size": size},
        "version": version.code,
        "application": {
            "name": result.header.get("application_name"),
            "code": result.application_code,
            "matched": (
                {
                    "id": named.id,
                    "application_code": named.application_code,
                    "application_name": named.application_name,
                }
                if named
                else None
            ),
        },
        "header": {
            name: (value.isoformat() if isinstance(value, date) else value)
            for name, value in result.header.items()
        },
        "assessment_reason": result.assessment_reason,
        "due_date": result.due_date.isoformat() if result.due_date else None,
        "ratings": {
            "read": len(result.answers),
            "total": len(config.allowed_ratings),
            "missing": missing,
            "unjustified": unjustified,
        },
        "result": (
            {
                "computed_category": outcome.category,
                "cia_level": outcome.cia_level,
                "poloss_level": outcome.poloss_level,
                "override_type": result.override_type,
                "override_category": result.override_category,
                "final_category": result.override_category or outcome.category,
            }
            if outcome
            else None
        ),
        "interdependencies": links,
        "recovery": [
            {"kind": kind, "label": label, "filled": filled.get(kind, 0)}
            for kind, label in KIND_LABELS.items()
        ],
        "signers": [asdict(signer) for signer in result.signers],
        "problems": _note_view(notes),
        "errors": sum(1 for note in notes if note.level == "error"),
        "warnings": sum(1 for note in notes if note.level == "warning"),
        "can_import": not any(note.level == "error" for note in notes),
    }


def _refuse_errors(result: Workbook, extra: list[Note] = ()) -> None:
    errors = [*result.errors, *extra]
    if errors:
        raise ValidationFailed(
            {
                "file": "Fix the workbook and upload it again: "
                + " ".join(
                    f"[{note.sheet}{' ' + note.cell if note.cell else ''}] {note.message}"
                    for note in errors[:8]
                )
            }
        )


def _models(build):
    try:
        return build()
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ValidationFailed({"file": f"The workbook's {where}: {first['msg']}."}) from error


def recovery_items(result: Workbook) -> list[RecoveryValueIn]:
    return [RecoveryValueIn(**row) for row in result.recovery]


def header_values(result: Workbook) -> dict:
    """The header as the Application tab saves it (the people follow the assessor and the
    contributor, so the workbook's owner and IT support names are not taken)."""
    names = ("application_description", *REQUIRED_HEADER)
    return {name: result.header.get(name) for name in names if result.header.get(name) is not None}


def dr_values(result: Workbook) -> dict:
    return dict(result.dr)


def override_values(result: Workbook) -> dict:
    values = {}
    if result.override_type:
        values["override_type"] = result.override_type
        values["override_category"] = result.override_category
    if result.justification:
        values["justification"] = result.justification
    if result.cim_ref_no:
        values["cim_ref_no"] = result.cim_ref_no
    return values


def run_import(
    data: bytes,
    options: dict,
    version: SccaFormulaVersion,
    user: User | None,
    permissions: list[str] | None,
) -> SccaAssessment:
    """A draft from the template, as New assessment creates one: `options` are the form's
    choices (application_id or application_code and name, assessment_reason, due_date,
    contributor_id); everything else is the workbook's."""
    result = read_workbook(data, version)
    _check_template(result, version)
    _refuse_errors(result)
    cfg = scca_config.for_version(version)
    application = (
        db.session.get(Application, options["application_id"])
        if options.get("application_id")
        else None
    )
    links, _view = link_items(result, application, cfg)
    fields = {
        **header_values(result),
        **override_values(result),
        **dr_values(result),
        "application_id": application.id if application else None,
        "application_code": (
            application.application_code
            if application
            else options.get("application_code") or result.application_code
        ),
        "application_name": (
            application.application_name
            if application
            else options.get("application_name") or result.header.get("application_name") or ""
        ),
        "assessment_reason": options.get("assessment_reason") or result.assessment_reason,
        "assessment_date": result.header.get("assessment_date"),
        "due_date": options.get("due_date") or result.due_date,
        "contributor_id": options.get("contributor_id"),
    }
    if not fields["assessment_reason"]:
        raise ValidationFailed({"assessment_reason": "Required."})
    payload = _models(
        lambda: AssessmentCreate(
            **fields,
            answers=[AnswerIn(**row) for row in result.answers],
            interdependencies=links,
            recovery_values=recovery_items(result),
        )
    )
    return assessments.create(payload, version, user, permissions)


def apply_to_draft(
    assessment: SccaAssessment, data: bytes, user: User | None, roles: list[str]
) -> SccaAssessment:
    """Replace a draft's ratings, interdependencies, recovery values, override and header
    details with the template's. The application, reason, dates and people stay."""
    version = assessment.formula_version
    result = read_workbook(data, version)
    _check_template(result, version)
    _refuse_errors(result)
    cfg = scca_config.for_version(version)
    links, _view = link_items(result, assessment.application, cfg)
    update = _models(
        lambda: AssessmentUpdate(
            **header_values(result),
            **override_values(result),
            **dr_values(result),
            recovery_values=recovery_items(result),
        )
    )
    answers = _models(lambda: [AnswerIn(**row) for row in result.answers])
    assessments.set_answers(assessment, answers, user)
    assessments.set_interdependencies(assessment, links, user)
    return assessments.update(assessment, update, user, roles)
