"""WHO's outbreak news and OpenAQ's air quality, to suggest two hazards' Historical of occurrence

- ra_outbreak_news: WHO Disease Outbreak News items about the country (who.int), read daily by
  `flask ra run-reminders` (services/ra/outbreaks.py). They count for the epidemic hazard (H11).
- ra_air_quality: per building, PM2.5 at the nearest OpenAQ station (api.openaq.org), the days
  above the threshold counting for the air quality hazard (H10) (services/ra/air_quality.py).
- ra_settings: who_enabled, who_hazard (H11), who_synced_at, who_tried_at, who_error,
  openaq_enabled, openaq_hazard (H10), openaq_threshold (55.4), openaq_every_days (7),
  openaq_tried_at and openaq_error.

Revision ID: a7d2e9c4b6f1
Revises: f3a9c5e7b1d2
Create Date: 2026-11-17 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a7d2e9c4b6f1"
down_revision = "f3a9c5e7b1d2"
branch_labels = None
depends_on = None

NEWS = "ra_outbreak_news"
AIR = "ra_air_quality"
SETTINGS = "ra_settings"
INDEXES = (
    (NEWS, "ix_ra_outbreak_news_occurred_on", ["occurred_on"]),
    (AIR, "ix_ra_air_quality_read_at", ["read_at"]),
)
SETTINGS_COLUMNS = (
    ("who_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("who_hazard", sa.String(8), {"nullable": False, "server_default": "H11"}),
    ("who_synced_at", sa.DateTime(), {"nullable": True}),
    ("who_tried_at", sa.DateTime(), {"nullable": True}),
    ("who_error", sa.Text(), {"nullable": True}),
    ("openaq_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("openaq_hazard", sa.String(8), {"nullable": False, "server_default": "H10"}),
    ("openaq_threshold", sa.Numeric(6, 1), {"nullable": False, "server_default": "55.4"}),
    ("openaq_every_days", sa.Integer(), {"nullable": False, "server_default": "7"}),
    ("openaq_tried_at", sa.DateTime(), {"nullable": True}),
    ("openaq_error", sa.Text(), {"nullable": True}),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def upgrade():
    tables = _tables()
    if NEWS not in tables:
        op.create_table(
            NEWS,
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column("don_id", sa.String(32), nullable=True),
            sa.Column("title", sa.String(500), nullable=False),
            sa.Column("occurred_on", sa.Date(), nullable=False),
            sa.Column("published_at", sa.DateTime(), nullable=True),
            sa.Column("synced_at", sa.DateTime(), nullable=False),
        )
    if AIR not in tables:
        op.create_table(
            AIR,
            sa.Column(
                "location_id",
                sa.Integer(),
                sa.ForeignKey("ra_locations.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("station_id", sa.Integer(), nullable=True),
            sa.Column("station_name", sa.String(255), nullable=True),
            sa.Column("sensor_id", sa.Integer(), nullable=True),
            sa.Column("distance_m", sa.Integer(), nullable=True),
            sa.Column("threshold", sa.Numeric(6, 1), nullable=True),
            sa.Column("days", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("unhealthy_days", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("first_on", sa.Date(), nullable=True),
            sa.Column("last_on", sa.Date(), nullable=True),
            sa.Column("worst_value", sa.Numeric(7, 1), nullable=True),
            sa.Column("worst_on", sa.Date(), nullable=True),
            sa.Column("latest_value", sa.Numeric(7, 1), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
    for table, name, columns in INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)
    if SETTINGS in _tables():
        have = _columns(SETTINGS)
        for name, kind, options in SETTINGS_COLUMNS:
            if name not in have:
                op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    if SETTINGS in _tables():
        have = _columns(SETTINGS)
        for name, _kind, _options in reversed(SETTINGS_COLUMNS):
            if name in have:
                op.drop_column(SETTINGS, name)
    for table in (AIR, NEWS):
        if table in _tables():
            op.drop_table(table)
