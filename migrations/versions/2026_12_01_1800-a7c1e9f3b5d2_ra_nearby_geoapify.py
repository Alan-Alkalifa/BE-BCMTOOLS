"""RA nearby places from Geoapify: longer contact references and the cache's source

- ra_location_contacts.osm_ref grows from 32 to 255 characters: a place without an
  OpenStreetMap element is known by Geoapify's id, which is long.
- ra_nearby_cache.source: who gave the places ("geoapify" or "overpass"; empty for rows kept
  before this, which came from Overpass).

Revision ID: a7c1e9f3b5d2
Revises: f9b3d5a7c1e4
Create Date: 2026-12-01 18:00:00

MySQL commits DDL immediately, so each step checks what is already there. The downgrade drops
the source and shortens the reference again: a reference too long for 32 characters is removed
first (the contact keeps its name, phone and address).
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c1e9f3b5d2"
down_revision = "f9b3d5a7c1e4"
branch_labels = None
depends_on = None

CONTACTS = "ra_location_contacts"
CACHE = "ra_nearby_cache"
LONG, SHORT = 255, 32


def _columns(table: str) -> dict:
    return {column["name"]: column for column in sa.inspect(op.get_bind()).get_columns(table)}


def _resize(length: int) -> None:
    current = _columns(CONTACTS)["osm_ref"]["type"]
    if getattr(current, "length", None) == length:
        return
    # Batch mode: SQLite can't alter a column in place; MySQL gets a plain ALTER.
    with op.batch_alter_table(CONTACTS) as batch:
        batch.alter_column(
            "osm_ref", existing_type=current, type_=sa.String(length), existing_nullable=True
        )


def upgrade():
    _resize(LONG)
    if "source" not in _columns(CACHE):
        op.add_column(CACHE, sa.Column("source", sa.String(16), nullable=True))


def downgrade():
    if "source" in _columns(CACHE):
        op.drop_column(CACHE, "source")
    contacts = sa.table(CONTACTS, sa.column("osm_ref", sa.String))
    op.execute(
        contacts.update().where(sa.func.length(contacts.c.osm_ref) > SHORT).values(osm_ref=None)
    )
    _resize(SHORT)
