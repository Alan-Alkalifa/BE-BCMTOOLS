"""Turn on the BIANCA > Approval menu now that Approval is present

An earlier branch left a `bianca.approval` menu row switched off (`is_active = 0`), and
`flask rbac sync` only adds missing menus, so it stayed hidden. New databases get it from the
sync; this turns the existing row on.

Revision ID: a1e6c3d8f2b7
Revises: f4c9b2e7a1d5
Create Date: 2026-11-19 14:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "a1e6c3d8f2b7"
down_revision = "f4c9b2e7a1d5"
branch_labels = None
depends_on = None


def upgrade():
    if "menus" not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.get_bind().execute(
        sa.text(
            "UPDATE menus SET is_active=1, route='/bianca/approval' WHERE code='bianca.approval'"
        )
    )


def downgrade():
    if "menus" not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.get_bind().execute(sa.text("UPDATE menus SET is_active=0 WHERE code='bianca.approval'"))
