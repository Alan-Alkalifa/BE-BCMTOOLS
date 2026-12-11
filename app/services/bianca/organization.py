"""The organization structure in effect (`OrganizationUnit`, one row per unit at every level)
with the number of people HR places in each unit.

Since 2026-12-02 the structure is its own data: LDAP and HR's unit lists change it once someone
confirms them (services/bianca/org_imports.py), as do the manual changes (org_changes.record).
The users' HR fields only count the people; a person in a unit the structure does not have is
a warning of the Users import, not a new unit.
"""

from collections import Counter

from ...extensions import db
from ...models import OrganizationUnit, User

FIELDS = ("directorate", "sub_directorate", "org_group")
# Where a unit's current name and place came from: an LDAP list, HR's list, a manual change, or
# the BIA's own unit (made in Master data before 2026-12-02).
ORIGINS = ("ldap", "hr", "manual", "bia")
# Units an import never proposes to close: named by a person (Add, Edit, Record change) or the
# BIA's own. Renaming a BIA unit by hand makes it `manual`, so it stays kept (Sentry, 8 Dec 2026).
KEPT_FROM_IMPORTS = ("manual", "bia")


def path_of(row):
    return tuple(getattr(row, field) or "" for field in FIELDS)


def depth(path):
    return 3 if path[1] and path[2] else 2 if path[1] else 1


def prefixes(path):
    if path[0]:
        for size in range(1, depth(path) + 1):
            yield (*path[:size], *("",) * (3 - size))


def key(path) -> tuple:
    """A path as names are compared: trimmed, case ignored."""
    return tuple((part or "").strip().casefold() for part in path)


def unit_at(path) -> OrganizationUnit | None:
    return db.session.scalar(
        db.select(OrganizationUnit).where(
            *[
                getattr(OrganizationUnit, field) == value
                for field, value in zip(FIELDS, path, strict=True)
            ]
        )
    )


def parent_path(path) -> tuple | None:
    """The path one level up; None for a Directorate."""
    size = depth(path)
    return None if size <= 1 else (*path[: size - 1], *("",) * (4 - size))


def link_parent(row: OrganizationUnit) -> None:
    """Point the row at the unit one level up (D98: units are known by ID and parent).

    The three name columns stay the path other modules read; `parent_id` follows them, so this
    runs wherever a row is made or takes a new path."""
    above = parent_path(path_of(row))
    parent = unit_at(above) if above else None
    row.parent_id = parent.id if parent is not None else None


def ensure_units(path, origin: str = "hr") -> list[OrganizationUnit]:
    """The rows of `path` and its parents, made (active, with `origin`) where missing."""
    rows: list[OrganizationUnit] = []
    with db.session.no_autoflush:
        parts = tuple((part or "").strip() for part in path)
        for prefix in prefixes(parts + ("",) * (3 - len(parts))):
            row = unit_at(prefix)
            if row is None:
                row = OrganizationUnit(
                    **dict(zip(FIELDS, prefix, strict=True)),
                    origin=origin,
                    parent_id=rows[-1].id if rows else None,
                )
                db.session.add(row)
                db.session.flush()
            rows.append(row)
    return rows


def _available(units: dict) -> set:
    """Paths of the active units that are not under an inactive one."""
    return {
        path
        for path, row in units.items()
        if all(
            units.get(prefix) is not None and units[prefix].is_active for prefix in prefixes(path)
        )
    }


def available_units() -> dict:
    """{path: row} of the available units: active and not under an inactive one."""
    units = {path_of(row): row for row in db.session.scalars(db.select(OrganizationUnit))}
    return {path: units[path] for path in _available(units)}


def available_keys() -> set:
    """`key()` of every available path, for checking names from a file or a person."""
    return {key(path) for path in available_units()}


def register():
    """Return one row per unit of the structure, with its details and its people.

    People are counted where the directory places them, or in their HR unit when a BCM Admin
    chose it (org_sources.placements, 10 Dec 2026); before the first directory upload, from the
    users' profiles."""
    from . import org_sources  # imports this module

    placed = org_sources.placements()
    if placed is not None:
        employees = Counter(unit for path in placed.values() for unit in prefixes(path))
    else:
        people = db.select(User.directorate, User.sub_directorate, User.org_group).where(
            User.is_active.is_(True), User.directorate != ""
        )
        employees = Counter(
            unit for row in db.session.execute(people) for unit in prefixes(path_of(row))
        )
    query = db.select(OrganizationUnit, User).outerjoin(User, OrganizationUnit.owner_id == User.id)
    saved = {path_of(row): (row, owner) for row, owner in db.session.execute(query)}
    units = {path: row for path, (row, _) in saved.items()}
    available = _available(units)
    rows = {}
    for path in sorted(saved, key=lambda parts: tuple(p.casefold() for p in parts)):
        row, owner = saved[path]
        rows[path] = {
            **dict(zip(FIELDS, path, strict=True)),
            "level": FIELDS[depth(path) - 1],
            "id": row.id,
            "parent_id": row.parent_id,
            "code": row.code,
            "description": row.description,
            "owner": (
                {"id": owner.id, "name": owner.display_name or owner.username, "email": owner.email}
                if owner
                else None
            ),
            "origin": row.origin,
            # Older frontends: HR's units (now LDAP's or HR's) and the BIA's own.
            "source": "hr" if row.origin in ("ldap", "hr") else "bia",
            "current_hr": employees[path] > 0,
            "employees": employees[path],
            "waiting_hr": False,
            "left_hr": False,
            "is_active": row.is_active,
            "available": path in available,
        }
    return rows


def assigned_owner(bia) -> User | None:
    """Return the active Master Data Assigned User (`OrganizationUnit.owner`) for a BIA's Group.

    Only an active unit counts. The BIA's full path is tried first; a Group of the same name
    elsewhere is used only when exactly one active unit has that name, so an email never goes to
    the owner of another unit that happens to share the name (audit F5, 10 Dec 2026)."""
    if not getattr(bia, "org_group", None):
        return None
    stmt = (
        db.select(User)
        .join(OrganizationUnit, OrganizationUnit.owner_id == User.id)
        .where(
            OrganizationUnit.org_group == bia.org_group,
            OrganizationUnit.is_active.is_(True),
            User.is_active.is_(True),
        )
    )
    if getattr(bia, "directorate", None) and getattr(bia, "sub_directorate", None):
        exact = db.session.scalar(
            stmt.where(
                OrganizationUnit.directorate == bia.directorate,
                OrganizationUnit.sub_directorate == bia.sub_directorate,
            )
        )
        if exact is not None:
            return exact
    same_name = db.select(db.func.count()).where(
        OrganizationUnit.org_group == bia.org_group, OrganizationUnit.is_active.is_(True)
    )
    if db.session.scalar(same_name) != 1:
        return None
    return db.session.scalar(stmt.limit(1))


def assigned_owner_email(bia) -> str | None:
    """Return the email of the Master Data Assigned User for a BIA's Group, if active."""
    user = assigned_owner(bia)
    return user.email if user and user.email else None
