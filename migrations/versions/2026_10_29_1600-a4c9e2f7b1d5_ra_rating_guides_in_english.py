"""RA rating guides and mitigation examples in English

The rating guidance of every configuration version (the workbooks' Lampiran tables:
historical occurrence, probability and the four impacts) and the mitigation examples of
"How to fill in the questionnaire" are translated to English (migrations/data/ra_guides_en.json).
A text BCM already changed in RA configuration is kept. Ratings, their labels (Rare … Almost
certain, Insignificant … Critical) and the example areas don't change.

Revision ID: a4c9e2f7b1d5
Revises: f8b2d6e4a9c3
Create Date: 2026-10-29 16:00:00.000000
"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "a4c9e2f7b1d5"
down_revision = "f8b2d6e4a9c3"
branch_labels = None
depends_on = None

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "ra_guides_en.json").read_text("utf-8")
)
GUIDES = (
    "UPDATE ra_rating_guides SET guidance = :after"
    " WHERE scale = :scale AND rating = :rating AND guidance = :before"
)
EXAMPLES = (
    "UPDATE ra_mitigation_examples SET example = :after"
    " WHERE sort_order = :sort_order AND area = :area AND example = :before"
)


def _apply(forward: bool) -> None:
    conn = op.get_bind()
    tables = sa.inspect(conn).get_table_names()
    if "ra_rating_guides" in tables:
        for scale, ratings in DATA["guides"].items():
            for rating, (indonesian, english) in ratings.items():
                before, after = (indonesian, english) if forward else (english, indonesian)
                conn.execute(
                    sa.text(GUIDES),
                    {"scale": scale, "rating": int(rating), "before": before, "after": after},
                )
    if "ra_mitigation_examples" in tables:
        for sort_order, (area, indonesian, english) in DATA["examples"].items():
            before, after = (indonesian, english) if forward else (english, indonesian)
            conn.execute(
                sa.text(EXAMPLES),
                {"sort_order": int(sort_order), "area": area, "before": before, "after": after},
            )


def upgrade():
    _apply(forward=True)


def downgrade():
    _apply(forward=False)
