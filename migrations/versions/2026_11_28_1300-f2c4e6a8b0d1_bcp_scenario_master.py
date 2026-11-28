"""Master data > BCP scenario and procedure

- `bcp_scenarios` and `bcp_procedures`: the scenarios of each BCP workaround condition and their
  standard procedures (procedure, form, PIC), edited live. The master fills itself on its first
  read from the active BCP configuration (services/bcp/scenario_master.py), so no seed here.
- The permissions (masterdata.bcp_scenario.*) and the menu are added by `flask rbac sync`.

Revision ID: f2c4e6a8b0d1
Revises: e1b3c5d7f9a2
Create Date: 2026-11-28 13:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f2c4e6a8b0d1"
down_revision = "e1b3c5d7f9a2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bcp_scenarios",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("condition_code", sa.String(40), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "bcp_procedures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "scenario_id",
            sa.Integer(),
            sa.ForeignKey("bcp_scenarios.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("procedure", sa.Text(), nullable=False),
        sa.Column("form", sa.Text()),
        sa.Column("pic", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("scenario_id", "code", name="uq_bcp_procedures_code"),
    )


def downgrade():
    op.drop_table("bcp_procedures")
    op.drop_table("bcp_scenarios")
