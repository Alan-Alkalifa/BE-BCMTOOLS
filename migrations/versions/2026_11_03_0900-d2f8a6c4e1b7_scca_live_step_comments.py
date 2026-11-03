"""SCCA: Comments on every tab as a live per-step setting.

Revision ID: d2f8a6c4e1b7
Revises: b9d4e2a7c1f3
Create Date: 2026-11-03 09:00

`scca_step_signers.comments_all_tabs` (NULL = follow the SCCA's configuration version) takes
each step's value from the active version, so the switch on SCCA configuration > Sign-off steps
reaches every SCCA in approval at once.
"""

import sqlalchemy as sa
from alembic import op

revision = "d2f8a6c4e1b7"
down_revision = "b9d4e2a7c1f3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("scca_step_signers", sa.Column("comments_all_tabs", sa.Boolean(), nullable=True))
    bind = op.get_bind()
    steps = bind.execute(
        sa.text(
            "SELECT s.code, s.comments_all_tabs FROM scca_signoff_steps s"
            " JOIN scca_formula_versions v ON v.id = s.formula_version_id"
            " WHERE v.status = 'active'"
        )
    ).all()
    existing = {
        row[0] for row in bind.execute(sa.text("SELECT step_code FROM scca_step_signers")).all()
    }
    for code, flag in steps:
        if code in existing:
            bind.execute(
                sa.text("UPDATE scca_step_signers SET comments_all_tabs = :f WHERE step_code = :c"),
                {"f": bool(flag), "c": code},
            )
        else:
            bind.execute(
                sa.text(
                    "INSERT INTO scca_step_signers (step_code, comments_all_tabs) VALUES (:c, :f)"
                ),
                {"f": bool(flag), "c": code},
            )


def downgrade():
    op.drop_column("scca_step_signers", "comments_all_tabs")
