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
- what is left is `closed` (never a unit a person named or the BIA's own:
  `organization.KEPT_FROM_IMPORTS`) or `new`. A closed unit closes the units
  under it, so they are not listed. When one closed and one new unit share a parent, the closed
  one suggests the new one as its rename (`suggested_pair`); a person decides.
"""

from __future__ import annotations

import io
from collections import defaultdict
from datetime import UTC, date, datetime

from openpyxl import Workbook
from openpyxl.styles import Font
from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationChange, OrganizationImport, OrganizationImportUnit, User
from ..admin import audit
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


def compare(
    imp: OrganizationImport, pairs: dict[str, str] | None = None, used: set[str] | None = None
) -> tuple[list[dict], dict]:
    """(rows, counts) of the file against the structure. Each row also carries `_apply`: the
    path to change once the units above it have changed (confirm applies level by level).

    `pairs` ({closed row key: new row key}) joins the two into one rename or move, so the units
    under it are compared under the new name; the closed keys it joined are added to `used`."""
    used = used if used is not None else set()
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

    # system key -> (the key its units are compared under, the path they are changed under)
    renamed: dict[tuple, tuple[tuple, tuple]] = {}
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
                "pair": None,
                "bia_impact": len(org_impact.affected(previous)) if ending_kind else None,
                "_apply": apply_to,
                **extra,
            }
        )
        return rows[-1]

    for size, level in enumerate(organization.FIELDS, start=1):
        theirs = {key: entry for key, entry in file.items() if len(key) == size}
        ours: dict[tuple, tuple] = {}  # translated key -> (system key, path, translated, row)
        # Under a closed unit: closed with it, unless the file has its code somewhere else.
        orphans: dict[tuple, tuple] = {}
        for key, (path, row) in system.items():
            if len(key) != size:
                continue
            to_key, to_path = translate(key, path)
            under_closed = any(to_key[:n] in closed for n in range(1, size))
            (orphans if under_closed else ours)[to_key] = (key, path, to_path, row)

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
        for key in [*only_ours, *orphans]:
            system_key, path, to_path, row = ours[key] if key in ours else orphans[key]
            target = by_code.get((row.code or "").casefold()) if row.code else None
            if target is None or target not in only_theirs:
                continue
            kind = "rename" if key[:-1] == target[:-1] else "move"
            add(kind, level, path, theirs[target]["path"], to_path, code=theirs[target]["code"])
            renamed[system_key] = (target, theirs[target]["path"])
            if key in ours:
                only_ours.remove(key)
            only_theirs.remove(target)

        # A closed and a new unit a person joined at confirm: one unit renamed or moved.
        for key in list(only_ours):
            system_key, path, to_path, row = ours[key]
            wanted = (pairs or {}).get(_row_key("closed", path, EMPTY))
            target = next(
                (k for k in only_theirs if _row_key("new", EMPTY, theirs[k]["path"]) == wanted),
                None,
            )
            if target is None:
                continue
            used.add(_row_key("closed", path, EMPTY))
            kind = "rename" if key[:-1] == target[:-1] else "move"
            add(
                kind,
                level,
                path,
                theirs[target]["path"],
                to_path,
                code=theirs[target]["code"],
                pair={"closed": _row_key("closed", path, EMPTY), "new": wanted},
            )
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
                # The units under it are compared under the file's (old) name and changed under
                # the structure's: the file's rows below it take the structure's name.
                real = ours[match][2]
                renamed[ours[match][0]] = (key, real)
                for below, entry in file.items():
                    if len(below) > size and below[:size] == key:
                        entry["path"] = _pad((*real[:size], *entry["path"][size:]))
                only_ours.remove(match)
            elif target is None:
                stale_closed.add(key)

        added_closed: dict[tuple, dict] = {}
        for key in only_ours:
            _system_key, path, to_path, row = ours[key]
            if row.origin in organization.KEPT_FROM_IMPORTS:
                continue  # named by a person or the BIA's own: an import never closes it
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


def _paired(imp: OrganizationImport, pairs: list[tuple[str, str]]) -> tuple[list[dict], dict]:
    """compare() with the pairs a person joined; 422 when one does not join a closed and a new
    row on the same level."""
    joined = dict(pairs)
    used: set[str] = set()
    rows, counts = compare(imp, joined, used)
    if len(joined) != len(pairs) or used != set(joined):
        raise ValidationFailed({"pairs": "Join a closed unit with a new one on the same level."})
    return rows, counts


def preview(imp: OrganizationImport, pairs: list[tuple[str, str]] | None = None) -> list[dict]:
    """The changes the file brings, as the page shows them; with `pairs`, as confirming them
    would apply them (the units under a joined unit are compared under its new name)."""
    rows, _ = _paired(imp, pairs or [])
    return [{key: value for key, value in row.items() if not key.startswith("_")} for row in rows]


# --- Confirming -------------------------------------------------------------------------------


def _handled(imp: OrganizationImport) -> None:
    if imp.status != "preview":
        raise Conflict("This import was already handled.")


def _under_any(key: tuple, roots: set[tuple]) -> bool:
    return any(key[: len(root)] == root for root in roots)


def confirm(
    imp: OrganizationImport,
    *,
    skip: list[str],
    pairs: list[tuple[str, str]],
    actor: User | None,
) -> OrganizationImport:
    """Apply the checked rows of the preview, level by level. Does not commit.

    A row a person unchecked is not applied, nor the rows from or into the unit it would have
    made or renamed (they would bring it back). Unchecking the closed row of a pair unchecks the
    pair. A stale row is never applied: the structure is newer. Closings come last, so a unit
    that moves out of a closed one by its code moves first."""
    _handled(imp)
    if _latest_change() != imp.base_change_id:
        raise Conflict("The structure changed after this preview. Upload the file again.")
    rows, counts = _paired(imp, pairs)
    skipped_roots: set[tuple] = set()
    skipped_keys = set(skip)
    applied = 0
    for row in sorted(rows, key=lambda row: row["kind"] == "closed"):
        if row["kind"] == "stale":
            continue
        current = tuple(row["current"].values())
        target = row["_apply"]
        unchecked = row["key"] in skipped_keys or (
            row["pair"] is not None and row["pair"]["closed"] in skipped_keys
        )
        into_skipped = row["kind"] != "closed" and _under_any(_k(current), skipped_roots)
        if unchecked or into_skipped or _under_any(_k(target), skipped_roots):
            if row["kind"] in ("rename", "move", "new"):
                skipped_roots.add(_k(current))
            continue
        if row["kind"] == "code":
            _set_code(imp, organization.unit_at(target), row["code"], actor)
        else:
            org_changes.record(
                None if row["kind"] == "new" else target,
                None if row["kind"] == "closed" else current,
                effective_date=imp.effective_date,
                reference=imp.reference,
                source=f"{imp.source}_import",
                actor=actor,
                origin=imp.source,
                import_id=imp.id,
            )
            if row["kind"] != "closed" and row["code"]:
                unit = organization.unit_at(current)
                if unit is not None:
                    unit.code = row["code"]
        applied += 1
    imp.status = "confirmed"
    imp.confirmed_by_id = actor.id if actor else None
    imp.confirmed_at = datetime.now(UTC).replace(tzinfo=None)
    imp.counts = {**counts, "applied": applied, "skipped": len(rows) - counts["stale"] - applied}
    db.session.flush()
    audit.record(
        "admin.organization.import_confirmed",
        actor,
        target=imp,
        detail={"source": imp.source, "file": imp.file_name, "counts": imp.counts},
    )
    return imp


def _set_code(imp: OrganizationImport, unit, code: str, actor: User | None) -> None:
    if unit is None:
        return
    audit.record(
        "admin.organization.code_changed",
        actor,
        target=unit,
        detail={"previous": unit.code, "current": code, "import": imp.id},
    )
    unit.code, unit.origin, unit.updated_by_import_id = code, imp.source, imp.id


def discard(imp: OrganizationImport, actor: User | None) -> OrganizationImport:
    """Close the preview without changing the structure. Does not commit."""
    _handled(imp)
    imp.status = "discarded"
    imp.confirmed_by_id = actor.id if actor else None
    imp.confirmed_at = datetime.now(UTC).replace(tzinfo=None)
    audit.record(
        "admin.organization.import_discarded",
        actor,
        target=imp,
        detail={"source": imp.source, "file": imp.file_name},
    )
    return imp


def _iso(value) -> str | None:
    return value.isoformat() + "Z" if value else None


def _person(user: User | None) -> dict | None:
    return {"id": user.id, "name": user.display_name or user.username} if user else None


def serialize(imp: OrganizationImport) -> dict:
    """The import as lists and the preview page show it (never the file itself)."""
    return {
        "id": imp.id,
        "source": imp.source,
        "file_name": imp.file_name,
        "effective_date": imp.effective_date.isoformat(),
        "reference": imp.reference,
        "status": imp.status,
        "counts": imp.counts or {},
        "uploaded_by": _person(imp.uploaded_by),
        "uploaded_at": _iso(imp.uploaded_at),
        "confirmed_by": _person(imp.confirmed_by),
        "confirmed_at": _iso(imp.confirmed_at),
    }
