"""merge the emergency places head and the BIA organization structure history head

a7c9e1f3b5d7 (the emergency places tables and RA settings columns) and c4e6a8b0d2f5
(DEV-BCMTOOLS: the BIA organization structure history) touch different tables, so their order
doesn't matter: this only joins them into one head again.

Revision ID: d8f0b2c4e6a1
Revises: a7c9e1f3b5d7, c4e6a8b0d2f5
Create Date: 2026-12-09 11:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "d8f0b2c4e6a1"
down_revision = ("a7c9e1f3b5d7", "c4e6a8b0d2f5")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
