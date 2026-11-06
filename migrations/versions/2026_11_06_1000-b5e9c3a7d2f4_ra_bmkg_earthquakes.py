"""BMKG earthquakes: ra_earthquakes, the BMKG settings, and the incident declared from one

- ra_earthquakes: the earthquakes from BMKG's open data (data.bmkg.go.id/gempabumi) that are
  relevant (magnitude 5.0 or more, or felt), merged from the autogempa, gempaterkini and
  gempadirasakan feeds by their UTC time and epicentre; with when BCM was emailed about one.
- ra_settings: bmkg_enabled, bmkg_min_magnitude (5.0), bmkg_alert_radius_km (100), and the
  last poll's time and error.
- ra_crisis_events.earthquake_id: the earthquake an incident was declared from.

Revision ID: b5e9c3a7d2f4
Revises: a7c2e5d9f1b3
Create Date: 2026-11-06 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b5e9c3a7d2f4"
down_revision = "a7c2e5d9f1b3"
branch_labels = None
depends_on = None

QUAKES = "ra_earthquakes"
SETTINGS = "ra_settings"
EVENTS = "ra_crisis_events"
EVENT_FK = "fk_ra_crisis_events_earthquake_id"
EVENT_INDEX = "ix_ra_crisis_events_earthquake_id"
SETTINGS_COLUMNS = (
    ("bmkg_enabled", lambda: sa.Column(
        "bmkg_enabled", sa.Boolean(), nullable=False, server_default="1")),
    ("bmkg_min_magnitude", lambda: sa.Column(
        "bmkg_min_magnitude", sa.Numeric(3, 1), nullable=False, server_default="5.0")),
    ("bmkg_alert_radius_km", lambda: sa.Column(
        "bmkg_alert_radius_km", sa.Integer(), nullable=False, server_default="100")),
    ("bmkg_polled_at", lambda: sa.Column("bmkg_polled_at", sa.DateTime(), nullable=True)),
    ("bmkg_poll_error", lambda: sa.Column("bmkg_poll_error", sa.Text(), nullable=True)),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade():
    if QUAKES not in _tables():
        op.create_table(
            QUAKES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("source_key", sa.String(64), nullable=False),
            sa.Column("occurred_at", sa.DateTime(), nullable=False),
            sa.Column("magnitude", sa.Numeric(3, 1), nullable=False),
            sa.Column("depth_km", sa.Integer(), nullable=True),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("region", sa.String(500), nullable=True),
            sa.Column("tsunami", sa.String(255), nullable=True),
            sa.Column("felt", sa.Text(), nullable=True),
            sa.Column("is_felt", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("shakemap", sa.String(64), nullable=True),
            sa.Column("feeds", sa.JSON(), nullable=False),
            sa.Column("raw", sa.JSON(), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("alerted_at", sa.DateTime(), nullable=True),
            sa.Column("alert_sent", sa.Boolean(), nullable=True),
            sa.Column("alerted_location_ids", sa.JSON(), nullable=True),
            sa.UniqueConstraint("source_key", name="uq_ra_earthquakes_source_key"),
        )
        op.create_index("ix_ra_earthquakes_occurred_at", QUAKES, ["occurred_at"])

    if SETTINGS in _tables():
        existing = _columns(SETTINGS)
        for name, column in SETTINGS_COLUMNS:
            if name not in existing:
                op.add_column(SETTINGS, column())

    if EVENTS in _tables() and "earthquake_id" not in _columns(EVENTS):
        op.add_column(EVENTS, sa.Column("earthquake_id", sa.Integer(), nullable=True))
        op.create_index(EVENT_INDEX, EVENTS, ["earthquake_id"])
        if op.get_bind().dialect.name != "sqlite":
            op.create_foreign_key(
                EVENT_FK, EVENTS, QUAKES, ["earthquake_id"], ["id"], ondelete="SET NULL"
            )


def downgrade():
    if EVENTS in _tables() and "earthquake_id" in _columns(EVENTS):
        inspector = _inspector()
        if any(fk["name"] == EVENT_FK for fk in inspector.get_foreign_keys(EVENTS)):
            op.drop_constraint(EVENT_FK, EVENTS, type_="foreignkey")
        if any(index["name"] == EVENT_INDEX for index in inspector.get_indexes(EVENTS)):
            op.drop_index(EVENT_INDEX, table_name=EVENTS)
        op.drop_column(EVENTS, "earthquake_id")

    if SETTINGS in _tables():
        existing = _columns(SETTINGS)
        for name, _column in reversed(SETTINGS_COLUMNS):
            if name in existing:
                op.drop_column(SETTINGS, name)

    if QUAKES in _tables():
        op.drop_table(QUAKES)
