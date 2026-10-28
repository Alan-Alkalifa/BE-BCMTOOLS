"""merge the application master (DEV-BCMTOOLS) with RA configuration and buildings (DEV/LIGAT)

Revision ID: f1c6a8e3d2b7
Revises: d9e4a7c2b1f5, e3b7c1a9d4f2
Create Date: 2026-10-26 15:00:00.000000

Both lines grew from d5a3c9e1f7b4. The application master adds its own tables and an
Administration menu; RA configuration changes RA tables and menus. Nothing to reconcile: a
database on either head upgrades through this point.
"""

# revision identifiers, used by Alembic.
revision = "f1c6a8e3d2b7"
down_revision = ("d9e4a7c2b1f5", "e3b7c1a9d4f2")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
