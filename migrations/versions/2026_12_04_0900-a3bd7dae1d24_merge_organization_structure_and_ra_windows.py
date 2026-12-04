"""merge the organization effective structure and the RA windows heads

d2a6c8e0f4b1 (organization effective structure, DEV/EMIR) and b9d1f3a5c7e0 (from
DEV-BCMTOOLS: RA assessment windows, BIANCA titles, SCCA windows) touch different tables, so
their order doesn't matter: this only joins them into one head again.

Revision ID: a3bd7dae1d24
Revises: d2a6c8e0f4b1, b9d1f3a5c7e0
Create Date: 2026-12-04 09:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "a3bd7dae1d24"
down_revision = ("d2a6c8e0f4b1", "b9d1f3a5c7e0")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
