"""BCM operational role assignments for BIA."""

import sqlalchemy as sa
from alembic import op

revision = "b8f319c4a672"
down_revision = "c6e2a9f4b7d3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bianca_bcm_role_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("description", sa.String(500)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("role", "user_id", name="uq_bianca_bcm_role_user"),
    )


def downgrade():
    op.drop_table("bianca_bcm_role_assignments")
