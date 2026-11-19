"""BMKG weather warnings published twice show once

BMKG sometimes publishes the same warning (same event, headline, start and end) under another
CAP identifier, so the building map listed it twice.

- ra_weather_warnings.aliases (JSON): the other identifiers merged into the row.
- The copies already kept are merged into the first one seen: its polygons gain the copies' ones
  (those not there yet), it keeps the longer description, the places inside any of them and the
  copies' identifiers as aliases, and the copies are deleted.

Revision ID: b9e1d5a3c7f4
Revises: f7c3a9e5b2d8
Create Date: 2026-11-19 13:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there. Downgrade drops the
column, the merged copies don't come back (the next poll reads any still in BMKG's feed).
"""

import json
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "b9e1d5a3c7f4"
down_revision = "f7c3a9e5b2d8"
branch_labels = None
depends_on = None

TABLE = "ra_weather_warnings"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns() -> set[str]:
    return {column["name"] for column in _inspector().get_columns(TABLE)}


def _json(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _merge_copies() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            f"SELECT id, event, headline, description, effective_at, expires_at, polygons, "  # noqa: S608
            f"location_ids, affects_places, aliases FROM {TABLE} "
            "ORDER BY first_seen_at, id"
        )
    ).mappings()
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (row["event"], row["headline"], str(row["effective_at"]), str(row["expires_at"]))
        groups.setdefault(key, []).append(dict(row))
    table = sa.table(
        TABLE,
        sa.column("id", sa.String),
        sa.column("description", sa.Text),
        sa.column("polygons", sa.JSON),
        sa.column("location_ids", sa.JSON),
        sa.column("affects_places", sa.Boolean),
        sa.column("aliases", sa.JSON),
        sa.column("min_lat", sa.Numeric(9, 6)),
        sa.column("max_lat", sa.Numeric(9, 6)),
        sa.column("min_lon", sa.Numeric(9, 6)),
        sa.column("max_lon", sa.Numeric(9, 6)),
    )
    for group in groups.values():
        if len(group) < 2:
            continue
        kept, copies = group[0], group[1:]
        polygons = list(_json(kept["polygons"]) or [])
        places = list(_json(kept["location_ids"]) or [])
        aliases = set(_json(kept["aliases"]) or [])
        description = kept["description"] or ""
        for copy in copies:
            for polygon in _json(copy["polygons"]) or []:
                if polygon not in polygons:
                    polygons.append(polygon)
            for place in _json(copy["location_ids"]) or []:
                if place not in places:
                    places.append(place)
            aliases |= {copy["id"], *(_json(copy["aliases"]) or [])}
            if len(copy["description"] or "") > len(description):
                description = copy["description"] or ""
        lats = [point[0] for polygon in polygons for point in polygon]
        lons = [point[1] for polygon in polygons for point in polygon]
        bind.execute(
            table.update()
            .where(table.c.id == kept["id"])
            .values(
                description=description or None,
                polygons=polygons,
                location_ids=places,
                affects_places=bool(places),
                aliases=sorted(aliases),
                min_lat=Decimal(str(min(lats))),
                max_lat=Decimal(str(max(lats))),
                min_lon=Decimal(str(min(lons))),
                max_lon=Decimal(str(max(lons))),
            )
        )
        bind.execute(table.delete().where(table.c.id.in_([copy["id"] for copy in copies])))


def upgrade():
    if TABLE not in _inspector().get_table_names():
        return
    if "aliases" not in _columns():
        op.add_column(TABLE, sa.Column("aliases", sa.JSON(), nullable=True))
    _merge_copies()


def downgrade():
    if TABLE in _inspector().get_table_names() and "aliases" in _columns():
        op.drop_column(TABLE, "aliases")
