"""Four-eyes approval of buildings and incidents, like an RA configuration publish

- ra_locations: approval_status (pending / approved / rejected), approval_action (register /
  deactivate), who asked and when, who decided, when and why. Existing buildings are
  approved.
- ra_crisis_events: decided_by_id, decided_at, decision_note. A declared incident is now
  pending until someone else approves it (open) or rejects it (rejected); existing ones keep
  their status.
- Permission ra.location.approve, granted to Administrator, BCM admin and BCM management.

Revision ID: a7d3f9b2c5e8
Revises: f1c6a8e3d2b7
Create Date: 2026-10-26 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a7d3f9b2c5e8"
down_revision = "f1c6a8e3d2b7"
branch_labels = None
depends_on = None

LOCATIONS = "ra_locations"
CRISES = "ra_crisis_events"
PERMISSION = (
    "ra.location.approve",
    "Approve or reject new buildings, building deactivations and declared incidents requested"
    " by someone else",
)
ROLES = ("administrator", "bcm_admin", "bcm_management")
# (table, column) -> foreign key name
KEYS = {
    (LOCATIONS, "requested_by_id"): "fk_ra_locations_requested_by_id_users",
    (LOCATIONS, "decided_by_id"): "fk_ra_locations_decided_by_id_users",
    (CRISES, "decided_by_id"): "fk_ra_crisis_events_decided_by_id_users",
}


def _location_columns():
    return (
        sa.Column(
            "approval_status", sa.String(16), nullable=False, server_default="approved"
        ),
        sa.Column("approval_action", sa.String(16), nullable=True),
        sa.Column("requested_by_id", sa.Integer(), nullable=True),
        sa.Column("requested_at", sa.DateTime(), nullable=True),
        sa.Column("decided_by_id", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
    )


def _crisis_columns():
    return (
        sa.Column("decided_by_id", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
    )


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _id(conn, table, code):
    assert table in {"permissions", "roles"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _add(table: str, columns) -> None:
    existing = _columns(table)
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)
    keys = {fk.get("name") for fk in _inspector().get_foreign_keys(table)}
    for (key_table, column), name in KEYS.items():
        if key_table == table and name not in keys:
            op.create_foreign_key(name, table, "users", [column], ["id"])


def _drop(table: str, columns) -> None:
    names = {column.name for column in columns}
    # MySQL won't drop a column whose foreign key still exists: drop the key first.
    for fk in _inspector().get_foreign_keys(table):
        if set(fk["constrained_columns"]) & names and fk.get("name"):
            op.drop_constraint(fk["name"], table, type_="foreignkey")
    existing = _columns(table)
    for name in names & existing:
        op.drop_column(table, name)


def upgrade():
    _add(LOCATIONS, _location_columns())
    if "ix_ra_locations_approval_status" not in {
        index["name"] for index in _inspector().get_indexes(LOCATIONS)
    }:
        op.create_index("ix_ra_locations_approval_status", LOCATIONS, ["approval_status"])
    _add(CRISES, _crisis_columns())

    conn = op.get_bind()
    if "permissions" not in _tables():
        return
    code, description = PERMISSION
    if not _id(conn, "permissions", code):
        conn.execute(
            sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, 'ra', :d)"),
            {"c": code, "d": description},
        )
    perm_id = _id(conn, "permissions", code)
    for role in ROLES:
        role_id = _id(conn, "roles", role)
        if not role_id:
            continue
        exists = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not exists:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    perm_id = _id(conn, "permissions", PERMISSION[0])
    if perm_id:
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
        )
        conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    # Pending and rejected incidents didn't exist before: a pending one becomes open, a
    # rejected one closed.
    conn.execute(sa.text(f"UPDATE {CRISES} SET status = 'open' WHERE status = 'pending'"))  # noqa: S608
    conn.execute(sa.text(f"UPDATE {CRISES} SET status = 'closed' WHERE status = 'rejected'"))  # noqa: S608
    _drop(CRISES, _crisis_columns())
    if "ix_ra_locations_approval_status" in {
        index["name"] for index in _inspector().get_indexes(LOCATIONS)
    }:
        op.drop_index("ix_ra_locations_approval_status", table_name=LOCATIONS)
    _drop(LOCATIONS, _location_columns())
