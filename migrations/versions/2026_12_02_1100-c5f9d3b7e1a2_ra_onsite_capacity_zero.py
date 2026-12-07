"""RA buildings: on-site capacity starts at 0

- ra_locations.onsite_capacity gets the server default 0, so a building saved without a capacity
  has 0, not an empty value.
- A building with no capacity (NULL) becomes 0.

Revision ID: c5f9d3b7e1a2
Revises: b4e8c2a6d0f1
Create Date: 2026-12-02 11:00:00

The column stays nullable, so an older frontend that still sends null keeps working (the
service stores 0 for it). MySQL commits DDL immediately, so each step checks what is already
there and the update can run again. The downgrade only drops the default: the values stay
(a 0 can't be told from a capacity someone typed).
"""

import sqlalchemy as sa
from alembic import op

revision = "c5f9d3b7e1a2"
down_revision = "b4e8c2a6d0f1"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
COLUMN = "onsite_capacity"


def _column() -> dict | None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return next((c for c in inspector.get_columns(TABLE) if c["name"] == COLUMN), None)


def upgrade():
    column = _column()
    if column is None:
        return
    # Batch mode: SQLite can't change a default in place; MySQL gets a plain ALTER.
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column(
            COLUMN, existing_type=sa.Integer(), existing_nullable=True, server_default="0"
        )
    locations = sa.table(TABLE, sa.column(COLUMN, sa.Integer))
    op.execute(locations.update().where(locations.c.onsite_capacity.is_(None)).values(onsite_capacity=0))


def downgrade():
    if _column() is None:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column(
            COLUMN, existing_type=sa.Integer(), existing_nullable=True, server_default=None
        )
