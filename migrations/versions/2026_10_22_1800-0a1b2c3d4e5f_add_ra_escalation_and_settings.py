"""RA: escalation tracking on signoffs and RA settings table

Revision ID: 0a1b2c3d4e5f
Revises: e3a7c1d9b5f2
Create Date: 2026-10-22 18:00:00.000000

Add reminders_sent and escalated_at columns to ra_signoffs for escalation tracking.
Create ra_settings table for reminder/escalation configuration (like SCCA).
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0a1b2c3d4e5f"
down_revision = "e3a7c1d9b5f2"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def upgrade():
    # Add reminders_sent and escalated_at to ra_signoffs
    existing_signoffs = _columns("ra_signoffs")
    if "reminders_sent" not in existing_signoffs:
        op.add_column(
            "ra_signoffs",
            sa.Column("reminders_sent", sa.Integer(), nullable=False, server_default="0"),
        )
    if "escalated_at" not in existing_signoffs:
        op.add_column("ra_signoffs", sa.Column("escalated_at", sa.DateTime(), nullable=True))

    # Create ra_settings table (like scca_settings)
    if "ra_settings" not in _tables():
        op.create_table(
            "ra_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("reminders_enabled", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("reminder_after_days", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("reminder_every_days", sa.Integer(), nullable=False, server_default="2"),
            sa.Column("escalate_after_days", sa.Integer(), nullable=False, server_default="7"),
            # JSON columns without DEFAULT (MySQL limitation), default inserted in backfill
            sa.Column("extra_escalation_emails", sa.JSON(), nullable=False),
        )
        # Insert default settings row
        op.execute("INSERT INTO ra_settings (id, extra_escalation_emails) VALUES (1, '[]')")


def downgrade():
    # Drop ra_settings table
    if "ra_settings" in _tables():
        op.drop_table("ra_settings")

    # Drop columns from ra_signoffs (MySQL needs FKs dropped first)
    existing_signoffs = _columns("ra_signoffs")
    for fk in _inspector().get_foreign_keys("ra_signoffs"):
        if (
            "reminders_sent" in fk["constrained_columns"]
            or "escalated_at" in fk["constrained_columns"]
        ):
            if fk.get("name"):
                op.drop_constraint(fk["name"], "ra_signoffs", type_="foreignkey")
    if "reminders_sent" in existing_signoffs:
        op.drop_column("ra_signoffs", "reminders_sent")
    if "escalated_at" in existing_signoffs:
        op.drop_column("ra_signoffs", "escalated_at")
