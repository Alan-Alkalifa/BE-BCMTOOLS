"""The evacuee allowance is never empty: 0 (receives nobody) until someone says.

`ra_locations.evacuee_allowance` NULL becomes 0, then the column is NOT NULL with a server
default of 0. Expand-only: every deployed version already reads 0 as "receives nobody", and an
older one that sends null is turned into 0 by the service before saving. Safe to run again: the
column is changed only while it is still nullable.

Revision ID: f6b8d0e2a4c7
Revises: e5a7c9d1f3b6
Create Date: 2026-12-14 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f6b8d0e2a4c7"
down_revision = "e5a7c9d1f3b6"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
COLUMN = "evacuee_allowance"


def _column() -> dict | None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return next((c for c in inspector.get_columns(TABLE) if c["name"] == COLUMN), None)


def upgrade():
    column = _column()
    if column is None:
        return
    locations = sa.table(TABLE, sa.column(COLUMN, sa.Integer))
    op.execute(locations.update().where(locations.c[COLUMN].is_(None)).values({COLUMN: 0}))
    if column["nullable"]:
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(
                COLUMN, existing_type=sa.Integer(), nullable=False, server_default="0"
            )


def downgrade():
    # Nullable again, without a default; the zeros stay (0 and empty both receive nobody).
    column = _column()
    if column is None or column["nullable"]:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column(COLUMN, existing_type=sa.Integer(), nullable=True, server_default=None)
