"""A structural change can follow a final RA in the same period

ra_assessments loses its unique (location_id, period_year) key: a building has one RA per
period, except a Structural change once the period's RA is final, which the app checks
(services/ra/assessments.py:_check_period). The plain index on location_id stays for the
foreign key.

Revision ID: f8b2d6e4a9c3
Revises: e5a1c3d8f2b4
Create Date: 2026-10-29 14:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f8b2d6e4a9c3"
down_revision = "e5a1c3d8f2b4"
branch_labels = None
depends_on = None

TABLE = "ra_assessments"
COLUMNS = ["location_id", "period_year"]
NAME = "uq_ra_assessments_location_id_period_year"


def _unique() -> tuple[str, str] | None:
    """The unique (location_id, period_year) key, as a constraint or an index, by its name."""
    inspector = sa.inspect(op.get_bind())
    for item in inspector.get_unique_constraints(TABLE):
        if item["column_names"] == COLUMNS:
            return "constraint", item["name"]
    for item in inspector.get_indexes(TABLE):
        if item.get("unique") and item["column_names"] == COLUMNS:
            return "index", item["name"]
    return None


def upgrade():
    found = _unique()
    if not found:
        return
    kind, name = found
    if kind == "index" and name:
        op.drop_index(name, table_name=TABLE)
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(name or NAME, type_="unique")


def downgrade():
    if _unique():
        return
    twice = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT location_id, period_year FROM {TABLE}"  # noqa: S608
                " GROUP BY location_id, period_year HAVING COUNT(*) > 1"
            )
        )
        .first()
    )
    if twice:
        raise RuntimeError(
            "A building has two RAs in one period (a structural change after a final RA); "
            "remove one before downgrading."
        )
    with op.batch_alter_table(TABLE) as batch:
        batch.create_unique_constraint(NAME, COLUMNS)
