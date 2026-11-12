"""merge the SCCA migration (DEV-BCMTOOLS) with the RA building approver and HO-/BR- IDs (DEV/LIGAT)

Revision ID: c9e4a7f2b5d1
Revises: f7a3d5c9e2b1, b7d2f9c4e1a8
Create Date: 2026-11-12 10:00:00.000000

DEV-BCMTOOLS adds SCCA's standard RPO and the SCCA migration runs; DEV/LIGAT adds the building
approver card text and renames building IDs to HO-/BR-. Nothing to reconcile: a database on
either head upgrades through here.
"""

# revision identifiers, used by Alembic.
revision = "c9e4a7f2b5d1"
down_revision = ("f7a3d5c9e2b1", "b7d2f9c4e1a8")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
