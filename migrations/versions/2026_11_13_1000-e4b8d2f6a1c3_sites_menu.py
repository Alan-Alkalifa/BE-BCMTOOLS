"""Sites menu: Location is called Sites, Disaster and Incident are under it, Buildings goes

- The menu group Location is called Sites (a label an admin changed is kept).
- Location > Buildings goes: the Buildings register is Administration > Master building. A
  building's page still opens from its RA and from Master building.
- The groups Disaster and Incident move under Sites, after Building map and Guidebook.
- The description of location.access names the Sites menu.

`flask rbac sync` runs after the migrations: it adds Disaster and Incident under Sites when they
are missing, and after a downgrade it adds Location > Buildings back.

Revision ID: e4b8d2f6a1c3
Revises: d1f6b3a8e5c2
Create Date: 2026-11-13 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e4b8d2f6a1c3"
down_revision = "d1f6b3a8e5c2"
branch_labels = None
depends_on = None

GROUP = "locations"
REGISTER = "locations.register"
# (code, sort order under Sites, sort order at the top level)
CRISIS_GROUPS = (("disaster", 50, 44), ("incident", 60, 46))

# (table, column, code, old, new)
WORDING = (
    ("menus", "label", GROUP, "Location", "Sites"),
    (
        "permissions",
        "description",
        "location.access",
        "See the Location, Disaster and Incident menus: every building and branch, the building"
        " map, disasters, incidents and the guidebook (read only; adding and editing need RA"
        " edit rights)",
        "See the Sites menu: the building pages, the building map, the guidebook, disasters and"
        " incidents (read only; adding and editing need RA edit rights)",
    ),
)


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _wording(forward: bool) -> None:
    conn = op.get_bind()
    tables = _tables()
    for table, column, code, old, new in WORDING:
        if table not in tables:
            continue
        before, after = (old, new) if forward else (new, old)
        conn.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :after"  # noqa: S608 (names from WORDING)
                f" WHERE code = :code AND {column} = :before"
            ),
            {"code": code, "before": before, "after": after},
        )


def _menus(forward: bool) -> None:
    if "menus" not in _tables():
        return
    conn = op.get_bind()
    group = conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": GROUP}).scalar()
    if forward:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": REGISTER})
        if group is None:
            return
        for code, nested, _top in CRISIS_GROUPS:
            conn.execute(
                sa.text(
                    "UPDATE menus SET parent_id = :p, sort_order = :o"
                    " WHERE code = :c AND parent_id IS NULL"
                ),
                {"p": group, "o": nested, "c": code},
            )
        return
    for code, _nested, top in CRISIS_GROUPS:
        conn.execute(
            sa.text(
                "UPDATE menus SET parent_id = NULL, sort_order = :o"
                " WHERE code = :c AND parent_id = :p"
            ),
            {"p": group, "o": top, "c": code},
        )


def upgrade():
    _menus(forward=True)
    _wording(forward=True)


def downgrade():
    _wording(forward=False)
    _menus(forward=False)
