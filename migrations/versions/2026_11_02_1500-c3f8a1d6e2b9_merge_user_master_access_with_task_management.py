"""merge the user master access scope (DEV-BCMTOOLS) with Task Management (DEV/LIGAT)

Revision ID: c3f8a1d6e2b9
Revises: e8b4d2f6a9c1, b9d4e2a7c1f3
Create Date: 2026-11-02 15:00:00.000000

Both lines grew from c7e1f9a3b5d2. The user master gets HR fields and SCCA access scope rules.
Task Management adds RA approval reminders and the Task Management menu. Nothing to
reconcile: a database on either head upgrades through this point.
"""

# revision identifiers, used by Alembic.
revision = "c3f8a1d6e2b9"
down_revision = ("e8b4d2f6a9c1", "b9d4e2a7c1f3")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
