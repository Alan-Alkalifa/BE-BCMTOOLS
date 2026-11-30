"""Organization structure history: record a change, list it, and find changes in an HR import.

Every path change goes through `record()`: the manual form, a confirmed detected change and the
Edit form's rename of a BIA-only unit. It moves the unit's Master data details (code, assigned
user, description) and those of the units under it to the new path, and writes the history.
A BIA keeps the path it was made with (it is never rewritten here).

HR data is often late, so `detect()` (run by the HR import, not by its preview) only proposes:
an administrator confirms, corrects or dismisses each proposal on the Organization structure
page before it is history.
"""

from collections import Counter, defaultdict
from datetime import date, datetime

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationChange, OrganizationDetected, OrganizationUnit, User
from ..admin import audit
from . import org_impact
from .organization import FIELDS

LEVELS = FIELDS
KINDS = ("rename", "move", "new", "closed")
SOURCES = ("manual", "hr_import")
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
        targets, moved_to = [], {}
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
            moved_to[row.id] = target
    for row in targets:
        db.session.delete(row)
    db.session.flush()
    for row in moving:
        for field, value in zip(FIELDS, moved_to[row.id], strict=True):
            setattr(row, field, value)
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
) -> OrganizationChange:
    """Write one change (and move the details when the path changes). Does not commit."""
    prev, cur = clean(prev), clean(cur)
    kind = kind_of(prev, cur)
    size = max(depth(prev), depth(cur))
    if move and kind in ("rename", "move"):
        _move_details(prev, cur, size)
    change = OrganizationChange(
        kind=kind,
        level=LEVELS[size - 1],
        **{f"prev_{field}": value for field, value in zip(FIELDS, prev, strict=False)},
        **dict(zip(FIELDS, cur, strict=False)),
        effective_date=effective_date or date.today(),
        reference=(reference or "").strip() or None,
        note=(note or "").strip() or None,
        source=source,
        recorded_by_id=actor.id if actor else None,
    )
    db.session.add(change)
    db.session.flush()
    affected = org_impact.affected(prev) if kind in ENDING else []
    audit.record(
        "admin.organization.change_recorded",
        actor,
        target=change,
        detail={**serialize(change), "affected_bias": [bia.id for bia in affected]},
    )
    if kind in ENDING:
        org_impact.structure_changed(change, affected)
        # The BCP module's own hook (D50): its running BCPs below the unit become Invalid.
        from ..bcp import org_impact as bcp_org_impact

        bcp_org_impact.structure_changed(change)
    return change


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
        "recorded_at": change.recorded_at.isoformat() if change.recorded_at else None,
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


# --- Detection (HR import) ------------------------------------------------------------------


def hr_paths() -> dict[int, tuple]:
    """{user id: path} for the active users with a directorate."""
    query = db.select(User.id, User.directorate, User.sub_directorate, User.org_group).where(
        User.is_active.is_(True)
    )
    out: dict[int, tuple] = {}
    for user_id, *raw in db.session.execute(query):
        path = clean(raw)
        if path[0]:
            out[user_id] = path
    return out


def _prefixes(path):
    for size in range(1, depth(path) + 1):
        yield path[:size]


def _key(prefix):
    return tuple(p.casefold() for p in prefix)


def detect(before: dict[int, tuple], after: dict[int, tuple], import_file: str | None) -> int:
    """Store the changes the import seems to make; returns how many are waiting.

    The first import (no HR structure before it) loads the structure: nothing is proposed."""
    if not before:
        return 0
    before = _ahead_of_hr(before)
    count_before = Counter(_key(p) for path in before.values() for p in _prefixes(path))
    known_before = {_key(p): p for path in before.values() for p in _prefixes(path)}
    known_after = {_key(p): p for path in after.values() for p in _prefixes(path)}
    explained: dict[tuple, tuple] = {}  # old prefix -> new prefix
    found = []
    for size in (1, 2, 3):
        moves: defaultdict[tuple, Counter] = defaultdict(Counter)
        for user_id, old in before.items():
            new = after.get(user_id)
            if new is None or depth(old) < size or depth(new) < size:
                continue
            if _key(old[:size]) != _key(new[:size]):
                moves[_key(old[:size])][_key(new[:size])] += 1
        for old, destinations in moves.items():
            new, moved = destinations.most_common(1)[0]
            # A directorate or sub directorate is renamed or moved only when it is gone after the
            # import; a Group also when at least half of its people went to the same new Group.
            if new in known_before or moved * 2 < count_before[old]:
                continue
            if size < 3 and old in known_after:
                continue
            if any(
                explained.get(old[:level]) == new[:level] and old[level:] == new[level:]
                for level in range(1, size)
            ):
                continue
            explained[old] = new
            found.append((known_before[old], known_after[new], moved, count_before[old]))

    def covered(prefix, side):
        return any(
            prefix[:level] in (explained if side == 0 else set(explained.values()))
            for level in range(1, len(prefix) + 1)
        )

    for key in sorted(set(known_before) - set(known_after), key=len):
        if not covered(key, 0) and not any(
            key[:n] in set(known_before) - set(known_after) for n in range(1, len(key))
        ):
            found.append((known_before[key], EMPTY, count_before[key], count_before[key]))
    for key in sorted(set(known_after) - set(known_before), key=len):
        if not covered(key, 1) and not any(
            key[:n] in set(known_after) - set(known_before) for n in range(1, len(key))
        ):
            people = sum(1 for path in after.values() if _key(path[: len(key)]) == key)
            found.append((EMPTY, known_after[key], people, people))

    waiting = 0
    for prev, cur, moved, total in found:
        prev, cur = clean(prev), clean(cur)
        same = [
            *[
                getattr(OrganizationDetected, f"prev_{f}") == v
                for f, v in zip(FIELDS, prev, strict=False)
            ],
            *[getattr(OrganizationDetected, f) == v for f, v in zip(FIELDS, cur, strict=False)],
        ]
        if _known(prev, cur):
            continue
        existing = db.session.scalar(db.select(OrganizationDetected).where(*same))
        if existing is not None and existing.status != "pending":
            continue
        row = existing or OrganizationDetected(
            kind=kind_of(prev, cur),
            level=LEVELS[max(depth(prev), depth(cur)) - 1],
            **{f"prev_{f}": v for f, v in zip(FIELDS, prev, strict=False)},
            **dict(zip(FIELDS, cur, strict=False)),
        )
        row.people_moved, row.people_total = moved, total
        row.import_file = import_file
        row.detected_at = datetime.now()
        if existing is None:
            db.session.add(row)
        waiting += 1
    db.session.flush()
    return waiting


def _ahead_of_hr(before: dict[int, tuple]) -> dict[int, tuple]:
    """`before` as the history already has it: the renames and moves recorded while HR still
    had the old path are applied to the people on it, so the import that catches up with them
    proposes nothing new."""
    known = {_key(p) for path in before.values() for p in _prefixes(path)}
    rows = db.session.scalars(
        db.select(OrganizationChange)
        .where(OrganizationChange.kind.in_(("rename", "move")))
        .order_by(OrganizationChange.id)
    ).all()
    out = dict(before)
    for row in rows:
        prev, cur = prev_of(row), cur_of(row)
        size = depth(prev)
        if _key(cur[:size]) in known or _key(prev[:size]) not in known:
            continue
        for user_id, path in out.items():
            if _key(path[:size]) == _key(prev[:size]):
                out[user_id] = (*cur[:size], *path[size:])
    return out


def _where_path(model, path, prefix=""):
    return [getattr(model, f"{prefix}{f}") == v for f, v in zip(FIELDS, path, strict=True)]


def _known(prev, cur) -> bool:
    """The change is already in the history (recorded before HR caught up), or a new unit was
    already made in Master data by an administrator."""
    recorded = db.select(OrganizationChange.id).where(
        *_where_path(OrganizationChange, prev, "prev_"), *_where_path(OrganizationChange, cur)
    )
    if db.session.scalar(recorded.limit(1)) is not None:
        return True
    if depth(prev) or not depth(cur):
        return False
    made = db.select(OrganizationUnit.id).where(
        OrganizationUnit.hr_overlay.is_(False), *_where_path(OrganizationUnit, cur)
    )
    return db.session.scalar(made.limit(1)) is not None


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
        "detected_at": row.detected_at.isoformat() if row.detected_at else None,
        "status": row.status,
        "change_id": row.change_id,
    }


def resolve(row: OrganizationDetected, status: str, actor: User | None, change=None):
    if row.status != "pending":
        raise Conflict("This change was already handled.")
    row.status = status
    row.resolved_by_id = actor.id if actor else None
    row.resolved_at = datetime.now()
    row.change_id = change.id if change else None
    audit.record(
        f"admin.organization.detected_{status}", actor, target=row, detail=serialize_detected(row)
    )
