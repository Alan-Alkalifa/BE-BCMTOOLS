"""BIA register: live HR paths with optional BIA metadata, plus BIA-owned units."""

from collections import Counter

from ...extensions import db
from ...models import OrganizationChange, OrganizationUnit, User
from . import lookups

FIELDS = ("directorate", "sub_directorate", "org_group")


def path_of(row):
    return tuple(getattr(row, field) or "" for field in FIELDS)


def depth(path):
    return 3 if path[1] and path[2] else 2 if path[1] else 1


def prefixes(path):
    if path[0]:
        for size in range(1, depth(path) + 1):
            yield (*path[:size], *("",) * (3 - size))


def register():
    """Return one row per level, even for HR units without a saved BIA mapping."""
    people = db.select(User.directorate, User.sub_directorate, User.org_group).where(
        User.is_active.is_(True), User.directorate != ""
    )
    employees = Counter(
        unit for row in db.session.execute(people) for unit in prefixes(path_of(row))
    )
    hr = set(employees)
    paths = lookups.organization_paths()
    available = {
        unit for row in db.session.execute(db.select(paths)) for unit in prefixes(path_of(row))
    }
    query = db.select(OrganizationUnit, User).outerjoin(User, OrganizationUnit.owner_id == User.id)
    saved = {path_of(row): (row, owner) for row, owner in db.session.execute(query)}
    all_paths = hr | {unit for path in saved for unit in prefixes(path)}
    # HR units' details at a path HR no longer has: either a recorded change moved them there
    # ahead of the HR data (waiting for HR), or HR moved the people and the change that would
    # carry the details along is not confirmed yet (no longer in HR).
    changed_to = {
        tuple(p.casefold() for p in (c.directorate, c.sub_directorate, c.org_group))
        for c in db.session.scalars(
            db.select(OrganizationChange).where(
                OrganizationChange.kind.in_(("rename", "move", "new"))
            )
        )
    }
    stranded = {
        unit
        for path, (row, _) in saved.items()
        if row.hr_overlay
        for unit in prefixes(path)
        if unit not in hr
    }
    waiting = {
        unit
        for unit in stranded
        if any(tuple(p.casefold() for p in prefix) in changed_to for prefix in prefixes(unit))
    }
    rows = {}
    for path in sorted(all_paths, key=lambda parts: tuple(p.casefold() for p in parts)):
        row, owner = saved.get(path, (None, None))
        rows[path] = {
            **dict(zip(FIELDS, path, strict=True)),
            "level": FIELDS[depth(path) - 1],
            "id": row.id if row else None,
            "code": row.code if row else None,
            "description": row.description if row else None,
            "owner": (
                {"id": owner.id, "name": owner.display_name or owner.username, "email": owner.email}
                if owner
                else None
            ),
            "source": "hr" if path in hr or path in stranded else "bia",
            "current_hr": path in hr,
            "employees": employees[path],
            "waiting_hr": path in waiting,
            "left_hr": path in stranded and path not in waiting,
            "is_active": path in hr or (row.is_active if row else path in available),
            "available": path in available,
        }
    return rows


def assigned_owner(bia) -> User | None:
    """Return the active Master Data Assigned User (`OrganizationUnit.owner`) for a BIA's Group."""
    if not getattr(bia, "org_group", None):
        return None
    stmt = (
        db.select(User)
        .join(OrganizationUnit, OrganizationUnit.owner_id == User.id)
        .where(
            OrganizationUnit.org_group == bia.org_group,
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
    return db.session.scalar(stmt.order_by(OrganizationUnit.id).limit(1))


def assigned_owner_email(bia) -> str | None:
    """Return the email of the Master Data Assigned User for a BIA's Group, if active."""
    user = assigned_owner(bia)
    return user.email if user and user.email else None
