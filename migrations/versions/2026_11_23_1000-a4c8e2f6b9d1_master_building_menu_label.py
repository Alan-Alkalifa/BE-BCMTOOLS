"""Rename the Master data > Building menu to Master building (matches the page's breadcrumb).

`flask rbac sync` only adds missing menus, so the label of an existing row changes here.
Only the default label is renamed; a label an admin changed is kept.

Revision ID: a4c8e2f6b9d1
Revises: 5a08e6158f70
Create Date: 2026-11-23 10:00:00
"""

from alembic import op

revision = "a4c8e2f6b9d1"
down_revision = "5a08e6158f70"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "UPDATE menus SET label='Master building' "
        "WHERE code='masterdata.building' AND label='Building'"
    )


def downgrade():
    op.execute(
        "UPDATE menus SET label='Building' "
        "WHERE code='masterdata.building' AND label='Master building'"
    )
