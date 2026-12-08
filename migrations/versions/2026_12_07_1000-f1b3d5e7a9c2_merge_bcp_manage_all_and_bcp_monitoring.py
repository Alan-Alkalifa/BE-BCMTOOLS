"""merge the BCP manage-all and the BCP monitoring heads

e8a0c2d4f6b7 (bcp.manage_all, DEV/EMIR) and e3a5c7e9b1d3 (from DEV-BCMTOOLS: BCP Monitoring
for every BCP user) touch different rows (a new permission and its grants; the BCP Monitoring
menu's permission), so their order doesn't matter: this only joins them into one head again.

Revision ID: f1b3d5e7a9c2
Revises: e8a0c2d4f6b7, e3a5c7e9b1d3
Create Date: 2026-12-07 10:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "f1b3d5e7a9c2"
down_revision = ("e8a0c2d4f6b7", "e3a5c7e9b1d3")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
