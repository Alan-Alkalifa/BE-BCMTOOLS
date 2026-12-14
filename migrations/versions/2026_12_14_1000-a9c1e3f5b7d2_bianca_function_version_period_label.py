"""bianca_function_versions.period holds a window run's name and dates (period.py, MoM 14 Dec)

The period of a BIA is now the run of the assessment window it was started in ("Annual review
2026 (01 Jan 2026 - 31 Mar 2026)"), or the calendar year: 16 characters no longer hold it.

Revision ID: a9c1e3f5b7d2
Revises: e5a7c9d1f3b6
Create Date: 2026-12-14 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a9c1e3f5b7d2"
down_revision = "e5a7c9d1f3b6"
branch_labels = None
depends_on = None

TABLE = "bianca_function_versions"


def _length() -> int | None:
    for column in sa.inspect(op.get_bind()).get_columns(TABLE):
        if column["name"] == "period":
            return getattr(column["type"], "length", None)
    return None


def upgrade():
    if (_length() or 0) < 160:
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(
                "period",
                existing_type=sa.String(16),
                type_=sa.String(160),
                existing_nullable=True,
            )


def downgrade():
    if (_length() or 0) > 16:
        op.execute(sa.text(f"UPDATE {TABLE} SET period = LEFT(period, 16)"))
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(
                "period",
                existing_type=sa.String(160),
                type_=sa.String(16),
                existing_nullable=True,
            )
