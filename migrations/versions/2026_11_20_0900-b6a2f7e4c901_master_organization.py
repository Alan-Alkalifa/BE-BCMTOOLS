"""Add organization master and convert the standard Master data page into a menu group."""

import sqlalchemy as sa
from alembic import op

revision = "b6a2f7e4c901"
down_revision = "a1e6c3d8f2b7"
branch_labels = None
depends_on = None

TABLE = "bianca_organization_units"


def upgrade():
    # MySQL commits the table creation before the menu update.
    if not sa.inspect(op.get_bind()).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("directorate", sa.String(255), nullable=False),
            sa.Column("sub_directorate", sa.String(255), nullable=False),
            sa.Column("org_group", sa.String(255), nullable=False),
            sa.UniqueConstraint("directorate", "sub_directorate", "org_group",
                                name="uq_bianca_organization_path"),
        )
    op.execute("UPDATE menus SET route=NULL, permission_id=NULL "
               "WHERE code='admin.masterdata' AND route='/masterdata'")


def downgrade():
    op.execute("DELETE FROM menus WHERE parent_id IN "
               "(SELECT id FROM (SELECT id FROM menus WHERE code='admin.masterdata') AS parents) "
               "AND code IN ('masterdata.overview','masterdata.structure','masterdata.building',"
               "'masterdata.apps','masterdata.config','masterdata.expected','masterdata.frequency',"
               "'masterdata.guides','masterdata.alternate','masterdata.risk','masterdata.usage',"
               "'masterdata.capacity')")
    op.execute("UPDATE menus SET route='/masterdata', permission_id="
               "(SELECT id FROM permissions WHERE code='masterdata.access') "
               "WHERE code='admin.masterdata' AND route IS NULL")
    op.drop_table(TABLE)
