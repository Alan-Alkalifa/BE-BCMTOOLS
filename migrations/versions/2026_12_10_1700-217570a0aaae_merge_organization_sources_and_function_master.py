"""merge the organization source data head and the SCCA / business function head

299153cca4ac (DEV/EMIR: directory and HR data, the unit check) and f6c8a0b2d4e7
(DEV-BCMTOOLS: the SCCA control center and the master business function) touch different
tables, so their order doesn't matter: this only joins them into one head again.

Revision ID: 217570a0aaae
Revises: 299153cca4ac, f6c8a0b2d4e7
Create Date: 2026-12-10 17:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "217570a0aaae"
down_revision = ("299153cca4ac", "f6c8a0b2d4e7")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
