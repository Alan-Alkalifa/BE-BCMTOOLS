"""Store organization management fields for the BIA master."""

import sqlalchemy as sa
from alembic import op

revision = "c9e4a7b3f102"
down_revision = "b6a2f7e4c901"
branch_labels = None
depends_on = None

TABLE = "bianca_organization_units"


def _capacity_route(before, after):
    sql = sa.text(
        "UPDATE menus SET route=:after WHERE code='masterdata.capacity' AND route=:before"
    )
    prefix = "/admin/bianca-config?tab=lists&list="
    op.execute(sql.bindparams(before=prefix + before, after=prefix + after))


def upgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("code", sa.String(64)))
        batch.add_column(sa.Column("description", sa.Text()))
        batch.add_column(sa.Column("owner_id", sa.Integer()))
        batch.add_column(
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.add_column(
            sa.Column("hr_overlay", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.create_foreign_key(
            "fk_bianca_org_owner", "users", ["owner_id"], ["id"], ondelete="SET NULL"
        )
    _capacity_route("percentages", "capacity")


def downgrade():
    _capacity_route("capacity", "percentages")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint("fk_bianca_org_owner", type_="foreignkey")
        for column in ("hr_overlay", "is_active", "owner_id", "description", "code"):
            batch.drop_column(column)
