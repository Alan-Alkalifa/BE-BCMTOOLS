"""merge the RA BCM Control Center head and the BIA windows / organization sources head

d4f6a8c0e2b5 (DEV/LIGAT: RA BCM Control Center, ra_job_runs, its permissions and menus) and
c8d9e0f1a2b3 (DEV-BCMTOOLS: the merge of BIA assessment windows and organization sources) touch
different tables, so this merge joins them into a single Alembic head.

Revision ID: e5a7c9d1f3b6
Revises: d4f6a8c0e2b5, c8d9e0f1a2b3
Create Date: 2026-12-11 16:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "e5a7c9d1f3b6"
down_revision = ("d4f6a8c0e2b5", "c8d9e0f1a2b3")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
