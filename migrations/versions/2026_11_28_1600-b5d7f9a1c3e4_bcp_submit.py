"""BCP > Manage: Submit

- `bcp_plans.signoff_users`: the signer the coordinator picks per sign-off step while a draft.
- `bcp_plans.pending_step`: the step whose turn it is while in approval.
- `bcp_signoffs`: the sign-off steps of a submitted BCP, snapshot at Submit (the approval module
  records the decisions).

Revision ID: b5d7f9a1c3e4
Revises: a3d5f7b9c1e2
Create Date: 2026-11-28 16:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b5d7f9a1c3e4"
down_revision = "a3d5f7b9c1e2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bcp_plans", sa.Column("signoff_users", sa.JSON()))
    op.add_column("bcp_plans", sa.Column("pending_step", sa.String(40)))
    op.create_table(
        "bcp_signoffs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("bcp_plans.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("step_code", sa.String(40), nullable=False),
        sa.Column("step_group", sa.String(16), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("signer_mode", sa.String(16), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("name", sa.String(255)),
        sa.Column("position", sa.String(255)),
        sa.Column("required", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16)),
        sa.Column("pending_since", sa.DateTime()),
        sa.Column("decided_at", sa.DateTime()),
        sa.Column("note", sa.Text()),
    )


def downgrade():
    op.drop_table("bcp_signoffs")
    op.drop_column("bcp_plans", "pending_step")
    op.drop_column("bcp_plans", "signoff_users")
