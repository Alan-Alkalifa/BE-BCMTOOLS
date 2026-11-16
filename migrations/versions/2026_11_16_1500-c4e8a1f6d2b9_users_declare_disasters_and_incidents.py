"""The users who work on RAs may declare disasters and incidents

The BCM User, RA HQ User and RA Branch User roles get `ra.disaster.declare` and
`ra.incident.declare`. A declared one still waits for someone else's approval, and updating,
closing and reopening it stays with `ra.disaster.update` / `ra.incident.update`.
Everyone's permissions are read again on their next request.

The downgrade takes the two declare permissions back from those three roles.

Revision ID: c4e8a1f6d2b9
Revises: b7e3c1f9a4d2
Create Date: 2026-11-16 15:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c4e8a1f6d2b9"
down_revision = "b7e3c1f9a4d2"
branch_labels = None
depends_on = None

DECLARES = ("ra.disaster.declare", "ra.incident.declare")
DECLARERS = ("bcm_user", "ra_hq_user", "ra_branch_user")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _id(conn, table: str, code: str):
    return conn.execute(
        sa.text(f"SELECT id FROM {table} WHERE code = :c"),  # noqa: S608 (fixed table names)
        {"c": code},
    ).scalar()


def _pairs(conn):
    """(role id, permission id) for each of the three roles and both declare permissions."""
    for role in DECLARERS:
        role_id = _id(conn, "roles", role)
        for code in DECLARES:
            perm_id = _id(conn, "permissions", code)
            if role_id and perm_id:
                yield role_id, perm_id


def _bump(conn) -> None:
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    if not {"permissions", "roles", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for role_id, perm_id in list(_pairs(conn)):
        held = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not held:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )
    _bump(conn)


def downgrade():
    if not {"permissions", "roles", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for role_id, perm_id in list(_pairs(conn)):
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        )
    _bump(conn)
