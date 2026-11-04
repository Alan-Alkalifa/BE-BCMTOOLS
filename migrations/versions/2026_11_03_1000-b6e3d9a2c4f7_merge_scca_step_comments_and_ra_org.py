"""merge SCCA live step comments (DEV-BCMTOOLS) with the RA location organization (DEV/LIGAT)

Revision ID: b6e3d9a2c4f7
Revises: d2f8a6c4e1b7, a7d2e9c4b1f8
Create Date: 2026-11-03 10:00:00.000000

Both lines grew from b9d4e2a7c1f3. DEV-BCMTOOLS makes SCCA's "comments on every tab" a live
setting of a sign-off step; DEV/LIGAT adds the RA access scope and a location's Group and
Organization level. Nothing to reconcile: a database on either head upgrades through here.
"""

# revision identifiers, used by Alembic.
revision = "b6e3d9a2c4f7"
down_revision = ("d2f8a6c4e1b7", "a7d2e9c4b1f8")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
