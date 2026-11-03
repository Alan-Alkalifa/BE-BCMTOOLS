"""location.access: the Location module gets its own permission, apart from RA

- Permission location.access (module "location"): see the Location menu and read every
  building and branch, the building map, incidents and the incident guidebook.
- Granted to every role, so everyone keeps (or gets) the Location menu; an administrator can
  take it off a role in Administration > Roles and permissions.
- The Location menus (Buildings, Building map, Incidents, Incident guidebook) need it instead
  of ra.access, unless an administrator gave a menu another permission.

Revision ID: c8e2f4a7d1b9
Revises: b6e3d9a2c4f7
Create Date: 2026-11-03 14:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c8e2f4a7d1b9"
down_revision = "b6e3d9a2c4f7"
branch_labels = None
depends_on = None

CODE = "location.access"
DESCRIPTION = (
    "See the Location menu: every building and branch, the building map, incidents and the"
    " incident guidebook (read only; adding and editing need RA edit rights)"
)
MENUS = ("locations.register", "locations.map", "locations.crises", "locations.guidebook")
RA_ACCESS_DESCRIPTIONS = {
    "ra.access": "RA (head office): see its menus; open its assessments and its buildings; sign"
    " off when assigned",
    "ra_branch.access": "RA Branch: see its menus; open its assessments and its branches; sign"
    " off when assigned",
}


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _permission_id(conn, code):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()


def _set_menus(conn, from_code, to_code):
    source, target = _permission_id(conn, from_code), _permission_id(conn, to_code)
    if not (source and target):
        return
    for menu in MENUS:
        conn.execute(
            sa.text("UPDATE menus SET permission_id = :t WHERE code = :m AND permission_id = :s"),
            {"t": target, "s": source, "m": menu},
        )


def upgrade():
    if "permissions" not in _tables():
        return
    conn = op.get_bind()
    if not _permission_id(conn, CODE):
        conn.execute(
            sa.text(
                "INSERT INTO permissions (code, module, description) VALUES (:c, 'location', :d)"
            ),
            {"c": CODE, "d": DESCRIPTION},
        )
    perm_id = _permission_id(conn, CODE)
    for (role_id,) in conn.execute(sa.text("SELECT id FROM roles")).all():
        granted = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not granted:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )
    if "menus" in _tables():
        _set_menus(conn, "ra.access", CODE)
    for code, description in RA_ACCESS_DESCRIPTIONS.items():
        conn.execute(
            sa.text("UPDATE permissions SET description = :d WHERE code = :c"),
            {"c": code, "d": description},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    if "permissions" not in _tables():
        return
    conn = op.get_bind()
    perm_id = _permission_id(conn, CODE)
    if not perm_id:
        return
    if "menus" in _tables():
        # Any menu an administrator gave location.access goes back to ra.access too.
        conn.execute(
            sa.text("UPDATE menus SET permission_id = :r WHERE permission_id = :p"),
            {"r": _permission_id(conn, "ra.access"), "p": perm_id},
        )
    conn.execute(sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id})
    conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
