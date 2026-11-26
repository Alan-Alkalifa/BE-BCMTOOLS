"""NASA FIRMS fire hotspots, GDACS disaster alerts, and GDELT news kept by their title

- ra_firms_hotspots: fire hotspots over Indonesia, kept 7 days for the building map
  (services/ra/firms.py).
- ra_firms_reads, ra_firms_daily: per building, how far FIRMS has been read and the hotspots within
  the radius per day, for the hazard page's history.
- ra_gdacs_events: GDACS alerts over Indonesia, kept for good (services/ra/gdacs.py).
- ra_gdelt_points: title and title_ok. A news place shows on the map only when its article's title
  names the hazard (null: not checked yet, so the places already kept are checked again).
- ra_settings: firms_* (on, 5.0 km, H09, default sources, nominal confidence, every day) and
  gdacs_* (on, 100.0 km, default hazards), with the read times and errors.

Revision ID: d3e7a1b5c9f2
Revises: c2d6f0a4b8e1
Create Date: 2026-11-24 12:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d3e7a1b5c9f2"
down_revision = "c2d6f0a4b8e1"
branch_labels = None
depends_on = None

HOTSPOTS, READS, DAILY, EVENTS = (
    "ra_firms_hotspots",
    "ra_firms_reads",
    "ra_firms_daily",
    "ra_gdacs_events",
)
POINTS = "ra_gdelt_points"
SETTINGS = "ra_settings"
INDEXES = (
    (HOTSPOTS, "ix_ra_firms_hotspots_acquired_at", ["acquired_at"]),
    (EVENTS, "ix_ra_gdacs_events_from_at", ["from_at"]),
    (EVENTS, "ix_ra_gdacs_events_to_at", ["to_at"]),
)
POINT_COLUMNS = (
    ("title", sa.String(500), {"nullable": True}),
    ("title_ok", sa.Boolean(), {"nullable": True}),
)
POINT_INDEX = "ix_ra_gdelt_points_title_ok"
SETTINGS_COLUMNS = (
    ("firms_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("firms_radius_km", sa.Numeric(5, 1), {"nullable": False, "server_default": "5.0"}),
    ("firms_hazard", sa.String(8), {"nullable": False, "server_default": "H09"}),
    ("firms_sources", sa.JSON(), {"nullable": True}),
    ("firms_confidence", sa.String(8), {"nullable": False, "server_default": "nominal"}),
    ("firms_every_days", sa.Integer(), {"nullable": False, "server_default": "1"}),
    ("firms_polled_at", sa.DateTime(), {"nullable": True}),
    ("firms_tried_at", sa.DateTime(), {"nullable": True}),
    ("firms_poll_error", sa.Text(), {"nullable": True}),
    ("firms_history_at", sa.DateTime(), {"nullable": True}),
    ("firms_history_error", sa.Text(), {"nullable": True}),
    ("gdacs_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("gdacs_radius_km", sa.Numeric(5, 1), {"nullable": False, "server_default": "100.0"}),
    ("gdacs_hazards", sa.JSON(), {"nullable": True}),
    ("gdacs_polled_at", sa.DateTime(), {"nullable": True}),
    ("gdacs_tried_at", sa.DateTime(), {"nullable": True}),
    ("gdacs_poll_error", sa.Text(), {"nullable": True}),
    ("gdacs_held_from", sa.Date(), {"nullable": True}),
    ("gdacs_history_at", sa.DateTime(), {"nullable": True}),
    ("gdacs_history_error", sa.Text(), {"nullable": True}),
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
    if HOTSPOTS not in tables:
        op.create_table(
            HOTSPOTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("latitude", sa.Numeric(8, 5), nullable=False),
            sa.Column("longitude", sa.Numeric(8, 5), nullable=False),
            sa.Column("acquired_at", sa.DateTime(), nullable=False),
            sa.Column("confidence", sa.String(8), nullable=False),
            sa.Column("frp", sa.Numeric(8, 2), nullable=True),
            sa.Column("brightness", sa.Numeric(6, 2), nullable=True),
            sa.Column("satellite", sa.String(16), nullable=True),
            sa.Column("daynight", sa.String(1), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "source", "latitude", "longitude", "acquired_at",
                name="uq_ra_firms_hotspots_pixel",
            ),
        )  # fmt: skip
    if READS not in tables:
        op.create_table(
            READS,
            sa.Column(
                "location_id",
                sa.Integer(),
                sa.ForeignKey("ra_locations.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("held_from", sa.Date(), nullable=True),
            sa.Column("read_until", sa.Date(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
    if DAILY not in tables:
        op.create_table(
            DAILY,
            sa.Column(
                "location_id",
                sa.Integer(),
                sa.ForeignKey("ra_locations.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("count", sa.Integer(), nullable=False),
            sa.Column("max_frp", sa.Numeric(8, 2), nullable=True),
        )
    if EVENTS not in tables:
        op.create_table(
            EVENTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("event_type", sa.String(4), nullable=False),
            sa.Column("event_id", sa.Integer(), nullable=False),
            sa.Column("episode_id", sa.Integer(), nullable=True),
            sa.Column("name", sa.String(255), nullable=True),
            sa.Column("description", sa.String(500), nullable=True),
            sa.Column("alert_level", sa.String(8), nullable=False),
            sa.Column("alert_score", sa.Numeric(6, 2), nullable=True),
            sa.Column("severity", sa.String(255), nullable=True),
            sa.Column("country", sa.String(255), nullable=True),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("from_at", sa.DateTime(), nullable=False),
            sa.Column("to_at", sa.DateTime(), nullable=False),
            sa.Column("is_current", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("report_url", sa.String(500), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("event_type", "event_id", name="uq_ra_gdacs_events_event"),
        )
    for table, name, columns in INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)
    if POINTS in _tables():
        have = _columns(POINTS)
        for name, kind, options in POINT_COLUMNS:
            if name not in have:
                op.add_column(POINTS, sa.Column(name, kind, **options))
        if POINT_INDEX not in _indexes(POINTS):
            op.create_index(POINT_INDEX, POINTS, ["title_ok"])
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
    if POINTS in tables:
        if POINT_INDEX in _indexes(POINTS):
            op.drop_index(POINT_INDEX, table_name=POINTS)
        have = _columns(POINTS)
        for name, _kind, _options in reversed(POINT_COLUMNS):
            if name in have:
                op.drop_column(POINTS, name)
    for table in (EVENTS, DAILY, READS, HOTSPOTS):
        if table in tables:
            op.drop_table(table)
