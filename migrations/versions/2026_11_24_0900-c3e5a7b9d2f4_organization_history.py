"""Master data > Organization structure: change history and detected changes
- bianca_organization_changes: every recorded change of a unit's path (previous and current
  Directorate / Sub Directorate / Group), by hand or confirmed from an HR import.
- bianca_organization_detected: the changes an HR import found, waiting for an administrator to
  confirm, correct or dismiss them.

Revision ID: c3e5a7b9d2f4
Revises: f1d7b3a9c5e2
Create Date: 2026-11-24 09:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c3e5a7b9d2f4"
down_revision = "f1d7b3a9c5e2"
branch_labels = None
depends_on = None


def _paths():
    return [
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        *[
            sa.Column(name, sa.String(255), nullable=False, server_default="")
            for name in (
                "prev_directorate",
                "prev_sub_directorate",
                "prev_org_group",
                "directorate",
                "sub_directorate",
                "org_group",
            )
        ],
    ]


def _user(name):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"))


def upgrade():
    inspect = sa.inspect(op.get_bind())
    if not inspect.has_table("bianca_organization_changes"):
        op.create_table(
            "bianca_organization_changes",
            sa.Column("id", sa.Integer(), primary_key=True),
            *_paths(),
            sa.Column("effective_date", sa.Date(), nullable=False, index=True),
            sa.Column("reference", sa.String(255)),
            sa.Column("note", sa.Text()),
            sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
            _user("recorded_by_id"),
            sa.Column("recorded_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    if not inspect.has_table("bianca_organization_detected"):
        op.create_table(
            "bianca_organization_detected",
            sa.Column("id", sa.Integer(), primary_key=True),
            *_paths(),
            sa.Column("people_moved", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("people_total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("import_file", sa.String(255)),
            sa.Column("detected_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column(
                "status", sa.String(16), nullable=False, server_default="pending", index=True
            ),
            _user("resolved_by_id"),
            sa.Column("resolved_at", sa.DateTime()),
            sa.Column(
                "change_id",
                sa.Integer(),
                sa.ForeignKey("bianca_organization_changes.id", ondelete="SET NULL"),
            ),
        )


def downgrade():
    op.drop_table("bianca_organization_detected")
    op.drop_table("bianca_organization_changes")
