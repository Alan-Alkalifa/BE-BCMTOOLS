"""RA configuration > Past disasters: the index of the DIBI records table

- ix_ra_past_disasters_newest (year, occurred_at, id): RA configuration > Past disasters lists
  the stored DIBI records by area and opens an area's records newest first.

Revision ID: b4e8c2a6d0f1
Revises: a7c1e9f3b5d2
Create Date: 2026-12-02 09:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b4e8c2a6d0f1"
down_revision = "a7c1e9f3b5d2"
branch_labels = None
depends_on = None

RECORDS = "ra_past_disasters"
INDEX = "ix_ra_past_disasters_newest"


def _indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(RECORDS)}


def upgrade():
    if INDEX not in _indexes():
        op.create_index(INDEX, RECORDS, ["year", "occurred_at", "id"])


def downgrade():
    if INDEX in _indexes():
        op.drop_index(INDEX, table_name=RECORDS)
