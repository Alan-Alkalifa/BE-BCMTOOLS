"""The menu group of the buildings, the building map, crises and the guidebook is "Location"

Home > Location > Buildings, as the breadcrumbs say. The group was called Locations (and,
briefly, Buildings); a label an admin chose themselves is kept.

Revision ID: d9e4a7c2b1f5
Revises: b4d8e2f6a1c3
Create Date: 2026-10-26 14:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "d9e4a7c2b1f5"
down_revision = "b4d8e2f6a1c3"
branch_labels = None
depends_on = None

CODE = "locations"
BEFORE = ("Locations", "Buildings")
AFTER = "Location"


def _has_menus() -> bool:
    return "menus" in sa.inspect(op.get_bind()).get_table_names()


def upgrade():
    if not _has_menus():
        return
    op.get_bind().execute(
        sa.text("UPDATE menus SET label = :after WHERE code = :c AND label IN (:a, :b)"),
        {"c": CODE, "after": AFTER, "a": BEFORE[0], "b": BEFORE[1]},
    )


def downgrade():
    if not _has_menus():
        return
    op.get_bind().execute(
        sa.text("UPDATE menus SET label = :before WHERE code = :c AND label = :after"),
        {"c": CODE, "before": BEFORE[0], "after": AFTER},
    )
