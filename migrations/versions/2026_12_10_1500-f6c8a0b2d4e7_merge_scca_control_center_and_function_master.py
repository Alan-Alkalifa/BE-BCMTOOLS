"""merge the SCCA control center head and the master business function head

b1d3f5a7c9e2 (DEV-BCMTOOLS: the SCCA control center) and e5b7d9f1a3c6 (the master business
function tables, bianca_functions.lookup_master_id and its permissions) touch different tables,
so their order doesn't matter: this only joins them into one head again.

Revision ID: f6c8a0b2d4e7
Revises: b1d3f5a7c9e2, e5b7d9f1a3c6
Create Date: 2026-12-10 15:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "f6c8a0b2d4e7"
down_revision = ("b1d3f5a7c9e2", "e5b7d9f1a3c6")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
