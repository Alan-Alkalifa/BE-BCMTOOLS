"""GDELT's disaster news on the building map and as history for the hazard page

- ra_gdelt_points: places news articles put on GDELT's map for a disaster theme (GKG GeoJSON
  v1), one row per article, hazard and place, kept 7 days (services/ra/gdelt.py).
- ra_gdelt_reads, ra_gdelt_daily, ra_gdelt_articles: per city and hazard, when GDELT's DOC 2.0
  API was last searched, the daily article counts and the latest articles (Indonesian sources).
- ra_settings: gdelt_enabled (on), gdelt_radius_km (10.0), gdelt_every_days (1), gdelt_themes and
  gdelt_keywords (null: the defaults), and the read times and errors.

Revision ID: b1c5e9a3d7f2
Revises: a4e7c2f9b6d1
Create Date: 2026-11-23 12:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b1c5e9a3d7f2"
down_revision = "a4e7c2f9b6d1"
branch_labels = None
depends_on = None

POINTS, READS, DAILY, ARTICLES = (
    "ra_gdelt_points",
    "ra_gdelt_reads",
    "ra_gdelt_daily",
    "ra_gdelt_articles",
)
SETTINGS = "ra_settings"
INDEXES = (
    (POINTS, "ix_ra_gdelt_points_hazard_code", ["hazard_code"]),
    (POINTS, "ix_ra_gdelt_points_published_at", ["published_at"]),
    (ARTICLES, "ix_ra_gdelt_articles_seen_at", ["seen_at"]),
)
SETTINGS_COLUMNS = (
    ("gdelt_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("gdelt_radius_km", sa.Numeric(5, 1), {"nullable": False, "server_default": "10.0"}),
    ("gdelt_every_days", sa.Integer(), {"nullable": False, "server_default": "1"}),
    ("gdelt_themes", sa.JSON(), {"nullable": True}),
    ("gdelt_keywords", sa.JSON(), {"nullable": True}),
    ("gdelt_polled_at", sa.DateTime(), {"nullable": True}),
    ("gdelt_tried_at", sa.DateTime(), {"nullable": True}),
    ("gdelt_poll_error", sa.Text(), {"nullable": True}),
    ("gdelt_history_at", sa.DateTime(), {"nullable": True}),
    ("gdelt_history_error", sa.Text(), {"nullable": True}),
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
    if POINTS not in tables:
        op.create_table(
            POINTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("url", sa.String(1000), nullable=False),
            sa.Column("url_hash", sa.String(40), nullable=False),
            sa.Column("hazard_code", sa.String(8), nullable=False),
            sa.Column("theme", sa.String(120), nullable=False),
            sa.Column("name", sa.String(255), nullable=True),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("domain", sa.String(255), nullable=True),
            sa.Column("language", sa.String(16), nullable=True),
            sa.Column("tone", sa.Numeric(6, 2), nullable=True),
            sa.Column("published_at", sa.DateTime(), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "url_hash", "hazard_code", "latitude", "longitude",
                name="uq_ra_gdelt_points_article",
            ),
        )  # fmt: skip
    if READS not in tables:
        op.create_table(
            READS,
            sa.Column("city_key", sa.String(120), primary_key=True),
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("city", sa.String(120), nullable=False),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("held_from", sa.Date(), nullable=True),
        )
    if DAILY not in tables:
        op.create_table(
            DAILY,
            sa.Column("city_key", sa.String(120), primary_key=True),
            sa.Column("hazard_code", sa.String(8), primary_key=True),
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("count", sa.Integer(), nullable=False),
        )
    if ARTICLES not in tables:
        op.create_table(
            ARTICLES,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("city_key", sa.String(120), nullable=False),
            sa.Column("hazard_code", sa.String(8), nullable=False),
            sa.Column("url", sa.String(1000), nullable=False),
            sa.Column("url_hash", sa.String(40), nullable=False),
            sa.Column("title", sa.String(500), nullable=True),
            sa.Column("domain", sa.String(255), nullable=True),
            sa.Column("language", sa.String(64), nullable=True),
            sa.Column("seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "city_key", "hazard_code", "url_hash", name="uq_ra_gdelt_articles_url"
            ),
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
    tables = _tables()
    if SETTINGS in tables:
        have = _columns(SETTINGS)
        for name, _kind, _options in reversed(SETTINGS_COLUMNS):
            if name in have:
                op.drop_column(SETTINGS, name)
    for table in (ARTICLES, DAILY, READS, POINTS):
        if table in tables:
            op.drop_table(table)
