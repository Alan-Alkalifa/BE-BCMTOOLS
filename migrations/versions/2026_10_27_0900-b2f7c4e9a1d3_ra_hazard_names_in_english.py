"""RA hazard groups and hazards in English

Every configuration version's hazard group names and Type of Hazard (short and full names) from
the workbooks are translated to English (migrations/data/ra_hazards_en.json). A name BCM already
changed in RA configuration is kept. Codes (H01-H33) don't change, so assessments, incidents
and the guidebook are unaffected.

Revision ID: b2f7c4e9a1d3
Revises: e8b1d6a3f9c2
Create Date: 2026-10-27 09:00:00.000000
"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "b2f7c4e9a1d3"
down_revision = "e8b1d6a3f9c2"
branch_labels = None
depends_on = None

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "ra_hazards_en.json").read_text("utf-8")
)
CATEGORIES = (
    "UPDATE ra_hazard_categories SET name = :after WHERE code = :code AND name = :before"
)
HAZARDS = (
    "UPDATE ra_hazards SET {column} = :after WHERE code = :code AND {column} = :before"
    " AND formula_version_id IN (SELECT id FROM ra_formula_versions WHERE kind LIKE :kind)"
)


def _apply(forward: bool) -> None:
    conn = op.get_bind()
    if "ra_hazards" not in sa.inspect(conn).get_table_names():
        return

    def pair(values):
        return values if forward else list(reversed(values))

    for code, values in DATA["categories"].items():
        before, after = pair(values)
        conn.execute(sa.text(CATEGORIES), {"code": code, "before": before, "after": after})
    for code, names in DATA["hazards"].items():
        before, after = pair(names["name"])
        conn.execute(
            sa.text(HAZARDS.format(column="name")),
            {"code": code, "before": before, "after": after, "kind": "%"},
        )
        for kind, values in names["short_name"].items():
            before, after = pair(values)
            conn.execute(
                sa.text(HAZARDS.format(column="short_name")),
                {"code": code, "before": before, "after": after, "kind": kind},
            )


def upgrade():
    _apply(forward=True)


def downgrade():
    _apply(forward=False)
