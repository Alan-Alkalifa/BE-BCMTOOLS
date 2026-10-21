"""add ra branch: kind on formula versions and locations, branch region

Revision ID: 8e41c7a2d5f9
Revises: 1c22a03d930d
Create Date: 2026-10-20 03:00:00.000000

RA Branch (the Cabang workbook) shares the RA tables. Formula versions and locations get a
`kind` (head_office or branch; existing rows are head_office) and branches a region. Location
names are unique per kind instead of overall.

MySQL commits DDL immediately, so every step checks what is already there and the migration can
be run again after a failed run.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '8e41c7a2d5f9'
down_revision = '1c22a03d930d'
branch_labels = None
depends_on = None

KIND_UNIQUE = "uq_ra_locations_kind_name"
KIND_INDEX = "ix_ra_locations_kind"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _unique_constraints(table: str) -> dict[str, list[str]]:
    inspector = sa.inspect(op.get_bind())
    return {u["name"]: u["column_names"] for u in inspector.get_unique_constraints(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _kind_column():
    return sa.Column(
        "kind", sa.String(length=16), nullable=False, server_default="head_office"
    )


def upgrade():
    if "kind" not in _columns("ra_formula_versions"):
        op.add_column("ra_formula_versions", _kind_column())

    columns = _columns("ra_locations")
    if "kind" not in columns:
        op.add_column("ra_locations", _kind_column())
    if "region" not in columns:
        op.add_column("ra_locations", sa.Column("region", sa.String(length=255), nullable=True))
    if KIND_INDEX not in _indexes("ra_locations"):
        op.create_index(KIND_INDEX, "ra_locations", ["kind"], unique=False)

    uniques = _unique_constraints("ra_locations")
    for name, column_names in uniques.items():
        if column_names == ["name"]:
            op.drop_constraint(name, "ra_locations", type_="unique")
    if KIND_UNIQUE not in uniques:
        op.create_unique_constraint(KIND_UNIQUE, "ra_locations", ["kind", "name"])


def downgrade():
    # Branch data is removed: the head office tables had no room for it.
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM ra_locations WHERE kind <> 'head_office'"))

    uniques = _unique_constraints("ra_locations")
    if KIND_UNIQUE in uniques:
        op.drop_constraint(KIND_UNIQUE, "ra_locations", type_="unique")
    if not any(columns == ["name"] for columns in uniques.values()):
        op.create_unique_constraint("name", "ra_locations", ["name"])
    if KIND_INDEX in _indexes("ra_locations"):
        op.drop_index(KIND_INDEX, table_name="ra_locations")

    columns = _columns("ra_locations")
    if "region" in columns:
        op.drop_column("ra_locations", "region")
    if "kind" in columns:
        op.drop_column("ra_locations", "kind")
    if "kind" in _columns("ra_formula_versions"):
        op.drop_column("ra_formula_versions", "kind")
