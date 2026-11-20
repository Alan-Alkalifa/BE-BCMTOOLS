"""Review years per hazard rating, and OpenAQ's daily PM2.5 kept per sensor

- ra_ratings: review_from_year and review_to_year, the years the assessor reviewed the hazard's
  past occurrences over (empty: the last dibi_years years).
- ra_air_daily: one row per OpenAQ sensor and local day with its PM2.5 average, so a hazard's
  review years and the building map's trend can be counted and drawn
  (services/ra/air_quality.py). The buildings read before keep only totals, so they are read
  again (read_at cleared).

Revision ID: b8e4f2a6c9d3
Revises: a9d3c7e5f2b4 (the merge of a7d2e9c4b6f1 and b4c7e2a9d1f6)
Create Date: 2026-11-17 18:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b8e4f2a6c9d3"
down_revision = "a9d3c7e5f2b4"
branch_labels = None
depends_on = None

RATINGS = "ra_ratings"
DAILY = "ra_air_daily"
AIR = "ra_air_quality"
RATING_COLUMNS = ("review_from_year", "review_to_year")


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade():
    if RATINGS in _tables():
        have = _columns(RATINGS)
        for name in RATING_COLUMNS:
            if name not in have:
                op.add_column(RATINGS, sa.Column(name, sa.SmallInteger(), nullable=True))
    if DAILY not in _tables():
        op.create_table(
            DAILY,
            sa.Column("sensor_id", sa.Integer(), primary_key=True),
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("value", sa.Numeric(7, 1), nullable=False),
        )
        if AIR in _tables():
            op.execute(sa.text(f"UPDATE {AIR} SET read_at = NULL"))


def downgrade():
    if DAILY in _tables():
        op.drop_table(DAILY)
    if RATINGS in _tables():
        have = _columns(RATINGS)
        for name in reversed(RATING_COLUMNS):
            if name in have:
                op.drop_column(RATINGS, name)
