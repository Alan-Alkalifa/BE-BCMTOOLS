"""merge the BCP manage-all head and the DEV-BCMTOOLS head

f1b3d5e7a9c2 (DEV/EMIR: bcp.manage_all joined with BCP Monitoring) and c7e9a1b3d5f8
(DEV-BCMTOOLS: the SCCA planned go-live drop joined with BCP monitoring for users) touch
different tables and rows, so their order doesn't matter: this only joins them into one head
again.

Revision ID: 83fb2861e39c
Revises: f1b3d5e7a9c2, c7e9a1b3d5f8
Create Date: 2026-12-08 15:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "83fb2861e39c"
down_revision = ("f1b3d5e7a9c2", "c7e9a1b3d5f8")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
