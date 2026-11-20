"""Sites permissions are sites.*, and the Sites settings have their own configuration

- The Sites group's codes are renamed, keeping every grant and menu (they point at the row):
  location.access → sites.access, location.master → sites.master, ra.disaster.declare /
  update → sites.disaster.declare / update, ra.incident.declare / update →
  sites.incident.declare / update, ra.location.approve → sites.approve. Their module becomes
  `sites`.
- Administration > Sites configuration (disaster or incident per hazard, earthquakes, past
  disasters) moves out of RA configuration with its own permissions: sites.config.view, given to
  every role holding ra.config.view, and sites.config.manage, given to every role holding
  ra.config.manage, so nobody loses anything. Its menu is added under Administration.
Everyone's permissions are read again on their next request.

The downgrade puts the old codes back and removes the two permissions and the menu.

Revision ID: d5a9e3c7f1b4
Revises: c3f7a1d9e5b2
Create Date: 2026-11-18 14:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d5a9e3c7f1b4"
down_revision = "c3f7a1d9e5b2"
branch_labels = None
depends_on = None

# old code, old module, new code
RENAMES = (
    ("location.access", "location", "sites.access"),
    ("location.master", "location", "sites.master"),
    ("ra.disaster.declare", "location", "sites.disaster.declare"),
    ("ra.disaster.update", "location", "sites.disaster.update"),
    ("ra.incident.declare", "location", "sites.incident.declare"),
    ("ra.incident.update", "location", "sites.incident.update"),
    ("ra.location.approve", "location", "sites.approve"),
)
# new code, description, the RA configuration permission whose roles get it
ADDED = (
    (
        "sites.config.view",
        "Read the Sites configuration: disaster or incident per hazard, earthquakes, past"
        " disasters",
        "ra.config.view",
    ),
    (
        "sites.config.manage",
        "Change the Sites configuration: disaster or incident per hazard, earthquakes, past"
        " disasters",
        "ra.config.manage",
    ),
)
MENU = "admin.sites_config"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _id(conn, table: str, code: str):
    return conn.execute(
        sa.text(f"SELECT id FROM {table} WHERE code = :c"),  # noqa: S608 (fixed table names)
        {"c": code},
    ).scalar()


def _rename(conn, old: str, new: str, module: str) -> None:
    """Rename `old` to `new`. When both are there (`flask rbac sync` ran first and added
    `new`), `old`'s grants and menus move to `new` and `old` is deleted."""
    old_id, new_id = _id(conn, "permissions", old), _id(conn, "permissions", new)
    if not old_id:
        return
    if not new_id:
        conn.execute(
            sa.text("UPDATE permissions SET code = :n, module = :m WHERE id = :p"),
            {"p": old_id, "n": new, "m": module},
        )
        return
    roles = conn.execute(
        sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"), {"p": old_id}
    ).scalars()
    for role_id in list(roles):
        held = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": new_id},
        ).scalar()
        if not held:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": new_id},
            )
    if "menus" in _tables():
        conn.execute(
            sa.text("UPDATE menus SET permission_id = :n WHERE permission_id = :o"),
            {"o": old_id, "n": new_id},
        )
    conn.execute(sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": old_id})
    conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": old_id})
    conn.execute(
        sa.text("UPDATE permissions SET module = :m WHERE id = :p"), {"p": new_id, "m": module}
    )


def _bump(conn) -> None:
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for old, _module, new in RENAMES:
        _rename(conn, old, new, "sites")
    for code, description, source in ADDED:
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, :m, :d)"),
                {"c": code, "m": "sites", "d": description},
            )
        added, source_id = _id(conn, "permissions", code), _id(conn, "permissions", source)
        if not source_id:
            continue
        roles = conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"),
            {"p": source_id},
        ).scalars()
        for role_id in list(roles):
            held = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": added},
            ).scalar()
            if not held:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": added},
                )
    if "menus" in _tables() and not _id(conn, "menus", MENU):
        parent = _id(conn, "menus", "admin")
        if parent:
            conn.execute(
                sa.text(
                    "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                    " permission_id, is_active) VALUES (:c, 'Sites configuration',"
                    " 'i-lucide-map-pinned', '/admin/sites-config', :pa, 49, :pe, 1)"
                ),
                {"c": MENU, "pa": parent, "pe": _id(conn, "permissions", "sites.config.view")},
            )
    _bump(conn)


def downgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    if "menus" in _tables():
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU})
    for code, _description, _source in ADDED:
        added = _id(conn, "permissions", code)
        if added:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": added}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": added})
    for old, module, new in RENAMES:
        _rename(conn, new, old, module)
    _bump(conn)
