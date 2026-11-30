"""BCP > Manage: the template ver.23 tabs (Rencana 5, D76)

- `bcp_plans.locations` (Bab 3), `escalation` (Lampiran 5), `proposal` (Proposal for Approval).
- `bcp_functions`: the recovery priority (Bab 5.1), minimum staff and skills (Lampiran 14), and
  the BIA's staff required.
- `bcp_people` (Lampiran 1-4), `bcp_contacts` (6, 7, 13), `bcp_readiness_items` (11, 12) and
  `bcp_history` (Histori dokumen).

Revision ID: e1a3c5b7d9f2
Revises: d9f1b3c5e7a8
Create Date: 2026-11-29 12:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e1a3c5b7d9f2"
down_revision = "d9f1b3c5e7a8"
branch_labels = None
depends_on = None


def _plan_fk():
    return sa.Column(
        "plan_id",
        sa.Integer(),
        sa.ForeignKey("bcp_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def upgrade():
    for column in ("locations", "escalation", "proposal"):
        op.add_column("bcp_plans", sa.Column(column, sa.JSON()))
    for column in ("recovery_priority", "recovery_order", "min_staff", "staff_required"):
        op.add_column("bcp_functions", sa.Column(column, sa.Integer()))
    op.add_column("bcp_functions", sa.Column("recovery_unit", sa.String(255)))
    op.add_column("bcp_functions", sa.Column("skills", sa.Text()))
    op.add_column("bcp_functions", sa.Column("staff_note", sa.Text()))
    op.create_table(
        "bcp_people",
        sa.Column("id", sa.Integer(), primary_key=True),
        _plan_fk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("team", sa.String(16), nullable=False),
        sa.Column("crisis_role", sa.String(40)),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("position", sa.String(255)),
        sa.Column("phone_mobile", sa.String(255)),
        sa.Column("phone_office", sa.String(255)),
    )
    op.create_table(
        "bcp_contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        _plan_fk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("organization", sa.String(255)),
        sa.Column("service", sa.String(255)),
        sa.Column("phone_mobile", sa.String(255)),
        sa.Column("phone_office", sa.String(255)),
        sa.Column("fax", sa.String(255)),
        sa.Column("email", sa.String(255)),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
    )
    op.create_table(
        "bcp_readiness_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        _plan_fk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("category", sa.String(40)),
        sa.Column("item", sa.String(255), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("quantity", sa.String(255)),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
    )
    op.create_table(
        "bcp_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        _plan_fk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("version_label", sa.String(255), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("changed_sections", sa.Text(), nullable=False),
        sa.Column("revised_by", sa.String(255), nullable=False),
    )


def downgrade():
    for table in ("bcp_history", "bcp_readiness_items", "bcp_contacts", "bcp_people"):
        op.drop_table(table)
    for column in ("staff_note", "skills", "recovery_unit", "staff_required", "min_staff"):
        op.drop_column("bcp_functions", column)
    op.drop_column("bcp_functions", "recovery_order")
    op.drop_column("bcp_functions", "recovery_priority")
    for column in ("proposal", "escalation", "locations"):
        op.drop_column("bcp_plans", column)
