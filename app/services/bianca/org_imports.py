"""Administration > Organization structure > Import from HR (and, until the LDAP connection
exists, an LDAP export): a unit list that corrects the structure once someone confirms it.

The file is the whole structure (one row per unit; a Group's row brings its Directorate and Sub
Directorate), so a unit the structure has and the file leaves out is proposed `closed`. Names are
compared trimmed and without case. Each upload is kept with its file (`OrganizationImport`) and
stays a preview until it is confirmed or discarded; only one preview per source is open at a time.

The preview compares the file with the units available in the structure, level by level:

- a unit in both is unchanged (its code may change: `code`);
- a unit only in the structure and one only in the file with the same code are one unit renamed
  (same parent) or moved; the units under it are then compared under its new name;
- a name the history says was renamed, moved or closed, and that the structure no longer has,
  is `stale`: the file is older than the structure, and nothing is proposed for it;
- what is left is `closed` (never the BIA's own units) or `new`. A closed unit closes the units
  under it, so they are not listed. When one closed and one new unit share a parent, the closed
  one suggests the new one as its rename (`suggested_pair`); a person decides.
"""

from __future__ import annotations

import io
from collections import defaultdict
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font
from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationChange, OrganizationImport, OrganizationImportUnit, User
from ..auth.hr_import import read_table
from ..sanitize import clean_filename, clean_text
from . import org_changes, org_events, org_impact, organization

COLUMNS = ("Directorate", "Sub Directorate", "Group", "Code")
SOURCES = ("hr", "ldap")
MAX_UNITS = 20_000
TEMPLATE_MESSAGE = "Use the template: Directorate, Sub Directorate, Group, Code."
KINDS = ("rename", "move", "code", "stale", "closed", "new")
EMPTY = ("", "", "")


def template() -> bytes:
    """The unit list to fill in: the columns and one example row."""
    book = Workbook()
    sheet = book.active
    assert sheet is not None  # a new workbook has a sheet
    sheet.title = "Units"
    sheet.append(list(COLUMNS))
    sheet.append(["Directorate A", "Sub Directorate A", "Group A", "GRP-A"])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = 32
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(clean_text(str(value)).split())


def _refuse(message: str):
    raise ValidationFailed({"file": message})


def _parse(file_name: str, data: bytes) -> list[tuple[int, tuple[str, str, str], str | None]]:
    """[(line, path, code)] of the file, checked: each unit once, a parent for every child."""
    rows = [
        (line, row)
        for line, row in enumerate(read_table(file_name, data), start=1)
        if any(_cell(cell) for cell in row)
    ]
    if not rows:
        _refuse("The file has no units.")
    names = [_cell(cell).casefold() for cell in rows[0][1]]
    wanted = [column.casefold() for column in COLUMNS]
    if not all(name in names for name in wanted[:3]):
        _refuse(TEMPLATE_MESSAGE)
    index = {name: names.index(name) for name in wanted if name in names}

    def value(row, name):
        at = index.get(name)
        return _cell(row[at]) if at is not None and at < len(row) else ""

    units: list[tuple[int, tuple[str, str, str], str | None]] = []
    seen: dict[tuple, int] = {}
    codes: dict[str, int] = {}
    for line, row in rows[1:]:
        path = (value(row, wanted[0]), value(row, wanted[1]), value(row, wanted[2]))
        code = value(row, wanted[3]) or None
        if path[2] and not path[1]:
            _refuse(f"Line {line}: Group needs a Sub Directorate.")
        if path[1] and not path[0]:
            _refuse(f"Line {line}: Sub Directorate needs a Directorate.")
        key = organization.key(path)
        if key in seen:
            _refuse(f"Line {line}: repeats line {seen[key]}.")
        seen[key] = line
        if code:
            if code.casefold() in codes:
                _refuse(f"Line {line}: code {code} is also on line {codes[code.casefold()]}.")
            codes[code.casefold()] = line
        units.append((line, path, code))
    if not units:
        _refuse("The file has no units.")
    if len(units) > MAX_UNITS:
        _refuse(f"Import at most {MAX_UNITS:,} units at a time.")
    return units


def _latest_change() -> int:
    return db.session.scalar(db.select(db.func.max(OrganizationChange.id))) or 0


def upload(
    source: str,
    file_name: str,
    data: bytes,
    effective_date: date,
    reference: str | None,
    actor: User | None,
) -> OrganizationImport:
    """Keep the file as a preview of the changes it brings. Does not commit."""
    if source not in SOURCES:
        raise ValidationFailed({"source": "Choose HR or LDAP."})
    name = clean_filename(file_name) or "units.xlsx"
    open_preview = db.select(OrganizationImport.id).where(
        OrganizationImport.source == source, OrganizationImport.status == "preview"
    )
    if db.session.scalar(open_preview) is not None:
        raise Conflict("Discard the open import first.")
    units = _parse(name, data)
    imp = OrganizationImport(
        source=source,
        file_name=name,
        file=data,
        effective_date=effective_date,
        reference=" ".join(clean_text(reference or "").split()) or None,
        status="preview",
        base_change_id=_latest_change(),
        uploaded_by_id=actor.id if actor else None,
        units=[
            OrganizationImportUnit(
                line=line,
                directorate=path[0],
                sub_directorate=path[1],
                org_group=path[2],
                code=code,
            )
            for line, path, code in units
        ],
    )
    db.session.add(imp)
    db.session.flush()
    imp.counts = compare(imp)[1]
    org_events.import_pending(imp, actor)
    return imp


# --- Comparing -------------------------------------------------------------------------------


def _k(path) -> tuple:
    """A path's key without its empty levels: ("bank", "ops") for Bank › Ops."""
    return tuple(part for part in organization.key(path) if part)


def _pad(parts) -> tuple:
    return (*parts, *("",) * (3 - len(parts)))


def _row_key(kind: str, previous: tuple, current: tuple) -> str:
    return f"{kind}|{'/'.join(_k(previous))}|{'/'.join(_k(current))}"


def _paths(path: tuple) -> dict:
    return dict(zip(organization.FIELDS, path, strict=True))


def compare(imp: OrganizationImport) -> tuple[list[dict], dict]:
    """(rows, counts) of the file against the structure. Each row also carries `_apply`: the
    path to change once the units above it have changed (confirm applies level by level)."""
    file: dict[tuple, dict] = {}
    for unit in imp.units:
        path = (unit.directorate, unit.sub_directorate, unit.org_group)
        for prefix in organization.prefixes(path):
            file.setdefault(_k(prefix), {"path": prefix, "code": None})
        file[_k(path)]["code"] = unit.code
    system = {_k(path): (path, row) for path, row in organization.available_units().items()}
    # Names that a rename, move or closing ended: only these can be stale.
    ending = {
        _k(org_changes.prev_of(change))
        for change in db.session.scalars(
            db.select(OrganizationChange).where(OrganizationChange.kind.in_(org_changes.ENDING))
        )
    }

    renamed: dict[tuple, tuple[tuple, tuple]] = {}  # system key -> (file key, file path)
    closed: set[tuple] = set()  # translated keys of the units proposed closed
    stale_closed: set[tuple] = set()  # file keys naming a unit that was closed
    rows: list[dict] = []
    counts = dict.fromkeys(KINDS, 0) | {"unchanged": 0}

    def translate(key: tuple, path: tuple) -> tuple[tuple, tuple]:
        for size in range(len(key) - 1, 0, -1):
            if key[:size] in renamed:
                to_key, to_path = renamed[key[:size]]
                return to_key + key[size:], _pad((*to_path[:size], *path[size : len(key)]))
        return key, path

    def add(kind, level, previous, current, apply_to, **extra):
        counts[kind] += 1
        ending_kind = kind in ("rename", "move", "closed")
        rows.append(
            {
                "key": _row_key(kind, previous, current),
                "kind": kind,
                "level": level,
                "previous": _paths(previous),
                "current": _paths(current),
                "code": None,
                "previous_code": None,
                "stale": None,
                "suggested_pair": None,
                "bia_impact": len(org_impact.affected(previous)) if ending_kind else None,
                "_apply": apply_to,
                **extra,
            }
        )
        return rows[-1]

    for size, level in enumerate(organization.FIELDS, start=1):
        theirs = {key: entry for key, entry in file.items() if len(key) == size}
        ours: dict[tuple, tuple] = {}  # translated key -> (system key, path, translated, row)
        for key, (path, row) in system.items():
            if len(key) != size:
                continue
            to_key, to_path = translate(key, path)
            if any(to_key[:n] in closed for n in range(1, size)):
                continue  # closed with the unit above it
            ours[to_key] = (key, path, to_path, row)

        for key in ours.keys() & theirs.keys():
            counts["unchanged"] += 1
            _key, path, to_path, row = ours[key]
            code = theirs[key]["code"]
            if code and code.casefold() != (row.code or "").casefold():
                current = theirs[key]["path"]
                add("code", level, path, current, to_path, code=code, previous_code=row.code)
        only_ours = [key for key in ours if key not in theirs]
        only_theirs = [
            key
            for key in theirs
            if key not in ours and not any(key[:n] in stale_closed for n in range(1, size))
        ]

        # The same code: one unit renamed or moved.
        by_code = {
            theirs[key]["code"].casefold(): key for key in only_theirs if theirs[key]["code"]
        }
        for key in list(only_ours):
            system_key, path, to_path, row = ours[key]
            target = by_code.get((row.code or "").casefold()) if row.code else None
            if target is None or target not in only_theirs:
                continue
            kind = "rename" if key[:-1] == target[:-1] else "move"
            add(kind, level, path, theirs[target]["path"], to_path)
            renamed[system_key] = (target, theirs[target]["path"])
            only_ours.remove(key)
            only_theirs.remove(target)

        # A name the structure left behind: the file is older than the structure.
        for key in list(only_theirs):
            if key not in ending:
                continue
            path = theirs[key]["path"]
            change = org_changes.stale(path)
            if change is None:
                continue
            target = org_changes.stale_target(change)
            add(
                "stale",
                level,
                EMPTY,
                path,
                None,
                stale={
                    "kind": change.kind,
                    "effective_date": change.effective_date.isoformat(),
                    "reference": change.reference,
                    "system": _paths(target) if target else None,
                },
            )
            only_theirs.remove(key)
            match = next(
                (k for k in only_ours if target is not None and ours[k][0] == _k(target)), None
            )
            if match is not None:
                # Compare the units under it as if the structure still used the file's name.
                renamed[ours[match][0]] = (key, path)
                only_ours.remove(match)
            elif target is None:
                stale_closed.add(key)

        added_closed: dict[tuple, dict] = {}
        for key in only_ours:
            _system_key, path, to_path, row = ours[key]
            if row.origin == "bia":
                continue  # the BIA's own unit: an import never closes it
            closed.add(key)
            added_closed[key] = add("closed", level, path, EMPTY, to_path)
        added_new: dict[tuple, dict] = {}
        for key in only_theirs:
            path = theirs[key]["path"]
            added_new[key] = add("new", level, EMPTY, path, path, code=theirs[key]["code"])

        parents: defaultdict[tuple, list[list]] = defaultdict(lambda: [[], []])
        for key in added_closed:
            parents[key[:-1]][0].append(key)
        for key in added_new:
            parents[key[:-1]][1].append(key)
        for gone, came in parents.values():
            if len(gone) == 1 and len(came) == 1:
                added_closed[gone[0]]["suggested_pair"] = added_new[came[0]]["key"]

    order = {kind: index for index, kind in enumerate(KINDS)}
    rows.sort(
        key=lambda row: (
            organization.FIELDS.index(row["level"]),
            order[row["kind"]],
            _k(tuple(row["current"].values())) or _k(tuple(row["previous"].values())),
        )
    )
    return rows, counts


def preview(imp: OrganizationImport) -> list[dict]:
    """The changes the file brings, as the page shows them."""
    rows, _ = compare(imp)
    return [{key: value for key, value in row.items() if not key.startswith("_")} for row in rows]
