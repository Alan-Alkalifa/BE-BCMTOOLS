"""SCCA: drop the planned go-live date (Manage/Monitoring refresh PRD, 8 Dec 2026).

A New application no longer asks for a planned go-live date: the Application tab field, the
submit check and the API field are gone, so the column goes too. Downgrade adds it back empty.

Revision ID: a1c3e5f7b9d2
Revises: e3a5c7e9b1d3
Create Date: 2026-12-08 09:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c3e5f7b9d2"
down_revision = "e3a5c7e9b1d3"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    return {col["name"] for col in sa.inspect(op.get_bind()).get_columns("scca_assessments")}


def upgrade():
    if "planned_go_live" in _columns():
        with op.batch_alter_table("scca_assessments") as batch:
            batch.drop_column("planned_go_live")


def downgrade():
    if "planned_go_live" not in _columns():
        op.add_column("scca_assessments", sa.Column("planned_go_live", sa.Date(), nullable=True))
