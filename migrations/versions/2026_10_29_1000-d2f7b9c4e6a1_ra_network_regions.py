"""The region directory for branches, and a branch's directorate and area

- ra_network_units: the Network organisation as the DataRegion sheet (LDAP in production) lists
  it: directorate, sub directorate (the region), group (the area), level, head, office, city.
  Filled with `flask ra import-regions`.
- ra_locations: directorate and area beside the existing region.

Revision ID: d2f7b9c4e6a1
Revises: c8e4a2f6d1b3
Create Date: 2026-10-29 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d2f7b9c4e6a1"
down_revision = "c8e4a2f6d1b3"
branch_labels = None
depends_on = None

TABLE = "ra_network_units"


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade():
    if TABLE not in _inspector().get_table_names():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("seq", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("directorate", sa.String(255), nullable=False),
            sa.Column("sub_directorate", sa.String(255), nullable=False),
            sa.Column("group_name", sa.String(255), nullable=True),
            sa.Column("org_level", sa.String(16), nullable=True),
            sa.Column("head_name", sa.String(255), nullable=True),
            sa.Column("office", sa.String(255), nullable=True),
            sa.Column("city", sa.String(255), nullable=True),
        )
    index = f"ix_{TABLE}_sub_directorate"
    if index not in {item["name"] for item in _inspector().get_indexes(TABLE)}:
        op.create_index(index, TABLE, ["sub_directorate"])
    columns = {column["name"] for column in _inspector().get_columns("ra_locations")}
    for name in ("directorate", "area"):
        if name not in columns:
            op.add_column("ra_locations", sa.Column(name, sa.String(255), nullable=True))


def downgrade():
    columns = {column["name"] for column in _inspector().get_columns("ra_locations")}
    for name in ("area", "directorate"):
        if name in columns:
            op.drop_column("ra_locations", name)
    if TABLE in _inspector().get_table_names():
        op.drop_table(TABLE)
