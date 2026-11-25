"""Media Cloud read per incident hazard across Indonesia

- ra_mediacloud_hazard_reads: per incident hazard, how far Media Cloud was read (from 2016), the
  stories read and how many named a city of Indonesia in the headline. Replaces
  ra_mediacloud_reads (per building city and hazard).
- ra_mediacloud_daily, ra_mediacloud_stories: emptied, so every hazard is read again across the
  514 regencies and cities (services/ra/mediacloud.py).

Revision ID: b9f3a7d1e5c8
Revises: a8e2f6c0d4b7
Create Date: 2026-11-24 21:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b9f3a7d1e5c8"
down_revision = "a8e2f6c0d4b7"
branch_labels = None
depends_on = None

HAZARD_READS, OLD_READS = "ra_mediacloud_hazard_reads", "ra_mediacloud_reads"
DAILY, STORIES = "ra_mediacloud_daily", "ra_mediacloud_stories"


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _empty(tables):
    for name in (DAILY, STORIES):
        if name in tables:
            op.execute(sa.table(name).delete())


def upgrade():
    tables = _tables()
    if HAZARD_READS not in tables:
        op.create_table(
            HAZARD_READS,
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("held_from", sa.Date(), nullable=True),
            sa.Column("read_until", sa.Date(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("stories", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("tagged", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error", sa.Text(), nullable=True),
        )
    if OLD_READS in tables:
        op.drop_table(OLD_READS)
    _empty(tables)


def downgrade():
    tables = _tables()
    if OLD_READS not in tables:
        op.create_table(
            OLD_READS,
            sa.Column("city_key", sa.String(120), primary_key=True),
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("city", sa.String(120), nullable=False),
            sa.Column("held_from", sa.Date(), nullable=True),
            sa.Column("read_until", sa.Date(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
    if HAZARD_READS in tables:
        op.drop_table(HAZARD_READS)
    _empty(tables)
