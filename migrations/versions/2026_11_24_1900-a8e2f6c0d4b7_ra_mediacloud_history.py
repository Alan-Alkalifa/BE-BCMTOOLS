"""Media Cloud's news archive as the history of the incident hazards

- ra_mediacloud_reads, ra_mediacloud_daily, ra_mediacloud_stories: per city and incident hazard,
  how far Media Cloud was searched (from 2016), the stories per day whose headline names the
  hazard and the city, and the latest stories (services/ra/mediacloud.py).
- ra_settings: mediacloud_enabled (on), mediacloud_every_days (1), mediacloud_collections
  (null: every source, Indonesian language), and the last run and its errors.

Revision ID: a8e2f6c0d4b7
Revises: f6c0d4e8a2b5
Create Date: 2026-11-24 19:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a8e2f6c0d4b7"
down_revision = "f6c0d4e8a2b5"
branch_labels = None
depends_on = None

READS, DAILY, STORIES = "ra_mediacloud_reads", "ra_mediacloud_daily", "ra_mediacloud_stories"
SETTINGS = "ra_settings"
SETTINGS_COLUMNS = (
    ("mediacloud_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("mediacloud_every_days", sa.Integer(), {"nullable": False, "server_default": "1"}),
    ("mediacloud_collections", sa.JSON(), {"nullable": True}),
    ("mediacloud_history_at", sa.DateTime(), {"nullable": True}),
    ("mediacloud_history_error", sa.Text(), {"nullable": True}),
)
INDEX = "ix_ra_mediacloud_stories_published_on"


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade():
    tables = set(_inspector().get_table_names())
    if READS not in tables:
        op.create_table(
            READS,
            sa.Column("city_key", sa.String(120), primary_key=True),
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("city", sa.String(120), nullable=False),
            sa.Column("held_from", sa.Date(), nullable=True),
            sa.Column("read_until", sa.Date(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
    if DAILY not in tables:
        op.create_table(
            DAILY,
            sa.Column("city_key", sa.String(120), primary_key=True),
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("count", sa.Integer(), nullable=False),
        )
    if STORIES not in tables:
        op.create_table(
            STORIES,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("city_key", sa.String(120), nullable=False),
            sa.Column("hazard_code", sa.String(8), nullable=False),
            sa.Column("url", sa.String(1000), nullable=False),
            sa.Column("url_hash", sa.String(40), nullable=False),
            sa.Column("title", sa.String(500), nullable=True),
            sa.Column("media_name", sa.String(255), nullable=True),
            sa.Column("published_on", sa.Date(), nullable=False),
            sa.UniqueConstraint(
                "city_key", "hazard_code", "url_hash", name="uq_ra_mediacloud_stories_url"
            ),
        )
    if INDEX not in {index["name"] for index in _inspector().get_indexes(STORIES)}:
        op.create_index(INDEX, STORIES, ["published_on"])
    if SETTINGS in tables:
        have = {column["name"] for column in _inspector().get_columns(SETTINGS)}
        for name, kind, options in SETTINGS_COLUMNS:
            if name not in have:
                op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    tables = set(_inspector().get_table_names())
    if SETTINGS in tables:
        have = {column["name"] for column in _inspector().get_columns(SETTINGS)}
        for name, _kind, _options in reversed(SETTINGS_COLUMNS):
            if name in have:
                op.drop_column(SETTINGS, name)
    for table in (STORIES, DAILY, READS):
        if table in tables:
            op.drop_table(table)
