"""merge the evacuee allowance head and the organization sources head

e2b4d6f8a0c3 (DEV/LIGAT: ra_locations.evacuee_allowance) and 217570a0aaae (DEV-BCMTOOLS: the
organization source data, the SCCA control center and the master business function) touch
different tables, so their order doesn't matter: this only joins them into one head again.

Revision ID: b7ef19206c5d
Revises: e2b4d6f8a0c3, 217570a0aaae
Create Date: 2026-12-11 09:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "b7ef19206c5d"
down_revision = ("e2b4d6f8a0c3", "217570a0aaae")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
