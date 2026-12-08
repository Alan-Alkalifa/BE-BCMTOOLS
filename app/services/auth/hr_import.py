"""Administration > Users > Import from HR file: the HR employee export (.xlsx or .csv).

The file has the HR columns (No, NIP, Emp Name, Directorate, Sub Directorate, Group, Division,
Department, Job Name, Organization Level, Location, Town or City, Province, Email Address,
DS NIP, DS Name, Email DS, Remark), one employee per row. A sheet laid out the other way
(the field names down the first column, one employee per column) is read too. A District (or
Kecamatan) column is optional. A missing column, like an empty cell, leaves the field as it is.

- Rows match an account on NIP, then on email. A matched account gets the HR fields; a new
  person is created without a role and without an invitation, so they can't sign in until an
  administrator gives them a role. Roles, passwords and sign-in are never changed here.
- A row without an email address is skipped (“No email”): that person could never sign in.
- The direct supervisor is linked after every row is written, so a supervisor further down the
  file is still found.
- The preview (`dry_run`) returns the same rows without writing anything.

LDAP will later fill the same columns, so nothing in SCCA changes when it takes over.

- Since 2026-12-02 this file no longer changes the organization structure (Administration >
  Organization structure has its own HR and LDAP unit lists). A person placed in a unit the
  structure does not have is still imported, with a warning (`unit_warnings`).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import asdict, dataclass, field

from openpyxl import load_workbook

from ...errors import ValidationFailed
from ...extensions import db
from ...models import User
from ..admin import audit
from ..bianca import organization
from . import users

MAX_ROWS = 20_000
# HR column → users column (None: read but not stored).
COLUMNS = {
    "no": None,
    "nip": "employee_id",
    "emp name": "display_name",
    "directorate": "directorate",
    "sub directorate": "sub_directorate",
    "group": "org_group",
    "division": "division",
    "department": "department",
    "job name": "job_title",
    "organization level": "org_level",
    "location": "office_location",
    "town or city": "city",
    "province": "province",
    "district": "district",
    "kecamatan": "district",
    "email address": "email",
    "ds nip": "supervisor_nip",
    "ds name": "supervisor_name",
    "email ds": "supervisor_email",
    "remark": None,
}
# Each users column once (two HR headers may name the same one).
HR_FIELDS = tuple(
    dict.fromkeys(column for column in COLUMNS.values() if column and column != "email")
)
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NOT_IN_STRUCTURE = "Unit not in the organization structure"


@dataclass
class Row:
    line: int
    nip: str | None
    name: str | None
    email: str | None
    action: str  # create, update, unchanged, skip, error
    remark: str
    user_id: int | None = None
    changes: list[str] = field(default_factory=list)
    # The row's unit is missing from the structure. Kept apart from `remark`, which a later
    # notice on the same row may extend, so the count of unit warnings stays right.
    unit_warning: bool = False

    def note(self, text: str) -> None:
        """Set the remark to `text`, after the unit warning when the row has one."""
        self.remark = f"{NOT_IN_STRUCTURE}; {text}" if self.unit_warning else text


def _key(header) -> str:
    return re.sub(r"\s+", " ", str(header or "").strip().lower())


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def read_table(filename: str, data: bytes) -> list[list]:
    """The rows of an .xlsx (first sheet) or .csv file, as cell values."""
    if filename.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t") if text.strip() else "excel"
        return [list(row) for row in csv.reader(io.StringIO(text), dialect)]
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:  # noqa: BLE001 (any unreadable workbook)
        raise ValidationFailed({"file": "Use the HR export as .xlsx or .csv."}) from error
    sheet = book.worksheets[0]
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def _records(table: list[list]) -> list[tuple[int, dict]]:
    """[(line, {users column: value})], from a header row or a header column."""
    table = [row for row in table if any(_text(cell) for cell in row)]
    if not table:
        raise ValidationFailed({"file": "The file is empty."})
    header_row = [_key(cell) for cell in table[0]]
    header_col = [_key(row[0]) if row else "" for row in table]
    if sum(name in COLUMNS for name in header_col) > sum(name in COLUMNS for name in header_row):
        # One employee per column: turn it around.
        width = max(len(row) for row in table)
        table = [[row[i] if i < len(row) else None for row in table] for i in range(width)]
        header_row = [_key(cell) for cell in table[0]]
    if "email address" not in header_row or "nip" not in header_row:
        raise ValidationFailed(
            {"file": "The file needs the HR columns, at least NIP and Email Address."}
        )
    records = []
    for line, row in enumerate(table[1:], start=2):
        values: dict[str, str | None] = {}
        for index, name in enumerate(header_row):
            column = COLUMNS.get(name)
            if column and index < len(row):
                # Of two headers for one column (District, Kecamatan), the filled cell counts.
                values[column] = _text(row[index]) or values.get(column)
        if any(values.values()):
            records.append((line, values))
    if len(records) > MAX_ROWS:
        raise ValidationFailed({"file": f"Import at most {MAX_ROWS:,} employees at a time."})
    return records


def _remark(values: dict) -> str:
    if values.get("supervisor_email"):
        return "DS email found"
    if values.get("supervisor_nip"):
        return "DS email missing"
    return "No DS"


def run(filename: str, data: bytes, actor: User | None, dry_run: bool) -> dict:
    records = _records(read_table(filename, data))
    structure = organization.available_keys()
    rows: list[Row] = []
    seen_nips: set[str] = set()
    seen_emails: set[str] = set()
    touched: list[User] = []
    for line, values in records:
        nip = values.get("employee_id")
        email = (values.get("email") or "").lower() or None
        row = Row(line, nip, values.get("display_name"), email, "unchanged", _remark(values))
        rows.append(row)
        if not email:
            row.action, row.remark = "skip", "No email"
            continue
        if not EMAIL.match(email):
            row.action, row.remark = "error", "Email address is not valid"
            continue
        if (nip and nip in seen_nips) or email in seen_emails:
            row.action, row.remark = "error", "Repeated NIP or email in the file"
            continue
        seen_emails.add(email)
        if nip:
            seen_nips.add(nip)
        place = tuple(values.get(field) or "" for field in organization.FIELDS)
        if place[0] and organization.key(place) not in structure:
            row.unit_warning, row.remark = True, NOT_IN_STRUCTURE
        user = (
            db.session.scalars(db.select(User).filter_by(employee_id=nip)).first() if nip else None
        ) or users.get_by_username(email)
        if user is None:
            row.action = "create"
            if not dry_run:
                user = User(
                    username=email,
                    email=email,
                    auth_provider="local",
                    is_active=True,
                    must_change_password=True,
                )
                db.session.add(user)
        if user is not None:
            row.user_id = user.id
            owner = (
                db.session.scalars(db.select(User).filter_by(employee_id=nip)).first()
                if nip
                else None
            )
            if owner is not None and owner is not user:
                row.action = "error"
                row.note(f"NIP {nip} belongs to {owner.name}")
                continue
            for column in ("display_name", *HR_FIELDS):
                value = values.get(column)
                if value is not None and getattr(user, column) != value:
                    row.changes.append(column)
                    if not dry_run:
                        setattr(user, column, value)
            if user.email != email and users.get_by_username(email) in (None, user):
                if user.id is not None and not users.can_manage(actor, user):
                    # The ID is how a password reset reaches the user: changing a more
                    # privileged user's ID would let the importer take over their account.
                    row.note(f"Email not changed: {users.NOT_YOURS}")
                else:
                    row.changes.append("email")
                    if not dry_run:
                        user.username = user.email = email
            if row.action != "create":
                row.action = "update" if row.changes else "unchanged"
            touched.append(user)
    if not dry_run:
        db.session.flush()
        for user in touched:
            users.link_supervisor(user)
        kept = [row for row in rows if row.action in {"create", "update", "unchanged"}]
        for row, user in zip(kept, touched, strict=True):
            row.user_id = user.id
    counts = {
        action: sum(1 for row in rows if row.action == action)
        for action in ("create", "update", "unchanged", "skip", "error")
    }
    unit_warnings = sum(1 for row in rows if row.unit_warning)
    if not dry_run:
        audit.record(
            "admin.users_imported",
            actor,
            detail={"file": filename, **counts, "unit_warnings": unit_warnings},
        )
        db.session.commit()
    return {
        "dry_run": dry_run,
        "counts": counts,
        # Older frontends read it; the Users import no longer proposes structure changes.
        "detected": 0,
        "unit_warnings": unit_warnings,
        "rows": [asdict(row) for row in rows],
    }
