"""BCP > Manage: the per-BCP options of a workaround condition (D70)

- `bcp_plans.condition_options`: {condition_code: {"priority_unit": bool}}, e.g. Kondisi 5 for a
  unit that runs one of the 4 priority transactions (template ver.23: it refers to the Bankwide
  BCP for Cyber Attack).

Revision ID: c7e9a1b3d5f6
Revises: b5d7f9a1c3e4
Create Date: 2026-11-29 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c7e9a1b3d5f6"
down_revision = "b5d7f9a1c3e4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bcp_plans", sa.Column("condition_options", sa.JSON()))


def downgrade():
    op.drop_column("bcp_plans", "condition_options")
