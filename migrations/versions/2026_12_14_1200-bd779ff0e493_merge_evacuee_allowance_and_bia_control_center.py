"""merge the evacuee allowance head and the BIA BCM Control Center head

f6b8d0e2a4c7 (DEV/LIGAT: ra_locations.evacuee_allowance NOT NULL, default 0) and b6d8f0a2c4e9
(DEV-BCMTOOLS: the BIA BCM Control Center) touch different tables, so this merge joins them into
a single Alembic head.

Revision ID: bd779ff0e493
Revises: f6b8d0e2a4c7, b6d8f0a2c4e9
Create Date: 2026-12-14 12:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "bd779ff0e493"
down_revision = ("f6b8d0e2a4c7", "b6d8f0a2c4e9")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
