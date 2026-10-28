"""Locations: a menu group of its own for the places RA and RA Branch share

- New top-level group "Locations" (between RA Branch and Administration) with Locations (one
  register of head office buildings and branches), Location map, Crises and Crisis guidebook.
- Those four menus move out of RA, with new codes and routes; a label, icon or visibility an
  admin changed is kept. RA Branch > Branches is removed: branches are in the one register.

Revision ID: 7b2e4d9a1c63
Revises: d5a3c9e1f7b4
Create Date: 2026-10-22 09:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "7b2e4d9a1c63"
down_revision = "d5a3c9e1f7b4"
branch_labels = None
depends_on = None

GROUP = ("locations", "Locations", "i-lucide-map-pinned", 50)
# old code, old route, old order -> new code, new route, new order
MOVES = (
    ("ra.locations", "/ra/locations", 40, "locations.register", "/locations", 10),
    ("ra.map", "/ra/map", 50, "locations.map", "/locations/map", 20),
    ("ra.crises", "/ra/crises", 60, "locations.crises", "/crises", 30),
    ("ra.playbook", "/ra/guidebook", 70, "locations.guidebook", "/crises/guidebook", 40),
)
BRANCHES = ("ra_branch.locations", "Branches", "i-lucide-landmark", "/ra-branch/locations", 40)


def _id(conn, code):
    return conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": code}).scalar()


def _access(conn):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = 'ra.access'")).scalar()


def _move(conn, old, old_route, new, new_route, parent, order):
    """Rename `old` to `new` under `parent`; the route follows unless an admin changed it."""
    if not _id(conn, old) or _id(conn, new) or not parent:
        return
    conn.execute(
        sa.text(
            "UPDATE menus SET code = :new, parent_id = :p, sort_order = :o,"
            " route = CASE WHEN route = :old_route THEN :new_route ELSE route END"
            " WHERE code = :old"
        ),
        {"new": new, "p": parent, "o": order, "old": old, "old_route": old_route,
         "new_route": new_route},
    )  # fmt: skip


def upgrade():
    conn = op.get_bind()
    code, label, icon, order = GROUP
    if not _id(conn, code):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES (:c, :l, :i, NULL, NULL, :o, NULL, 1)"
            ),
            {"c": code, "l": label, "i": icon, "o": order},
        )
    group = _id(conn, code)
    for old, old_route, _old_order, new, new_route, new_order in MOVES:
        _move(conn, old, old_route, new, new_route, group, new_order)
    conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": BRANCHES[0]})


def downgrade():
    conn = op.get_bind()
    ra = _id(conn, "ra")
    for old, old_route, old_order, new, new_route, _new_order in MOVES:
        _move(conn, new, new_route, old, old_route, ra, old_order)
    code, label, icon, route, order = BRANCHES
    branch = _id(conn, "ra_branch")
    if branch and not _id(conn, code):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES (:c, :l, :i, :r, :p, :o, :pe, 1)"
            ),
            {"c": code, "l": label, "i": icon, "r": route, "p": branch, "o": order,
             "pe": _access(conn)},
        )  # fmt: skip
    group = _id(conn, GROUP[0])
    if group:
        children = conn.execute(
            sa.text("SELECT COUNT(*) FROM menus WHERE parent_id = :g"), {"g": group}
        ).scalar()
        if not children:
            conn.execute(sa.text("DELETE FROM menus WHERE id = :g"), {"g": group})
