"""merge the RA branch (DEV/LIGAT) with local sign-in, admin and SCCA workflow (DEV-BCMTOOLS)

Revision ID: 5a1e9c3b7d20
Revises: 4e8a1c6d2f57, c4f81b6e2d07
Create Date: 2026-10-21 11:00:00.000000

Both lines grew from a4c8e2b91d10 and touch different tables, so nothing to reconcile: a
database on either head upgrades through this point.
"""

# revision identifiers, used by Alembic.
revision = "5a1e9c3b7d20"
down_revision = ("4e8a1c6d2f57", "c4f81b6e2d07")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
