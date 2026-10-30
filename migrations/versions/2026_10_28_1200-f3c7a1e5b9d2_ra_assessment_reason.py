"""Reason for assessment, like SCCA's: Annual review, New building, Structural change, After an
incident

- ra_assessments.reason. Existing RAs: New building for a building's first RA (by period, then
  assessment date), Annual review for every later one.

Revision ID: f3c7a1e5b9d2
Revises: e1b5c9d3a7f2
Create Date: 2026-10-28 12:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f3c7a1e5b9d2"
down_revision = "e1b5c9d3a7f2"
branch_labels = None
depends_on = None

TABLE = "ra_assessments"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    if "reason" not in _columns():
        op.add_column(TABLE, sa.Column("reason", sa.String(20), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            f"SELECT id, location_id FROM {TABLE} WHERE reason IS NULL"  # noqa: S608
            " ORDER BY location_id, period_year, assessment_date, id"
        )
    ).all()
    seen = {
        location_id
        for (location_id,) in conn.execute(
            sa.text(f"SELECT DISTINCT location_id FROM {TABLE} WHERE reason IS NOT NULL")  # noqa: S608
        )
    }
    for assessment_id, location_id in rows:
        reason = "annual_review" if location_id in seen else "new_building"
        seen.add(location_id)
        conn.execute(
            sa.text(f"UPDATE {TABLE} SET reason = :r WHERE id = :i"),  # noqa: S608
            {"r": reason, "i": assessment_id},
        )


def downgrade():
    if "reason" in _columns():
        op.drop_column(TABLE, "reason")
