"""merge the RA assessment windows and the BIANCA titles / SCCA windows heads

f6b8d0a2c4e7 (from DEV-BCMTOOLS) and a5c7e9b1d3f6 (RA assessment windows) touch different
tables, so their order doesn't matter: this only joins them into one head again.

Revision ID: b9d1f3a5c7e0
Revises: f6b8d0a2c4e7, a5c7e9b1d3f6
Create Date: 2026-12-03 19:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "b9d1f3a5c7e0"
down_revision = ("f6b8d0a2c4e7", "a5c7e9b1d3f6")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
