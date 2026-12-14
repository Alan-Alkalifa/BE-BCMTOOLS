"""Organization structure history: record a change and list it.

Every change of the structure goes through `record()`: the manual form, the Edit form's rename
or closing of a unit, a confirmed HR or LDAP import (org_imports.py) and an old detected change.
It changes the structure (`OrganizationUnit`): a new unit gets its row, a closed unit and every
unit under it become inactive, a renamed or moved unit takes its details and the units under it
to the new path. Then it writes the history and sends one signal (org_signals.py) that the
BIA and BCP modules act on.
A BIA keeps the path it was made with (it is never rewritten here).

Until 2026-12-02 the Users import also proposed changes (`detect()`, Detected changes); the
structure is now its own data, so only the proposals made before then are left to handle.
"""

from datetime import date

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationChange, OrganizationDetected, OrganizationUnit, User
from ..admin import audit
from ..scca.workdays import local_today, now_utc
from . import org_impact, org_signals, organization
from .organization import FIELDS, ensure_units

LEVELS = FIELDS
KINDS = ("rename", "move", "new", "closed")
SOURCES = ("manual", "hr_import", "ldap_import")
# The kinds that end a unit's current path: they reach the BIA module (org_impact).
ENDING = ("rename", "move", "closed")
EMPTY = ("", "", "")


def clean(path) -> tuple:
    """(directorate, sub_directorate, org_group) with spaces trimmed; EMPTY for none."""
    if not path:
        return EMPTY
    values = tuple((value or "").strip() for value in path)
    return values + ("",) * (3 - len(values))


def depth(path) -> int:
    """0 for no path, else the number of levels the path names."""
    path = clean(path)
    return 0 if not path[0] else 3 if path[1] and path[2] else 2 if path[1] else 1


def same(a, b) -> bool:
    return tuple(x.casefold() for x in a) == tuple(x.casefold() for x in b)


def _valid(path, name):
    if path[0] and (path[2] and not path[1]) or (not path[0] and any(path)):
        raise ValidationFailed({name: "Choose the unit's parent as well as its name."})


def kind_of(prev, cur) -> str:
    prev, cur = clean(prev), clean(cur)
    _valid(prev, "previous")
    _valid(cur, "current")
    size, other = depth(prev), depth(cur)
    if not size and not other:
        raise ValidationFailed({"organization": "Choose the previous unit, the new one, or both."})
    if not size:
        return "new"
    if not other:
        return "closed"
    if size != other:
        raise ValidationFailed(
            {"current": "The new unit must be at the same level as the previous one."}
        )
    if same(prev, cur):
        raise ValidationFailed({"current": "The new unit is the same as the previous one."})
    return "rename" if same(prev[: size - 1], cur[: size - 1]) else "move"


def _under(path, size):
    return [
        getattr(OrganizationUnit, field) == value
        for field, value in zip(FIELDS[:size], path, strict=False)
    ]


def _has_details(row) -> bool:
    return bool(row.code or row.description or row.owner_id)


def _move_details(prev, cur, size):
    """Move the rows at and under `prev` to `cur`; 409 when a target has its own details."""
    with db.session.no_autoflush:
        moving = db.session.scalars(db.select(OrganizationUnit).where(*_under(prev, size))).all()
        ids = {row.id for row in moving}
        targets, moved_to, replaced_by = [], {}, {}
        for row in moving:
            target = (*cur[:size], *(getattr(row, f) for f in FIELDS[size:]))
            existing = db.session.scalar(
                db.select(OrganizationUnit).where(
                    *[
                        getattr(OrganizationUnit, f) == v
                        for f, v in zip(FIELDS, target, strict=False)
                    ]
                )
            )
            if existing is not None and existing.id not in ids:
                if _has_details(existing):
                    raise Conflict(
                        f"{' › '.join(p for p in target if p)} already has its own details;"
                        " edit that unit instead."
                    )
                targets.append(existing)
                replaced_by[existing.id] = row
            moved_to[row.id] = target
    # Units left under an empty row the move replaces now sit under the unit that moved in.
    for old_id, row in replaced_by.items():
        db.session.execute(
            db.update(OrganizationUnit)
            .where(OrganizationUnit.parent_id == old_id)
            .values(parent_id=row.id)
        )
    for row in targets:
        db.session.delete(row)
    db.session.flush()
    for row in moving:
        for field, value in zip(FIELDS, moved_to[row.id], strict=True):
            setattr(row, field, value)
    db.session.flush()
    for row in moving:
        organization.link_parent(row)
    db.session.flush()
    return moving


def _open(path, origin: str, import_id: int | None) -> None:
    """The unit (and any missing parent) in the structure, active again if it was closed."""
    rows = ensure_units(path, origin)
    unit = rows[-1]
    if not unit.is_active or unit.origin != origin:
        unit.is_active, unit.origin = True, origin
    unit.updated_by_import_id = import_id


def _close(path, size, import_id: int | None) -> None:
    """The unit and every unit under it, inactive."""
    for row in db.session.scalars(db.select(OrganizationUnit).where(*_under(path, size))):
        row.is_active = False
        row.updated_by_import_id = import_id
    db.session.flush()


def record(
    prev,
    cur,
    *,
    effective_date: date | None = None,
    reference: str | None = None,
    note: str | None = None,
    source: str = "manual",
    actor: User | None = None,
    move: bool = True,
    origin: str = "manual",
    import_id: int | None = None,
    require_bia_update: bool = True,
) -> OrganizationChange:
    """Write one change and apply it to the structure. Does not commit.

    `origin` and `import_id` mark the units the change makes or moves (who last set them);
    `move=False` records a rename or move without moving the rows (the Edit form saves them)."""
    prev, cur = clean(prev), clean(cur)
    kind = kind_of(prev, cur)
    size = max(depth(prev), depth(cur))
    if move and kind in ("rename", "move"):
        if size > 1:  # A move to a parent the structure does not have yet makes it.
            ensure_units(cur[: size - 1], origin)
        for row in _move_details(prev, cur, size):
            if (
                depth(tuple(getattr(row, f) for f in FIELDS)) == size
            ):  # the unit, not those under it
                row.origin, row.updated_by_import_id = origin, import_id
    elif kind == "new":
        _open(cur, origin, import_id)
    elif kind == "closed":
        _close(prev, size, import_id)
    change = OrganizationChange(
        kind=kind,
        level=LEVELS[size - 1],
        **{f"prev_{field}": value for field, value in zip(FIELDS, prev, strict=False)},
        **dict(zip(FIELDS, cur, strict=False)),
        effective_date=effective_date or local_today(),
        reference=(reference or "").strip() or None,
        note=(note or "").strip() or None,
        source=source,
        recorded_by_id=actor.id if actor else None,
    )
    db.session.add(change)
    db.session.flush()
    affected = (
        org_impact.affected(prev, lock=True, exclude_change_id=change.id) if kind in ENDING else []
    )
    # One signal to the modules that use the units (org_signals.py, D98 Q10): running BIAs are
    # marked Need Update (rename/move) or Cancelled (closed); running BCPs follow BCP's D50 rule.
    signal = org_signals.build(change)
    audit.record(
        "admin.organization.change_recorded",
        actor,
        target=change,
        detail={
            **serialize(change),
            "affected_bias": [bia.id for bia in affected],
            "signal": signal.as_detail(),
        },
    )
    org_signals.send(signal, change)
    if require_bia_update and kind in ("rename", "move"):
        org_impact.flag_final_for_change(change)
    return change


def stale(path) -> OrganizationChange | None:
    """The latest rename, move or closing that ended `path`, when the structure does not have
    `path` again: a file still naming it is older than the structure (spec 2025-11-25). The
    current side is where the unit went (`stale_target`)."""
    path = clean(path)
    size = depth(path)
    if not size or organization.key(path) in organization.available_keys():
        return None
    rows = db.session.scalars(
        db.select(OrganizationChange)
        .where(OrganizationChange.kind.in_(ENDING), OrganizationChange.level == LEVELS[size - 1])
        .order_by(OrganizationChange.effective_date.desc(), OrganizationChange.id.desc())
    )
    return next((row for row in rows if same(prev_of(row), path)), None)


def stale_target(change: OrganizationChange) -> tuple | None:
    """Where a stale name's unit is now, following later renames and moves; None if closed."""
    cur = cur_of(change)
    available = organization.available_keys()
    for _ in range(20):
        if not depth(cur) or organization.key(cur) in available:
            break
        later = stale(cur)
        if later is None:
            break
        cur = cur_of(later)
    return cur if depth(cur) else None


def prev_of(row) -> tuple:
    return tuple(getattr(row, f"prev_{field}") for field in FIELDS)


def cur_of(row) -> tuple:
    return tuple(getattr(row, field) for field in FIELDS)


def _paths_json(row):
    return {
        "previous": dict(zip(FIELDS, prev_of(row), strict=False)),
        "current": dict(zip(FIELDS, cur_of(row), strict=False)),
    }


def _person(user):
    return {"id": user.id, "name": user.display_name or user.username} if user else None


def serialize(change: OrganizationChange) -> dict:
    return {
        "id": change.id,
        "kind": change.kind,
        "level": change.level,
        **_paths_json(change),
        "effective_date": change.effective_date.isoformat() if change.effective_date else None,
        "reference": change.reference,
        "note": change.note,
        "source": change.source,
        "recorded_by": _person(db.session.get(User, change.recorded_by_id))
        if change.recorded_by_id
        else None,
        # Stored as UTC (B5, 10 Dec 2026), sent with Z as the imports are.
        "recorded_at": change.recorded_at.isoformat() + "Z" if change.recorded_at else None,
    }


# --- History --------------------------------------------------------------------------------


def _names_of(path) -> set:
    """The unit's path and every earlier path it had, following recorded renames and moves."""
    names = {tuple(p.casefold() for p in clean(path))}
    rows = db.session.scalars(
        db.select(OrganizationChange).where(OrganizationChange.kind.in_(("rename", "move")))
    ).all()
    for _ in range(20):
        found = set()
        for row in rows:
            cur = tuple(p.casefold() for p in cur_of(row))
            prev = tuple(p.casefold() for p in prev_of(row))
            size = depth(cur)
            for name in names:
                if name[:size] == cur[:size] and depth(name) >= size:
                    found.add(prev[:size] + name[size:])
        if found <= names:
            break
        names |= found
    return names


def _touches(row, names) -> bool:
    """The row changed the unit or a unit above it."""
    for path in (prev_of(row), cur_of(row)):
        size = depth(path)
        if size and any(
            tuple(p.casefold() for p in path[:size]) == name[:size] and depth(name) >= size
            for name in names
        ):
            return True
    return False


def previous_paths(path) -> list[tuple[str, str, str]]:
    """Earlier (directorate, sub_directorate, org_group) paths that renamed/moved into `path`."""
    current = clean(path)
    if depth(current) != 3:
        return []
    rows = db.session.scalars(
        db.select(OrganizationChange).where(OrganizationChange.kind.in_(("rename", "move")))
    ).all()
    if not rows:
        return []
    path_variants: dict[tuple[str, ...], tuple[str, str, str]] = {
        tuple(p.casefold() for p in current): current
    }
    changed = True
    while changed:
        changed = False
        for row in rows:
            prev = clean(prev_of(row))
            cur = clean(cur_of(row))
            size = depth(cur)
            if not size or size != depth(prev):
                continue
            for val in list(path_variants.values()):
                if same(val[:size], cur[:size]):
                    old = prev[:size] + val[size:]
                    key = tuple(p.casefold() for p in old)
                    if key not in path_variants:
                        path_variants[key] = (old[0], old[1], old[2])
                        changed = True
    cur_key = tuple(p.casefold() for p in current)
    return [val for key, val in path_variants.items() if key != cur_key]


def unit_timeline(path, limit: int = 50) -> dict:
    """Current live organization unit status and chronological change history for `path`.

    Includes parent (Directorate / Sub Directorate) and Group-level changes along the unit's
    rename/move lineage so BIA monitoring can display why a BIA changed or became invalid without
    requiring Master Data permissions."""
    recorded = clean(path)
    if not depth(recorded):
        return {"organization_unit": None, "changes": []}

    rows = db.session.scalars(
        db.select(OrganizationChange).order_by(
            OrganizationChange.effective_date.asc(),
            OrganizationChange.id.asc(),
        )
    ).all()

    # Connected rename/move lineage covering ancestors (directorate/sub_directorate) and this unit.
    path_variants: dict[tuple[str, ...], tuple[str, ...]] = {
        tuple(part.casefold() for part in recorded): recorded
    }
    changed = True
    while changed:
        changed = False
        for row in rows:
            if row.kind not in ("rename", "move"):
                continue
            prev = clean(prev_of(row))
            cur = clean(cur_of(row))
            size = depth(prev)
            if not size or size != depth(cur):
                continue
            for val in list(path_variants.values()):
                if same(val[:size], prev[:size]):
                    nxt = cur[:size] + val[size:]
                    key = tuple(part.casefold() for part in nxt)
                    if key not in path_variants:
                        path_variants[key] = nxt
                        changed = True
                if same(val[:size], cur[:size]):
                    old = prev[:size] + val[size:]
                    key = tuple(part.casefold() for part in old)
                    if key not in path_variants:
                        path_variants[key] = old
                        changed = True

    variants = list(path_variants.values())
    matched = []
    for row in rows:
        prev = clean(prev_of(row))
        cur = clean(cur_of(row))
        p_depth = depth(prev)
        c_depth = depth(cur)
        if any(
            (p_depth and same(val[:p_depth], prev[:p_depth]))
            or (c_depth and same(val[:c_depth], cur[:c_depth]))
            for val in variants
        ):
            matched.append(row)

    # Resolve where this unit lives right now in the live OrganizationUnit table.
    latest_path = recorded
    if organization.unit_at(recorded) is None:
        for row in rows:
            if row.kind not in ("rename", "move"):
                continue
            prev = clean(prev_of(row))
            cur = clean(cur_of(row))
            size = depth(prev)
            if size and size == depth(cur) and same(latest_path[:size], prev[:size]):
                latest_path = cur[:size] + latest_path[size:]

    unit = organization.unit_at(latest_path)
    prefix_rows = [organization.unit_at(p) for p in organization.prefixes(latest_path)]
    is_active = (
        all(row is not None and bool(row.is_active) for row in prefix_rows)
        if prefix_rows
        else False
    )

    return {
        "organization_unit": {
            "directorate": latest_path[0] or None,
            "sub_directorate": latest_path[1] or None,
            "org_group": latest_path[2] or None,
            "code": unit.code if unit else None,
            "origin": unit.origin if unit else None,
            "description": unit.description if unit else None,
            "is_active": is_active,
            "exists": unit is not None,
            "path_changed": not same(recorded, latest_path),
        },
        "org_changes": [serialize(row) for row in reversed(matched)][:limit],
    }


def history(filters: dict, page: int = 1, per_page: int = 20) -> tuple[list, int]:
    query = db.select(OrganizationChange)
    c = OrganizationChange
    if filters.get("kind") in KINDS:
        query = query.where(c.kind == filters["kind"])
    if filters.get("source") in SOURCES:
        query = query.where(c.source == filters["source"])
    # The level of the unit that changed (a directorate rename stays at directorate level).
    if filters.get("level") in LEVELS:
        query = query.where(c.level == filters["level"])
    if filters.get("directorate"):
        query = query.where(
            db.or_(
                c.directorate == filters["directorate"],
                c.prev_directorate == filters["directorate"],
            )
        )
    if filters.get("from"):
        query = query.where(c.effective_date >= filters["from"])
    if filters.get("to"):
        query = query.where(c.effective_date <= filters["to"])
    if filters.get("q"):
        term = f"%{filters['q'].strip()}%"
        query = query.where(
            db.or_(
                *[getattr(c, field).ilike(term) for field in FIELDS],
                *[getattr(c, f"prev_{field}").ilike(term) for field in FIELDS],
                c.reference.ilike(term),
            )
        )
    query = query.order_by(c.effective_date.desc(), c.id.desc())
    rows = list(db.session.scalars(query).all())
    if filters.get("path"):
        names = _names_of(filters["path"])
        rows = [row for row in rows if _touches(row, names)]
    start = (page - 1) * per_page
    return rows[start : start + per_page] if per_page else rows, len(rows)


# --- Detected changes (proposed by the Users import before 2026-12-02) ---------------


def serialize_detected(row: OrganizationDetected) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "level": row.level,
        **_paths_json(row),
        "people_moved": row.people_moved,
        "people_total": row.people_total,
        # Running BIAs a confirmation would reach; a new unit reaches none.
        "bia_impact": len(org_impact.affected(prev_of(row))) if row.kind in ENDING else None,
        "import_file": row.import_file,
        "detected_at": row.detected_at.isoformat() + "Z" if row.detected_at else None,
        "status": row.status,
        "change_id": row.change_id,
        # The directory upload that proposed it (10 Dec 2026); None for the Users import's.
        "upload_id": row.source_upload_id,
    }


def resolve(row: OrganizationDetected, status: str, actor: User | None, change=None):
    if row.status != "pending":
        raise Conflict("This change was already handled.")
    row.status = status
    row.resolved_by_id = actor.id if actor else None
    row.resolved_at = now_utc()
    row.change_id = change.id if change else None
    audit.record(
        f"admin.organization.detected_{status}", actor, target=row, detail=serialize_detected(row)
    )
