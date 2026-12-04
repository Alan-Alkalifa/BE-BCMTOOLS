"""SCCA assessment windows that repeat every year (`repeat_yearly`): a window such as Q1 runs
on the same days each year, from its first year on.

Revision ID: e4a6c8e0f2b5
Revises: d2e4f6a8b0c3
Create Date: 2026-12-03 16:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e4a6c8e0f2b5"
down_revision = "d2e4f6a8b0c3"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    columns = {col["name"] for col in sa.inspect(conn).get_columns("scca_assessment_windows")}
    if "repeat_yearly" not in columns:
        op.add_column(
            "scca_assessment_windows",
            sa.Column("repeat_yearly", sa.Boolean(), nullable=False, server_default="0"),
        )


def downgrade():
    conn = op.get_bind()
    columns = {col["name"] for col in sa.inspect(conn).get_columns("scca_assessment_windows")}
    if "repeat_yearly" in columns:
        with op.batch_alter_table("scca_assessment_windows") as batch:
            batch.drop_column("repeat_yearly")
