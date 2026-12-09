"""merge the SCCA planned go-live drop and the DEV-BCMTOOLS head

a1c3e5f7b9d2 (SCCA: drop scca_assessments.planned_go_live) and 6faff7290aed (DEV-BCMTOOLS:
BCP monitoring for users and RA Media Cloud wait) touch different tables, so their order
doesn't matter: this only joins them into one head again.

Revision ID: c7e9a1b3d5f8
Revises: a1c3e5f7b9d2, 6faff7290aed
Create Date: 2026-12-08 13:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "c7e9a1b3d5f8"
down_revision = ("a1c3e5f7b9d2", "6faff7290aed")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
