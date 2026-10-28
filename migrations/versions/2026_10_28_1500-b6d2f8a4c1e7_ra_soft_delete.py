"""Soft delete for buildings and incidents

- ra_locations and ra_crisis_events: deleted_at (indexed) and deleted_by_id. A deleted row is
  kept (a building keeps its ID) but hidden everywhere.
- ra_locations: the unique (kind, name) constraint goes: a deleted building keeps its name, so
  the name is unique among the buildings not deleted (checked by the app).

Revision ID: b6d2f8a4c1e7
Revises: f3c7a1e5b9d2
Create Date: 2026-10-28 15:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b6d2f8a4c1e7"
down_revision = "f3c7a1e5b9d2"
branch_labels = None
depends_on = None

TABLES = {
    "ra_locations": "fk_ra_locations_deleted_by_id_users",
    "ra_crisis_events": "fk_ra_crisis_events_deleted_by_id_users",
}
NAME_CONSTRAINT = "uq_ra_locations_kind_name"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _kind_name_unique() -> str | None:
    """The unique (kind, name) constraint or index of ra_locations, whatever it is called."""
    inspector = _inspector()
    for item in inspector.get_unique_constraints("ra_locations"):
        if item["column_names"] == ["kind", "name"]:
            return item["name"]
    for item in inspector.get_indexes("ra_locations"):
        if item.get("unique") and item["column_names"] == ["kind", "name"]:
            return item["name"]
    return None


def upgrade():
    for table, key in TABLES.items():
        existing = _columns(table)
        if "deleted_at" not in existing:
            op.add_column(table, sa.Column("deleted_at", sa.DateTime(), nullable=True))
        if "deleted_by_id" not in existing:
            op.add_column(table, sa.Column("deleted_by_id", sa.Integer(), nullable=True))
        index = f"ix_{table}_deleted_at"
        if index not in {item["name"] for item in _inspector().get_indexes(table)}:
            op.create_index(index, table, ["deleted_at"])
        if key not in {fk.get("name") for fk in _inspector().get_foreign_keys(table)}:
            op.create_foreign_key(key, table, "users", ["deleted_by_id"], ["id"])
    name = _kind_name_unique()
    if name:
        with op.batch_alter_table("ra_locations") as batch:
            batch.drop_constraint(name, type_="unique")


def downgrade():
    conn = op.get_bind()
    # Deleted rows can't be told apart once the columns go: remove them for good.
    conn.execute(sa.text("DELETE FROM ra_crisis_events WHERE deleted_at IS NOT NULL"))
    conn.execute(
        sa.text(
            "DELETE FROM ra_locations WHERE deleted_at IS NOT NULL AND id NOT IN"
            " (SELECT location_id FROM ra_assessments)"
        )
    )
    if not _kind_name_unique():
        with op.batch_alter_table("ra_locations") as batch:
            batch.create_unique_constraint(NAME_CONSTRAINT, ["kind", "name"])
    for table, key in TABLES.items():
        if key in {fk.get("name") for fk in _inspector().get_foreign_keys(table)}:
            op.drop_constraint(key, table, type_="foreignkey")
        index = f"ix_{table}_deleted_at"
        if index in {item["name"] for item in _inspector().get_indexes(table)}:
            op.drop_index(index, table_name=table)
        for column in ("deleted_by_id", "deleted_at"):
            if column in _columns(table):
                op.drop_column(table, column)
