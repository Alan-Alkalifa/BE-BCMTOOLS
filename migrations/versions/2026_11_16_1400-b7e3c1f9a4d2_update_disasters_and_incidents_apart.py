"""Declaring a disaster (incident) and changing it are two permissions

- `ra.disaster.declare` / `ra.incident.declare` now only declare.
- `ra.disaster.update` / `ra.incident.update` (update, close and reopen) are added, in the
  Sites group, and given to every role holding the matching declare permission, so nobody
  loses anything; take them off in Roles and permissions for users who only declare.
Everyone's permissions are read again on their next request.

The downgrade removes the two update permissions and puts the declare descriptions back.

Revision ID: b7e3c1f9a4d2
Revises: a2d7e5c9f1b3
Create Date: 2026-11-16 14:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b7e3c1f9a4d2"
down_revision = "a2d7e5c9f1b3"
branch_labels = None
depends_on = None

# (declare code, its new description, its old description, update code, update description)
PAIRS = (
    (
        "ra.disaster.declare",
        "Declare disasters",
        "Declare, update, close and reopen disasters",
        "ra.disaster.update",
        "Update, close and reopen disasters",
    ),
    (
        "ra.incident.declare",
        "Declare incidents",
        "Declare, update, close and reopen incidents",
        "ra.incident.update",
        "Update, close and reopen incidents",
    ),
)


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _id(conn, code: str):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()


def _describe(conn, code: str, description: str) -> None:
    conn.execute(
        sa.text("UPDATE permissions SET description = :d WHERE code = :c"),
        {"c": code, "d": description},
    )


def _bump(conn) -> None:
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for declare, declare_text, _old, update, update_text in PAIRS:
        _describe(conn, declare, declare_text)
        if not _id(conn, update):
            conn.execute(
                sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, :m, :d)"),
                {"c": update, "m": "location", "d": update_text},
            )
        declare_id, update_id = _id(conn, declare), _id(conn, update)
        if not declare_id:
            continue
        roles = conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"),
            {"p": declare_id},
        ).scalars()
        for role_id in list(roles):
            held = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": update_id},
            ).scalar()
            if not held:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": update_id},
                )
    _bump(conn)


def downgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for declare, _new, old_text, update, _update_text in PAIRS:
        update_id = _id(conn, update)
        if update_id:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": update_id}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": update_id})
        _describe(conn, declare, old_text)
    _bump(conn)
