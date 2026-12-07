"""Import from Excel: a building and its RA from the official workbook, filled in by hand.

The workbooks are the ones the downloads fill (`reports/excel.py`): *HO Risk Assessment
Location – Version 2025 – r4* for head office buildings and *Risk Assessment Location – Version
2025-2026 – Cabang rev4* for branches. A workbook BCM Tools exported reads back the same.

`read_workbook` turns a workbook into what BCM Tools stores, without saving anything:
- LRP (front): the building or branch name, address and region, the LIC and LICOM (a name and a
  phone in one cell), the names in the sign-off boxes, and the emergency contacts (Section B).
- LRP(rating): every hazard's ratings, existing mitigation and action plan, matched to the RA
  configuration's hazards by their number (the "No." column).
- HO only, the LCP sheets: occupants (Section C) with their continuity strategy (Section F), the
  recovery team and the call tree. The branch workbook has none.
Rows BCM Tools can't store as they are (a contact without a phone, a placeholder such as
"Sesuai Tab LRP (front)") are left out and listed as warnings with their sheet and cell.

`run_import` then creates the building (or uses one that exists), saves its profile and creates
a draft RA with the ratings, through the same services (and checks) as the pages.
"""

from __future__ import annotations

import io
import re
import warnings as python_warnings
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

import openpyxl
from pydantic import ValidationError

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaLocation, User
from ...models.ra import KIND_INPUTS, LEVELS, RATING_TEXT_FIELDS, REASONS
from ...schemas.ra import (
    AssessmentCreate,
    CallTreeEntryIn,
    ContactIn,
    ImportOptions,
    LocationCreate,
    OccupantIn,
    RatingIn,
    RecoveryTeamMemberIn,
)
from ..auth import users as user_directory
from ..sanitize import clean_filename, clean_text
from ..scca.workdays import local_today
from . import activity, assessments, divisions, locations, regions, signoff, windows
from .access import signer_problem
from .calculator import hazard_issues, rate_hazard
from .formula import active_version, load_config
from .reports.excel import (
    CONTACT_SLOTS,
    DATE_CELL,
    DETAILS,
    DUE_CELL,
    ID_CELL,
    LAYOUTS,
    REASON_CELL,
)

MAX_BYTES = 10 * 1024 * 1024
FRONT, RATING = "LRP (front)", "LRP(rating)"
OCCUPANTS, STRATEGY = "LCP-Profil Pengguna Gedung", "Strategi Keberlanjutan Bisnis"
TEAM, CALL_TREE = "LCP-Recovery Team Structure", "LCP-Call Tree"
TEMPLATES = {
    "head_office": "HO Risk Assessment Location – Version 2025 – r4",
    "branch": "Risk Assessment Location – Version 2025-2026 – Cabang rev4",
}
KIND_LABELS = {"head_office": "Head office building", "branch": "Branch"}
WORKBOOK_NAMES = {"head_office": "HO", "branch": "Cabang"}

# Words the workbook uses for "nothing here", and the template's own prompts.
EMPTY_WORDS = {"", "-", "–", "n/a", "na", "tba", "none", "nil"}
PLACEHOLDER = re.compile(r"^\s*(\[.*\]|contoh\s*:)", re.IGNORECASE | re.DOTALL)
HONORIFIC = re.compile(
    r"^(?:bp\.?|bpk\.?|bapak|pak|ibu|bu|sdr\.?|sdri\.?|mr\.?|mrs\.?|ms\.?)\s+", re.IGNORECASE
)
PHONE_LABEL = re.compile(r"\b(?:no\.?\s*)?(?:hp|wa|telp?\.?)\b\s*[:.]?", re.IGNORECASE)
PHONE_TAIL = re.compile(r"(\+?\d[\d\s\-().]{6,})\s*$")
NUMBERED = re.compile(r"^\s*\d+\.\s*")
TEAM_HEADINGS = (
    ("damage assessment", "damage_assessment_team"),
    ("emergency response", "emergency_response_team"),
    ("core support", "core_support_team"),
)
YES = {"ya", "yes", "y"}
NO = {"tidak", "no", "t", "n"}


@dataclass
class Warning:
    """A note on the workbook. `error`: a required input is missing or can't be read, as SCCA's
    import says, and the workbook can't be imported until it is fixed. `warning`: imported, or
    left for the form (e.g. a hazard not rated yet)."""

    sheet: str
    cell: str | None
    message: str
    level: str = "warning"


@dataclass
class Person:
    """A name and phone written in one cell, e.g. "Bp. Legiran HP: 081312262739"."""

    text: str | None
    name: str | None
    phone: str | None


@dataclass
class Signer:
    box: int
    heading: str | None
    name: str | None
    designation: str | None
    signed_on: date | None


@dataclass
class Workbook:
    kind: str
    name: str | None = None
    address: str | None = None
    region: str | None = None
    lic: Person | None = None
    licom: Person | None = None
    signers: list[Signer] = field(default_factory=list)
    contacts: list[dict] = field(default_factory=list)
    occupants: list[dict] = field(default_factory=list)
    recovery_team: list[dict] = field(default_factory=list)
    call_tree: list[dict] = field(default_factory=list)
    # Per hazard number: the inputs, mitigation and action plan.
    ratings: dict[int, dict] = field(default_factory=dict)
    risk_summary: str | None = None
    warnings: list[Warning] = field(default_factory=list)
    # From the RA HO / RA Branch Details sheet, when the workbook has it and it is filled in.
    reason: str | None = None
    building_code: str | None = None
    due_date: date | None = None
    details_date: date | None = None

    @property
    def has_lcp(self) -> bool:
        return self.kind == "head_office"

    def warn(self, sheet: str, cell: str | None, message: str) -> None:
        self.warnings.append(Warning(sheet, cell, message))

    def error(self, sheet: str, cell: str | None, message: str) -> None:
        self.warnings.append(Warning(sheet, cell, message, "error"))

    @property
    def errors(self) -> list[Warning]:
        return [note for note in self.warnings if note.level == "error"]

    @property
    def assessment_date(self) -> date | None:
        if self.details_date:
            return self.details_date
        dates = [signer.signed_on for signer in self.signers if signer.signed_on]
        return min(dates) if dates else None


# --- cells -----------------------------------------------------------------------------------


def _text(value) -> str | None:
    """A cell as clean text: numbers without a trailing .0, the template's prompts as None.
    Every value is sanitised first (`sanitize.clean_text`): what was written is kept, but control
    and invisible characters (zero-width, bidirectional overrides) are dropped, line breaks,
    tabs and look-alike spaces are made plain, and lines are trimmed."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        value = value.date().isoformat()
    text = clean_text(str(value))
    if not text or PLACEHOLDER.match(text):
        return None
    return text


def _value(text: str | None) -> str | None:
    """None for the workbook's words for nothing (N/A, -, TBA)."""
    return None if text is None or text.strip().lower() in EMPTY_WORDS else text


def _int(text: str | None) -> int | None:
    if text is None:
        return None
    digits = text.replace(".", "").replace(",", "").strip()
    return int(digits) if digits.isdigit() else None


def _flag(text: str | None) -> bool | None:
    word = (text or "").strip().lower()
    return True if word in YES else False if word in NO else None


def _person(text: str | None) -> Person | None:
    if text is None:
        return None
    one_line = " ".join(text.split())
    name, phone = one_line, None
    label = PHONE_LABEL.search(one_line)
    if label:
        name, phone = one_line[: label.start()], one_line[label.end() :]
    else:
        tail = PHONE_TAIL.search(one_line)
        if tail:
            name, phone = one_line[: tail.start()], tail.group(1)
    name = HONORIFIC.sub("", name.strip(" ,;:-–")).strip() or None
    phone = (phone or "").strip(" ,;:-–") or None
    return Person(text=text, name=name, phone=phone)


def _date(text: str | None) -> date | None:
    if not text:
        return None
    for pattern in ("%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %B %Y"):
        try:
            return datetime.strptime(text.strip(), pattern).date()
        except ValueError:
            continue
    # A cell Excel turned into a date reads as "2026-11-27 00:00:00".
    try:
        return datetime.strptime(text.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _rating(text: str | None):
    """N/A, 1–5 or None (blank). Anything else is a problem, returned as False."""
    if text is None:
        return None
    word = text.strip().upper()
    if word in ("N/A", "NA"):
        return "N/A"
    if word.isdigit() and 1 <= int(word) <= 5:
        return int(word)
    return False


class _Sheet:
    def __init__(self, sheet):
        self.sheet = sheet

    def __call__(self, ref: str) -> str | None:
        return _text(self.sheet[ref].value)

    def row(self, number: int, columns: str) -> dict[str, str | None]:
        return {column: self(f"{column}{number}") for column in columns}

    @property
    def max_row(self) -> int:
        return self.sheet.max_row


# --- reading ---------------------------------------------------------------------------------


def _open(data: bytes):
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a workbook of 10 MB or less."})
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ValidationFailed({"file": "Use the .xlsx workbook (an .xls file can't be read)."})
    try:
        with python_warnings.catch_warnings():
            python_warnings.simplefilter("ignore")
            return openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    except Exception as error:  # noqa: BLE001 (any unreadable file is the same answer)
        raise ValidationFailed({"file": "This file can't be read as an Excel workbook."}) from error


def _kind(book) -> str:
    if FRONT not in book.sheetnames or RATING not in book.sheetnames:
        raise ValidationFailed(
            {
                "file": "This isn't an RA workbook: it needs the LRP (front) and LRP(rating) "
                "sheets of the HO or Cabang template."
            }
        )
    front = _Sheet(book[FRONT])
    label = (front("D10") or "").lower()
    if "cabang" in label or "region" in (front("D11") or "").lower():
        return "branch"
    if "gedung" in label or TEAM in book.sheetnames:
        return "head_office"
    raise ValidationFailed({"file": "Neither the HO nor the Cabang template: check the workbook."})


def read_workbook(data: bytes) -> Workbook:
    book = _open(data)
    result = Workbook(kind=_kind(book))
    layout = LAYOUTS[result.kind]
    _read_front(_Sheet(book[FRONT]), result, layout)
    _read_ratings(_Sheet(book[RATING]), result, layout)
    if DETAILS[result.kind] in book.sheetnames:
        _read_details(_Sheet(book[DETAILS[result.kind]]), result)
    if result.has_lcp:
        if OCCUPANTS in book.sheetnames:
            _read_occupants(book, result)
        if TEAM in book.sheetnames:
            _read_team(_Sheet(book[TEAM]), result)
        if CALL_TREE in book.sheetnames:
            _read_call_tree(_Sheet(book[CALL_TREE]), result)
    return result


def _read_details(sheet: _Sheet, result: Workbook) -> None:
    """RA HO / RA Branch Details: each value in a fixed cell of column C. The reason, the
    assessment and renewal dates and the building ID are read; the rest is entered in BCM Tools."""
    name = DETAILS[result.kind]
    reason = _value(sheet(REASON_CELL))
    if reason:
        match = next(
            (key for key, label in REASONS.items() if label.lower() == reason.lower()), None
        )
        if match:
            result.reason = match
        else:
            result.warn(
                name,
                REASON_CELL,
                f'Reason "{_short(reason)}" is not one of the reasons: choose it in the form.',
            )
    for key, cell, label in (
        ("details_date", DATE_CELL, "Assessment date"),
        ("due_date", DUE_CELL, "Renewal date"),
    ):
        text = _value(sheet(cell))
        if not text:
            continue
        parsed = _date(text)
        if parsed is None:
            result.warn(
                name,
                cell,
                f'{label}: "{_short(text)}" is not a date. Use dd/mm/yyyy, e.g. 16/09/2026.',
            )
        else:
            setattr(result, key, parsed)
    result.building_code = _value(sheet(ID_CELL))


def _read_front(sheet: _Sheet, result: Workbook, layout: dict) -> None:
    result.name = sheet(layout["name"])
    result.address = sheet(layout["address"])
    if layout["region"]:
        result.region = sheet(layout["region"])
    result.lic = _person(sheet(layout["lic"]))
    result.licom = _person(sheet(layout["licom"]))
    # Required on the front page, as SCCA's header: the import stops until they are filled in.
    required = [
        ("name", result.name, "Building name"),
        ("address", result.address, "Address"),
        ("region", result.region, "Region"),
        ("lic", result.lic and result.lic.name, "LIC name"),
        ("licom", result.licom and result.licom.name, "LICOM name"),
        ("licom", result.licom and result.licom.phone, "LICOM phone"),
    ]
    for key, value, label in required:
        if layout[key] and not _value(value):
            result.error(FRONT, layout[key], f"{label}: required.")
    for box, ref in enumerate(layout["boxes"], start=1):
        text = sheet(ref)
        if not text:
            continue
        lines = [line.strip() for line in text.split("\n")]
        heading = next((line.rstrip(",") for line in lines if line), None)
        found = {}
        for line in lines:
            key, _, value = line.partition(":")
            if key.strip().lower() in ("name", "designation", "date") and _:
                found[key.strip().lower()] = _value(_text(value)) or None
        if found.get("date") and _date(found["date"]) is None:
            result.error(
                FRONT,
                ref,
                f'Sign-off box {box}: "{_short(found["date"])}" is not a date. '
                "Use e.g. 16-Sep-2026.",
            )
        result.signers.append(
            Signer(
                box=box,
                heading=heading,
                name=found.get("name"),
                designation=found.get("designation"),
                signed_on=_date(found.get("date")),
            )
        )
    _read_contacts(sheet, result, layout)


def _read_contacts(sheet: _Sheet, result: Workbook, layout: dict) -> None:
    for index, row in enumerate(layout["wardens"], start=1):
        lines = (sheet(f"D{row}") or "").split("\n")
        name = _value(_text(" ".join(lines[1:])))
        contact = {
            "kind": "floor_warden",
            "name": name,
            "phone": _value(sheet(f"F{row}")),
            "group_name": _value(sheet(f"F{row + 1}")),
            "floor": sheet(f"F{row + 2}"),
        }
        _add_contact(result, contact, f"D{row}", f"Floor warden {index}")
    more = layout["more_wardens"]
    extra = sheet(f"F{more}")
    if extra:
        parsed = [_warden_line(line) for line in extra.split("\n") if NUMBERED.match(line)]
        if parsed:
            for offset, contact in enumerate(parsed, start=len(layout["wardens"]) + 1):
                _add_contact(result, contact, f"F{more}", f"Floor warden {offset}")
        else:
            result.warn(
                FRONT,
                f"F{more}",
                f'"Floor Warden 6 dst" says "{_short(extra)}": the wardens it refers to are not '
                "in the workbook.",
            )
    for kind, label in CONTACT_SLOTS.items():
        row = layout[kind]
        lines = [line.strip() for line in (sheet(f"D{row}") or "").split("\n") if line.strip()]
        names = [name for line in lines[1:] if (name := _text(NUMBERED.sub("", line)))]
        phones = _numbered_lines(sheet(f"F{row}"))
        addresses = _numbered_lines(sheet(f"F{row + 1}"))
        count = max(len(names), len(phones), len(addresses))
        for index in range(count):
            name = names[index] if index < len(names) else None
            if not name and (index < len(phones) or index < len(addresses)):
                # e.g. "DAMKAR 1" with a phone and an address but no name.
                name = {"hospital": "Rumah Sakit", "police": "Polisi"}.get(
                    kind, "Pemadam Kebakaran"
                )
                result.warn(FRONT, f"D{row}", f'{label} has no name: imported as "{name}".')
            contact = {
                "kind": kind,
                "name": name,
                "phone": _value(phones[index]) if index < len(phones) else None,
                "address": addresses[index] if index < len(addresses) else None,
            }
            _add_contact(result, contact, f"D{row}", f"{label} {index + 1}")


def _numbered_lines(text: str | None) -> list[str]:
    if not text:
        return []
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if len(lines) > 1 and all(NUMBERED.match(line) for line in lines):
        return [NUMBERED.sub("", line) for line in lines]
    return [" ".join(lines)]


def _warden_line(line: str) -> dict:
    """A line BCM Tools writes under "Floor Warden 6 dst": "1. Name – HP 0812 (Group, Lantai 3)"."""
    text = NUMBERED.sub("", line).strip()
    details = re.search(r"\(([^)]*)\)\s*$", text)
    group = floor = None
    if details:
        parts = [part.strip() for part in details.group(1).split(",")]
        for part in parts:
            if part.lower().startswith("lantai "):
                floor = part[7:].strip()
            elif part:
                group = part
        text = text[: details.start()].strip()
    name, _, phone = text.partition(" – HP ")
    return {
        "kind": "floor_warden",
        "name": name.strip() or None,
        "phone": phone.strip() or None,
        "group_name": group,
        "floor": floor,
    }


def _add_contact(result: Workbook, contact: dict, cell: str, label: str) -> None:
    if not any(value for key, value in contact.items() if key != "kind"):
        return
    needed = ["name", "phone"] + (
        ["group_name", "floor"] if contact["kind"] == "floor_warden" else ["address"]
    )
    missing = [key for key in needed if not contact.get(key)]
    if missing:
        words = {"name": "name", "phone": "phone", "group_name": "group", "floor": "floor"}
        missing_text = _either([words.get(key, key) for key in missing])
        result.error(
            FRONT,
            cell,
            f"{label}{' (' + contact['name'] + ')' if contact.get('name') else ''} has no "
            f"{missing_text}: required.",
        )
        return
    result.contacts.append({key: value for key, value in contact.items() if value is not None})


def _read_ratings(sheet: _Sheet, result: Workbook, layout: dict) -> None:
    no_column = layout["no_column"]
    for number in range(12, min(sheet.max_row, 90) + 1):
        no = _int(sheet(f"{no_column}{number}"))
        if no is None or not 1 <= no <= 99:
            continue
        values: dict = {}
        for name, column in layout["inputs"].items():
            text = sheet(f"{column}{number}")
            if name == "residual_probability" and text is None and result.kind == "head_office":
                text = sheet(f"P{number}")  # typed over the =Q formula
            rating = _rating(text)
            if rating is False:
                result.error(
                    RATING,
                    f"{column}{number}",
                    f'Hazard {no}: "{_short(text)}" is not a rating. Use N/A or 1 to 5.',
                )
                rating = None
            values[name] = rating
        values["mitigation"] = sheet(f"{layout['mitigation']}{number}")
        values["action_plan"] = sheet(f"{layout['action']}{number}")
        values["_row"] = number
        result.ratings[no] = values
    result.risk_summary = sheet(layout["summary"])


def _read_occupants(book, result: Workbook) -> None:
    profile = _Sheet(book[OCCUPANTS])
    units = []
    for number in _unit_rows(profile):
        row = profile.row(number, "BCDEFGHIJK")
        unit = {
            "floor": _value(row["B"]),
            "directorate": _value(row["C"]),
            "unit_name": row["D"],
            "employee_count": _int(row["E"]),
            "disabled_count": _int(row["F"]),
            "pregnant_count": _int(row["G"]),
            "pregnant_due_dates": _value(row["H"]),
            "shift_work": _flag(row["I"]),
            "shift_times": _value(row["J"]),
            "company": _value(row["K"]),
            "_row": number,
        }
        for column, key in (
            ("E", "employee_count"),
            ("F", "disabled_count"),
            ("G", "pregnant_count"),
        ):
            if _value(row[column]) and unit[key] is None:
                result.error(
                    OCCUPANTS,
                    f"{column}{number}",
                    f'{row["D"]}: "{_short(row[column])}" is not a number.',
                )
        for key in ("disabled_count", "pregnant_count"):
            if (
                unit[key] is not None
                and unit["employee_count"] is not None
                and unit[key] > unit["employee_count"]
            ):
                result.error(
                    OCCUPANTS,
                    f"D{number}",
                    f"{row['D']}: more {key.split('_')[0]} employees than employees.",
                )
                unit[key] = None
        units.append(unit)
    if STRATEGY in book.sheetnames:
        strategy = _Sheet(book[STRATEGY])
        rows = list(_unit_rows(strategy))
        for index, number in enumerate(rows):
            row = strategy.row(number, "BCDEFGHI")
            values = {
                "mtd": _value(row["F"]),
                "has_bcp": _flag(row["G"]),
                "alternate_site": _flag(row["H"]),
                "remarks": _value(row["I"]),
            }
            if index < len(units) and _same(units[index]["unit_name"], row["D"]):
                units[index].update(values)
                continue
            match = next(
                (
                    unit
                    for unit in units
                    if _same(unit["unit_name"], row["D"]) and "mtd" not in unit
                ),
                None,
            )
            if match is not None:
                match.update(values)
                continue
            # A unit only in Section F.
            result.warn(
                STRATEGY,
                f"D{number}",
                f"{row['D']} is in Section F but not in Section C: imported without its "
                "headcount details.",
            )
            units.append(
                {
                    "floor": _value(row["B"]),
                    "directorate": _value(row["C"]),
                    "unit_name": row["D"],
                    "employee_count": _int(row["E"]),
                    **values,
                    "_row": number,
                }
            )
    result.occupants = units


def _unit_rows(sheet: _Sheet):
    """Rows of the units: from the first unit name under the "Lantai" heading to TOTAL."""
    start = None
    for number in range(1, min(sheet.max_row, 400) + 1):
        if (sheet(f"B{number}") or "").lower() == "lantai":
            start = number + 1
            break
    if start is None:
        return
    for number in range(start, min(sheet.max_row, start + 2000) + 1):
        b, d = sheet(f"B{number}"), sheet(f"D{number}")
        if "total" in ((b or "") + " " + (d or "")).lower().split():
            return
        if (b or "").lower().startswith("note"):
            return
        if d and (sheet(f"E{number}") or "").lower() not in ("jumlah", "karyawan"):
            yield number


def _same(a: str | None, b: str | None) -> bool:
    return " ".join((a or "").lower().split()) == " ".join((b or "").lower().split())


def _read_team(sheet: _Sheet, result: Workbook) -> None:
    """The recovery team table: the Location Recovery Team rows, then a heading row for each
    level 2 team ("Damage Assessment Team (DAT):"). A role is written once above its people."""
    start = None
    for number in range(1, min(sheet.max_row, 200) + 1):
        if (sheet(f"B{number}") or "").lower() == "level" or (
            sheet(f"C{number}") or ""
        ).lower() == "location recovery team":
            start = number + 1
            break
    if start is None:
        result.warn(TEAM, None, "The recovery team table wasn't found: nothing imported.")
        return
    team, role = "location_recovery_team", None
    for number in range(start, sheet.max_row + 1):
        row = sheet.row(number, "BCDEFGHIJ")
        heading = (row["C"] or "").lower()
        found = next((code for words, code in TEAM_HEADINGS if words in heading), None)
        if found and (row["C"] or "").rstrip().endswith(":"):
            team, role = found, None
            continue
        if row["C"]:
            role = _one_line(row["C"])
        name = next((row[c] for c in "FG" if _value(row[c])), None)
        mobile = next((_value(row[c]) for c in "IH" if _value(row[c])), None)
        if not name and not mobile:
            continue
        this_role = role
        if (row["D"] or "").lower() == "lantai" and row["E"] or row["E"] and not row["D"]:
            # Floor wardens by floor: "Floor Warden" with Lantai B1, GF, 1…
            this_role = f"{role or 'Floor Warden'} (lantai {row['E']})"
        member = {
            "team": team,
            "role": this_role or "-",
            "name": _one_line(name) or "-",
            "mobile": mobile or "-",
            "home_phone": _value(row["J"]),
        }
        # Text counts ("Sesuai dokumen BCP masing-masing"); a blank role, name or mobile is "-"
        # (the workbook often points elsewhere, e.g. "Sesuai Tab LRP (front)" for the wardens).
        missing = [w for w, v in (("role", this_role), ("name", name), ("mobile", mobile)) if not v]
        if missing:
            result.warn(
                TEAM,
                f"C{number}",
                f"{member['role']} – {member['name']} has no {_either(missing)}: "
                'imported with "-".',
            )
        result.recovery_team.append(member)


def _read_call_tree(sheet: _Sheet, result: Workbook) -> None:
    """Each level's table: a caller (often a merged cell, sometimes written over two rows such
    as "Albert Suhandinata" / "/ Crispina Arumardi (Alt.)") and the people they call."""
    level = None
    blocks: list[dict] = []  # {"level", "caller": [parts], "rows": [(number, row)]}
    current = None
    for number in range(1, sheet.max_row + 1):
        row = sheet.row(number, "BCDEF")
        b = _one_line(row["B"]) or ""
        heading = re.match(r"level\s*([123])\b", b, re.IGNORECASE)
        if heading:
            level, current = int(heading.group(1)), None
            continue
        if level is None or b.lower() == "nama" or (row["E"] or "").lower() == "hp":
            continue
        if not any(row.values()):
            current = None
            continue
        if b:
            last = current["caller"][-1] if current and current["caller"] else ""
            if current and (b.startswith("/") or last.rstrip().endswith(("–", "-", "/"))):
                current["caller"].append(b)
            else:
                current = {"level": level, "caller": [b], "rows": []}
                blocks.append(current)
        elif current is None:
            current = {"level": level, "caller": [], "rows": []}
            blocks.append(current)
        current["rows"].append((number, row))
    for block in blocks:
        caller = " ".join(" ".join(block["caller"]).split()) or None
        for number, row in block["rows"]:
            if not row["C"]:
                continue
            contact = _one_line(row["C"])
            mobile = _value(row["E"])
            # Text counts for the mobile ("Sesuai dokumen BCP masing-masing"); the division may
            # be blank. A blank caller or mobile is "-".
            missing = [
                word for word, value in (("caller", caller), ("mobile", mobile)) if not value
            ]
            if missing:
                result.warn(
                    CALL_TREE,
                    f"C{number}",
                    f"Level {block['level']}: {contact} has no {_either(missing)}: imported with "
                    '"-".',
                )
            result.call_tree.append(
                {
                    "level": block["level"],
                    "caller": caller or "-",
                    "contact_name": contact,
                    "division": _one_line(row["D"]),
                    "mobile": mobile or "-",
                    "home_phone": _value(row["F"]),
                }
            )


def _one_line(text: str | None) -> str | None:
    """Lines of one cell on one line: "Legiran" / "Emergency Response Team (ERT)" becomes
    "Legiran · Emergency Response Team (ERT)"."""
    if text is None:
        return None
    return " · ".join(" ".join(line.split()) for line in text.split("\n") if line.strip())


def _either(words: list[str]) -> str:
    """ "phone", "phone or address", "phone, group or floor"."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


def _short(text: str, length: int = 60) -> str:
    one = " ".join(text.split())
    return one if len(one) <= length else one[: length - 1] + "…"


# --- preview ---------------------------------------------------------------------------------


def _user_view(user: User | None) -> dict | None:
    if user is None:
        return None
    return {
        "id": user.id,
        "display_name": user.display_name,
        "email": user.email,
        "mobile_phone": user.mobile_phone,
    }


def match_user(name: str | None) -> dict:
    """Users the name may be: the one to suggest (a single exact or close match) and others."""
    if not name:
        return {"user": None, "candidates": []}
    found = user_directory.search(name, limit=6)
    exact = [user for user in found if _same(user.display_name, name)]
    chosen = exact[0] if len(exact) == 1 else found[0] if len(found) == 1 else None
    return {"user": _user_view(chosen), "candidates": [_user_view(user) for user in found[:5]]}


def match_location(kind: str, name: str | None) -> RaLocation | None:
    if not name:
        return None
    return db.session.scalars(
        db.select(RaLocation).where(
            RaLocation.kind == kind,
            db.func.lower(RaLocation.name) == name.strip().lower(),
            RaLocation.deleted_at.is_(None),
        )
    ).first()


POSTAL_CODE = re.compile(r"\b(\d{5})\s*$")


def postal_code(address: str | None) -> str | None:
    """The postal code an Indonesian address usually ends with ("… Tangerang 15224")."""
    found = POSTAL_CODE.search((address or "").strip().rstrip("."))
    return found.group(1) if found else None


def match_region(text: str | None) -> str | None:
    """The directory region the workbook's region text names, ignoring case and spacing."""
    if not text:
        return None
    wanted = " ".join(text.lower().split())
    for item in regions.tree():
        if " ".join(item["region"].lower().split()) == wanted:
            return item["region"]
    return None


def _hazard_codes(kind: str) -> dict[int, object]:
    version = active_version(kind)
    if version is None:
        raise ValidationFailed({"file": "RA configuration has no active version for this kind."})
    return {hazard.no: hazard for hazard in version.hazards}


def rating_items(result: Workbook) -> list[RatingIn]:
    hazards = _hazard_codes(result.kind)
    inputs = KIND_INPUTS[result.kind]
    items = []
    for no, values in sorted(result.ratings.items()):
        hazard = hazards.get(no)
        if hazard is None:
            continue
        body = {name: values.get(name) for name in inputs}
        body["mitigation"] = (values.get("mitigation") or None) and values["mitigation"][:3000]
        body["action_plan"] = (values.get("action_plan") or None) and values["action_plan"][:3000]
        items.append(RatingIn(code=hazard.code, **body))
    return items


def _missing(result: Workbook) -> list[dict]:
    """What BCM Tools needs that this workbook can't give: asked for on the review page."""
    items = [
        {
            "field": "province",
            "label": "Province, city, district and postal code",
            "why": "The workbook has one address cell. BCM Tools keeps the parts separately.",
        },
        {"field": "period_year", "label": "Period", "why": "The workbook has no period."},
        {
            "field": "reason",
            "label": "Reason for assessment",
            "why": "The workbook doesn't say why the RA is made.",
        },
        {
            "field": "licom_user_id",
            "label": "LICOM as a BCM Tools user",
            "why": "The workbook has a name and a phone. BCM Tools signs off with user accounts.",
        },
        {
            "field": "signers",
            "label": "Signers",
            "why": "The sign-off boxes hold names, not user accounts. Pick the signers on the "
            "Sign-off tab.",
        },
        {
            "field": "organization",
            "label": "Organization (directorate, group, level) and map pin",
            "why": "Not in the workbook: add them on the building's Details and Map tabs.",
        },
    ]
    if result.assessment_date is None:
        items.insert(
            2,
            {
                "field": "assessment_date",
                "label": "Assessment date",
                "why": "No date in the sign-off boxes.",
            },
        )
    if result.kind == "branch" and regions.tree() and not match_region(result.region):
        items.insert(
            1,
            {
                "field": "region",
                "label": "Region and area from the region directory",
                "why": "The workbook's region isn't one of the directory's regions. It is kept as "
                "the region description.",
            },
        )
    if result.kind == "branch":
        items.append(
            {
                "field": "lcp",
                "label": "Occupants, recovery team and call tree",
                "why": "The Cabang workbook has no LCP sheets. Add them on the branch's profile "
                "tabs.",
            }
        )
    return items


def _check_draft(result: Workbook, draft: RaAssessment) -> None:
    """The workbook goes into a draft of its own kind. A workbook naming another building is
    still taken, with a warning (the draft keeps its building)."""
    kind = draft.formula_version.kind
    if result.kind != kind:
        raise ValidationFailed(
            {
                "file": f"This is the {WORKBOOK_NAMES[result.kind]} workbook. "
                f"This RA takes the {WORKBOOK_NAMES[kind]} one."
            }
        )
    building = draft.location.name if draft.location else None
    if result.name and building and not _same(result.name, building):
        result.warn(
            FRONT,
            LAYOUTS[result.kind]["name"],
            f"The workbook names {_short(result.name)}. Its values go into this RA of {building}.",
        )


def preview(
    data: bytes, filename: str | None, user: User | None, draft: RaAssessment | None = None
) -> dict:
    """What the workbook holds, lacks and must fix. With `draft`: for replacing that draft."""
    result = read_workbook(data)
    if draft is not None:
        _check_draft(result, draft)
    hazards = _hazard_codes(result.kind)
    matrix = load_config(active_version(result.kind)).matrix
    inputs = KIND_INPUTS[result.kind]
    rated, counts, rows = 0, {"gross": {}, "residual": {}}, []
    for no, values in sorted(result.ratings.items()):
        hazard = hazards.get(no)
        if hazard is None:
            result.warn(
                RATING, f"row {values['_row']}", f"Hazard {no} isn't in RA configuration: left out."
            )
            continue
        stored = {name: assessments.to_stored(values.get(name)) for name in inputs}
        outcome = rate_hazard(stored, matrix, result.kind)
        # Rated as on the RA itself: every rating given and no open issue (e.g. no existing
        # mitigation where the workbook asks for one).
        texts = {name: values.get(name) for name in RATING_TEXT_FIELDS}
        complete = outcome.is_rated and not hazard_issues(stored, texts, outcome, result.kind)
        rated += complete
        for side in ("gross", "residual"):
            level = getattr(outcome, f"{side}_level", None)
            if level in LEVELS:
                counts[side][level] = counts[side].get(level, 0) + 1
        rows.append(
            {
                "no": no,
                "code": hazard.code,
                "short_name": hazard.short_name,
                "complete": complete,
                "gross_level": getattr(outcome, "gross_level", None),
                "residual_level": getattr(outcome, "residual_level", None),
            }
        )
    missing_numbers = sorted(set(hazards) - set(result.ratings))
    if missing_numbers:
        result.warn(
            RATING,
            None,
            f"No row for hazard {', '.join(map(str, missing_numbers))}: they start empty.",
        )
    existing = match_location(result.kind, result.name)
    lic_match = match_user(result.lic.name if result.lic else None)
    lic_is_me = bool(user and lic_match["user"] and lic_match["user"]["id"] == user.id)
    if result.lic and result.lic.name and not lic_is_me:
        result.warn(
            FRONT,
            LAYOUTS[result.kind]["lic"],
            f"The workbook's LIC is {result.lic.name}. In BCM Tools the person who imports is "
            "the LIC (the assessor).",
        )
    division_names = {d.name.lower(): d for d in divisions.list_divisions(result.kind)}
    for unit in result.occupants:
        division = division_names.get((unit.get("unit_name") or "").lower())
        if (
            division is not None
            and unit.get("mtd")
            and division.mtd
            and unit["mtd"].lower() != division.mtd.lower()
        ):
            result.warn(
                STRATEGY,
                f"F{unit['_row']}",
                f"{unit['unit_name']}: the workbook's MTD {unit['mtd']} becomes the division "
                f"list's {division.mtd}.",
            )
    year = (result.assessment_date or local_today()).year
    return {
        "filename": clean_filename(filename),
        "kind": result.kind,
        "kind_label": KIND_LABELS[result.kind],
        "template": TEMPLATES[result.kind],
        "location": {
            "name": result.name,
            "address": result.address,
            "region": result.region,
            # Suggestions for the review page: the postal code at the end of the address, and
            # the directory region the branch's region text names.
            "zip_code": postal_code(result.address),
            "region_match": match_region(result.region) if result.kind == "branch" else None,
        },
        "existing": _existing_view(existing, year),
        "lic": {**asdict(result.lic), **lic_match, "is_me": lic_is_me} if result.lic else None,
        "licom": {**asdict(result.licom), **match_user(result.licom.name)}
        if result.licom
        else None,
        "signers": [
            {
                **asdict(signer),
                "signed_on": signer.signed_on.isoformat() if signer.signed_on else None,
            }
            for signer in result.signers
        ],
        "assessment_date": result.assessment_date.isoformat() if result.assessment_date else None,
        "period_year": year,
        # From RA HO / RA Branch Details (null on the official workbook).
        "reason": result.reason,
        "due_date": result.due_date.isoformat() if result.due_date else None,
        "building_code": result.building_code,
        "contacts": result.contacts,
        "occupants": [_public(unit) for unit in result.occupants],
        "recovery_team": result.recovery_team,
        "call_tree": result.call_tree,
        "ratings": {
            "total": len(hazards),
            "found": len(rows),
            "rated": rated,
            "counts": counts,
            "items": rows,
        },
        "risk_summary": result.risk_summary,
        "missing": _missing(result),
        "warnings": [asdict(item) for item in result.warnings],
        "errors": len(result.errors),
        "can_import": not result.errors,
        "draft": {"id": draft.id, "ref_no": draft.ref_no} if draft is not None else None,
    }


def _public(row: dict) -> dict:
    return {key: value for key, value in row.items() if not key.startswith("_")}


OPEN_STATUSES = ("draft", "in_signoff")


def _open_view(location: RaLocation) -> dict | None:
    """The building's RA still in progress (draft or in approval): no other RA can be made for
    it until that one is final, so the card doesn't offer one."""
    row = next((a for a in location.assessments if a.status in OPEN_STATUSES), None)
    if row is None:
        return None
    return {
        "id": row.id,
        "kind": location.kind,
        "ref_no": row.ref_no,
        "period_year": row.period_year,
        "status": row.status,
        "revision_state": signoff.revision_state(row),
    }


def _existing_view(location: RaLocation | None, year: int) -> dict | None:
    if location is None:
        return None
    return {
        "id": location.id,
        "code": location.code,
        "name": location.name,
        # Its registered details, shown read-only on the review page.
        "address": location.address,
        "province": location.province,
        "city": location.city,
        "district": location.district,
        "zip_code": location.zip_code,
        "region": location.region,
        "area": location.area,
        "region_description": location.region_description,
        "is_active": location.is_active,
        "approval_status": location.approval_status,
        "contacts": len(location.contacts),
        "occupants": len(location.occupants),
        "recovery_team": len(location.recovery_team),
        "call_tree": len(location.call_tree),
        "has_period": any(row.period_year == year for row in location.assessments),
        "has_final": any(row.status == "approved" for row in location.assessments),
        "open_assessment": _open_view(location),
    }


# --- import ----------------------------------------------------------------------------------


def _refuse_errors(result: Workbook) -> None:
    """As SCCA's import: a workbook with a missing required input is not imported."""
    if result.errors:
        raise ValidationFailed(
            {
                "file": "Fix the workbook and upload it again: "
                + " ".join(
                    f"[{note.sheet}{' ' + note.cell if note.cell else ''}] {note.message}"
                    for note in result.errors[:8]
                )
            }
        )


def apply_to_draft(
    assessment: RaAssessment,
    data: bytes,
    filename: str | None,
    replace_profile: bool,
    user: User | None,
) -> RaAssessment:
    """Replace an open draft's hazard ratings, existing mitigation and action plans with the
    workbook's, as SCCA's Upload Excel does. A hazard without a row in the workbook is emptied.
    The building, reason, dates, LIC, LICOM, signers and review years stay. With
    `replace_profile`, the building's contacts (and LCP sheets, HO) are replaced too."""
    signoff.ensure_draft(assessment)
    result = read_workbook(data)
    _check_draft(result, assessment)
    _refuse_errors(result)
    try:
        profile = _profile_items(result)
        ratings = rating_items(result)
    except ValidationError as error:
        raise ValidationFailed(
            {"file": f"A row of the workbook can't be stored: {error.errors()[0]['msg']}"}
        ) from error
    kind = result.kind
    present = {item.code for item in ratings}
    empty = {name: None for name in KIND_INPUTS[kind]}
    for hazard in assessment.formula_version.hazards:
        if hazard.code not in present:
            ratings.append(RatingIn(code=hazard.code, **empty, mitigation=None, action_plan=None))
    known = {hazard.code for hazard in assessment.formula_version.hazards}
    unknown = sorted(present - known)
    if unknown:
        raise ValidationFailed(
            {
                "file": f"This RA is on {assessment.formula_version.code}, which has no hazard "
                f"{', '.join(unknown)}. Move it to the active version first."
            }
        )

    saved = {}
    location = assessment.location
    if replace_profile and location is not None:
        parts = (
            ("contacts", "occupants", "recovery_team", "call_tree")
            if result.has_lcp
            else ("contacts",)
        )
        setters = {
            "contacts": locations.set_contacts,
            "occupants": locations.set_occupants,
            "recovery_team": locations.set_recovery_team,
            "call_tree": locations.set_call_tree,
        }
        for part in parts:
            if profile[part]:
                setters[part](location, profile[part], user)
                saved[part] = len(profile[part])

    assessment = assessments.set_ratings(assessment, ratings, user)
    activity.record(
        "draft_replaced_from_workbook",
        user,
        assessment,
        filename=clean_filename(filename),
        ratings=len(present),
        parts=saved,
        warnings=len(result.warnings),
    )
    db.session.commit()
    return assessment


def parse_options(raw: str | None) -> ImportOptions:
    try:
        return ImportOptions.model_validate_json(raw or "{}")
    except ValidationError as error:
        raise ValidationFailed(
            {
                ".".join(str(part) for part in item["loc"]) or "options": item["msg"]
                for item in error.errors()
            }
        ) from error


def _profile_items(result: Workbook) -> dict[str, list]:
    division_ids = {d.name.lower(): d.ref for d in divisions.list_divisions(result.kind)}
    occupants = []
    for unit in result.occupants:
        values = _public(unit)
        values["unit_name"] = (values.get("unit_name") or "")[:500] or None
        division_id = division_ids.get((values.get("unit_name") or "").lower())
        occupants.append(
            OccupantIn(
                division_id=division_id,
                **{k: v for k, v in values.items() if k in OccupantIn.model_fields},
            )
        )
    return {
        "contacts": [ContactIn(**row) for row in result.contacts],
        "occupants": occupants,
        "recovery_team": [RecoveryTeamMemberIn(**row) for row in result.recovery_team],
        "call_tree": [CallTreeEntryIn(**row) for row in result.call_tree],
    }


def run_import(
    data: bytes,
    filename: str | None,
    options: ImportOptions,
    kind: str,
    user: User | None,
    permissions,
) -> dict:
    """Create (or reuse) the building, save its profile from the workbook and create the draft
    RA with the ratings. `kind` is the workbook's (the API checked the user may edit it)."""
    from . import scope

    result = read_workbook(data)
    if result.kind != kind:
        raise ValidationFailed(
            {"file": "The workbook changed between the review and the import. Upload it again."}
        )
    _refuse_errors(result)
    try:
        profile = _profile_items(result)
        ratings = rating_items(result)
    except ValidationError as error:
        raise ValidationFailed(
            {"file": f"A row of the workbook can't be stored: {error.errors()[0]['msg']}"}
        ) from error

    location = None
    if options.location_id is not None:
        location = db.session.get(RaLocation, options.location_id)
        if location is None or location.deleted_at is not None:
            raise ValidationFailed({"location_id": "Choose an existing location."})
        if location.kind != kind:
            raise ValidationFailed(
                {"location_id": f"This workbook is for a {KIND_LABELS[kind].lower()}: choose one."}
            )
        if not location.is_active:
            raise ValidationFailed({"location_id": "This location is inactive."})
        if options.assessment is not None and not location.assessable:
            raise ValidationFailed(
                {"location_id": "This location was rejected, so no assessment can be made for it."}
            )
    elif options.location is None:
        raise ValidationFailed(
            {"location": "Complete the building's details, or choose an existing one."}
        )

    version = active_version(kind)
    plan = options.assessment
    if plan is not None:
        licom = db.session.get(User, plan.licom_user_id)
        problem = signer_problem(licom, kind)
        if problem:
            raise ValidationFailed({"assessment.licom_user_id": problem})
        has_final = location is not None and any(
            row.status == "approved" for row in location.assessments
        )
        # A "Windows only" reason waits for its window (or an exception): refused before the
        # building is created.
        windows.check_start(
            kind,
            plan.reason or ("annual_review" if has_final else "new_building"),
            location,
            name=(options.location.name if options.location else None) or result.name,
        )
        # A new building's first RA (or one picked as New building) can be back-dated this
        # year, not to an earlier year (as New assessment).
        problem = assessments.new_building_date_problem(
            plan.reason or ("annual_review" if has_final else "new_building"),
            plan.assessment_date,
        )
        if problem:
            raise ValidationFailed({"assessment.assessment_date": problem})
        if location is not None:
            reason = plan.reason or ("annual_review" if has_final else None)
            scope.check_pick(location, reason, user, permissions)
            clash = next(
                (
                    row
                    for row in location.assessments
                    if row.period_year == plan.period_year and row.status != "approved"
                ),
                None,
            )
            if clash is not None or (
                any(row.period_year == plan.period_year for row in location.assessments)
                and plan.reason != "structural_change"
            ):
                raise ValidationFailed(
                    {
                        "assessment.period_year": (
                            f"This location already has an assessment for {plan.period_year}."
                        )
                    }
                )

    created = location is None
    if created:
        details = options.location.model_dump(exclude_none=True)
        body = {
            "kind": kind,
            "name": details.pop("name", None) or result.name,
            "address": details.pop("address", None) or result.address,
            **details,
        }
        if kind == "branch":
            # The region and area are the directory's (picked on the review page, or the region
            # the workbook names); the workbook's own text is kept as the region description.
            has_directory = bool(regions.tree())
            body["region"] = details.get("region") or (
                match_region(result.region) if has_directory else result.region
            )
            body["region_description"] = details.get("region_description") or result.region
        else:
            body.pop("region", None)
            body.pop("area", None)
        try:
            create = LocationCreate.model_validate(
                {key: value for key, value in body.items() if value is not None}
            )
        except ValidationError as error:
            raise ValidationFailed(
                {
                    f"location.{'.'.join(map(str, item['loc']))}": item["msg"]
                    for item in error.errors()
                }
            ) from error
        try:
            location = locations.create(create, user)
        except ValidationFailed as error:
            # The building's own checks (name taken, region not in the directory) answer for
            # the review page's building fields.
            raise ValidationFailed(
                {f"location.{key}": message for key, message in error.details.items()}
            ) from error

    saved = {}
    if created or options.replace_profile:
        parts = (
            ("contacts", "occupants", "recovery_team", "call_tree")
            if result.has_lcp
            else ("contacts",)
        )
        setters = {
            "contacts": locations.set_contacts,
            "occupants": locations.set_occupants,
            "recovery_team": locations.set_recovery_team,
            "call_tree": locations.set_call_tree,
        }
        for part in parts:
            if profile[part]:
                setters[part](location, profile[part], user)
                saved[part] = len(profile[part])

    assessment = None
    if plan is not None:
        create = AssessmentCreate(
            location_id=location.id,
            period_year=plan.period_year,
            assessment_date=plan.assessment_date,
            licom_user_id=plan.licom_user_id,
            **{
                key: getattr(plan, key)
                for key in ("reason", "lic_phone", "licom_phone", "due_date")
                if getattr(plan, key)
            },
        )
        assessment = assessments.create(create, version, user)
        assessment = assessments.set_ratings(assessment, ratings, user)

    activity.record(
        "workbook_imported",
        user,
        location,
        filename=clean_filename(filename),
        new_building=created,
        parts=saved,
        ratings=len(ratings) if assessment else 0,
        ref_no=assessment.ref_no if assessment else None,
        warnings=len(result.warnings),
    )
    db.session.commit()
    return {
        "location": {
            "id": location.id,
            "code": location.code,
            "name": location.name,
            "kind": location.kind,
            "created": created,
        },
        "assessment": {"id": assessment.id, "ref_no": assessment.ref_no, "kind": kind}
        if assessment
        else None,
        "saved": saved,
        "ratings": len(ratings) if assessment else 0,
        "warnings": [asdict(item) for item in result.warnings],
    }
