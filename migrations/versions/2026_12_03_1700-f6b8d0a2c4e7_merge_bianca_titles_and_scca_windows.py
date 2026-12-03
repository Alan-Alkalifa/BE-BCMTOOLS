"""merge the BIANCA sign-off titles in English and the SCCA assessment windows heads

Both start from d2f4a6c8e0b1 and touch different tables (bianca_config_versions; the SCCA
windows), so their order doesn't matter: this only joins them into one head again.

Revision ID: f6b8d0a2c4e7
Revises: e4a6c8f0b2d3, e4a6c8e0f2b5
Create Date: 2026-12-03 17:00:00.000000

"""


# revision identifiers, used by Alembic.
revision = "f6b8d0a2c4e7"
down_revision = ("e4a6c8f0b2d3", "e4a6c8e0f2b5")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
