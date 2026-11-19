"""Declaring disasters and incidents are two permissions, in the Sites group

- `ra.crisis.declare` (declare, update, close and reopen disasters and incidents) becomes
  `ra.disaster.declare` (disasters), keeping the roles that hold it.
- `ra.incident.declare` (incidents) is added and given to the same roles, so nobody loses
  anything; narrow it in Roles and permissions.
- Both, with `ra.location.approve`, are in the Sites group (`module` `location`).
Everyone's permissions are read again on their next request.

The downgrade puts `ra.crisis.declare` back (the disaster permission's roles) and removes
`ra.incident.declare`.

Revision ID: a2d7e5c9f1b3
Revises: f6c1a9e3d5b7
Create Date: 2026-11-16 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a2d7e5c9f1b3"
down_revision = "f6c1a9e3d5b7"
branch_labels = None
depends_on = None

OLD = ("ra.crisis.declare", "ra", "Declare, update and close disasters on the building map")
DISASTER = ("ra.disaster.declare", "location", "Declare, update, close and reopen disasters")
INCIDENT = ("ra.incident.declare", "location", "Declare, update, close and reopen incidents")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _id(conn, code: str):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()


def _roles(conn, perm_id) -> list[int]:
    return list(
        conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"),
            {"p": perm_id},
        ).scalars()
    )


def _grant(conn, role_ids: list[int], perm_id) -> None:
    for role_id in role_ids:
        held = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not held:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )


def _delete(conn, perm_id) -> None:
    conn.execute(sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id})
    conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})


def _rename(conn, old: tuple, new: tuple) -> None:
    """`old` becomes `new`, keeping its roles (merged into `new` when both are there)."""
    old_id, new_id = _id(conn, old[0]), _id(conn, new[0])
    if old_id and new_id:
        _grant(conn, _roles(conn, old_id), new_id)
        _delete(conn, old_id)
    elif old_id:
        conn.execute(
            sa.text(
                "UPDATE permissions SET code = :c, module = :m, description = :d WHERE id = :p"
            ),
            {"c": new[0], "m": new[1], "d": new[2], "p": old_id},
        )


def _bump(conn) -> None:
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    _rename(conn, OLD, DISASTER)
    disaster_id = _id(conn, DISASTER[0])
    if not _id(conn, INCIDENT[0]):
        conn.execute(
            sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, :m, :d)"),
            {"c": INCIDENT[0], "m": INCIDENT[1], "d": INCIDENT[2]},
        )
    if disaster_id:
        _grant(conn, _roles(conn, disaster_id), _id(conn, INCIDENT[0]))
    _bump(conn)


def downgrade():
    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    incident_id = _id(conn, INCIDENT[0])
    if incident_id:
        _delete(conn, incident_id)
    _rename(conn, DISASTER, OLD)
    _bump(conn)
