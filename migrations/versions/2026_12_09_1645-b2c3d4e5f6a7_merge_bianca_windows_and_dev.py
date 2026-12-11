"""merge the BIA assessment windows head and the DEV-BCMTOOLS head

a1b2c3d4e5f6 (BIA assessment windows and window exceptions) and d8f0b2c4e6a1
(DEV-BCMTOOLS: emergency places and BIA organization structure history) touch
different tables, so this only joins them into one Alembic head again.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6, d8f0b2c4e6a1
Create Date: 2026-12-09 16:45:00.000000

"""

# revision identifiers, used by Alembic.
revision = "b2c3d4e5f6a7"
down_revision = ("a1b2c3d4e5f6", "d8f0b2c4e6a1")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
