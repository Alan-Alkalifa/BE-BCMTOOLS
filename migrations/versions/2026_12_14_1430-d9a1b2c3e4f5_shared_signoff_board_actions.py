"""Add reminder, escalation, and on-behalf columns to bianca_shared_signoffs

Revision ID: d9a1b2c3e4f5
Revises: c864190cee38
Create Date: 2026-12-14 14:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "d9a1b2c3e4f5"
down_revision = "c864190cee38"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("bianca_shared_signoffs", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("reminders_sent", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("last_reminded_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("escalated_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("on_behalf_by_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_bianca_shared_signoffs_on_behalf_by_id",
            "users",
            ["on_behalf_by_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade():
    with op.batch_alter_table("bianca_shared_signoffs", schema=None) as batch_op:
        batch_op.drop_constraint("fk_bianca_shared_signoffs_on_behalf_by_id", type_="foreignkey")
        batch_op.drop_column("on_behalf_by_id")
        batch_op.drop_column("escalated_at")
        batch_op.drop_column("last_reminded_at")
        batch_op.drop_column("reminders_sent")
