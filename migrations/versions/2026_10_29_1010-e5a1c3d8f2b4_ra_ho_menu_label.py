"""The RA (head office) menu group is "RA HO"

Beside "RA Branch", as the pages and breadcrumbs say. A label an admin chose themselves is kept.

Revision ID: e5a1c3d8f2b4
Revises: d2f7b9c4e6a1
Create Date: 2026-10-29 10:10:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e5a1c3d8f2b4"
down_revision = "d2f7b9c4e6a1"
branch_labels = None
depends_on = None

CODE = "ra"
BEFORE = "RA"
AFTER = "RA HO"


def _has_menus() -> bool:
    return "menus" in sa.inspect(op.get_bind()).get_table_names()


def upgrade():
    if not _has_menus():
        return
    op.get_bind().execute(
        sa.text("UPDATE menus SET label = :after WHERE code = :c AND label = :before"),
        {"c": CODE, "after": AFTER, "before": BEFORE},
    )


def downgrade():
    if not _has_menus():
        return
    op.get_bind().execute(
        sa.text("UPDATE menus SET label = :before WHERE code = :c AND label = :after"),
        {"c": CODE, "before": BEFORE, "after": AFTER},
    )
