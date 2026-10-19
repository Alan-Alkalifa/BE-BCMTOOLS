"""add scca reference, reason and renewal due date

Revision ID: a4c8e2b91d10
Revises: 7c2f5a1d9b30
Create Date: 2026-10-18 14:20:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "a4c8e2b91d10"
down_revision = "7c2f5a1d9b30"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("scca_assessments", sa.Column("ref_no", sa.String(length=20), nullable=True))
    op.add_column("scca_assessments", sa.Column("application_code", sa.String(length=64), nullable=True))
    op.add_column("scca_assessments", sa.Column("assessment_reason", sa.String(length=20), nullable=True))
    op.add_column("scca_assessments", sa.Column("due_date", sa.Date(), nullable=True))
    op.create_index("ix_scca_assessments_ref_no", "scca_assessments", ["ref_no"], unique=True)
    op.create_index("ix_scca_assessments_application_code", "scca_assessments", ["application_code"])


def downgrade():
    op.drop_index("ix_scca_assessments_application_code", table_name="scca_assessments")
    op.drop_index("ix_scca_assessments_ref_no", table_name="scca_assessments")
    op.drop_column("scca_assessments", "due_date")
    op.drop_column("scca_assessments", "assessment_reason")
    op.drop_column("scca_assessments", "application_code")
    op.drop_column("scca_assessments", "ref_no")
