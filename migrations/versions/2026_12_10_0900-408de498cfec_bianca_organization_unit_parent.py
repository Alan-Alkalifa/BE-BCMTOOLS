"""BIANCA: each organization unit points at the unit one level up (D98, 10 Dec 2026)

`bianca_organization_units.parent_id`: the Sub Directorate of a Group, the Directorate of a Sub
Directorate, none for a Directorate. Units are to be known by ID and parent, so a rename keeps
the links of the business functions and reports to it. The three name columns stay: BIA, BCP,
RA and the users still store the path as text. Existing rows get their parent from their path.

Revision ID: 408de498cfec
Revises: d8f0b2c4e6a1
Create Date: 2026-12-10 09:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "408de498cfec"
down_revision = "d8f0b2c4e6a1"
branch_labels = None
depends_on = None

UNITS = "bianca_organization_units"
FK = "fk_bianca_organization_units_parent_id"
INDEX = "ix_bianca_organization_units_parent_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns() -> set[str]:
    return {column["name"] for column in _inspector().get_columns(UNITS)}


def _indexes() -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(UNITS)}


def _foreign_keys() -> set[str]:
    return {key["name"] for key in _inspector().get_foreign_keys(UNITS) if key.get("name")}


def _link_parents() -> None:
    """Point every row without a parent at the row one level up, found by its path."""
    bind = op.get_bind()
    units = sa.table(
        UNITS,
        sa.column("id", sa.Integer),
        sa.column("directorate", sa.String),
        sa.column("sub_directorate", sa.String),
        sa.column("org_group", sa.String),
        sa.column("parent_id", sa.Integer),
    )
    rows = bind.execute(
        sa.select(
            units.c.id,
            units.c.directorate,
            units.c.sub_directorate,
            units.c.org_group,
            units.c.parent_id,
        )
    ).all()
    by_path = {(row[1] or "", row[2] or "", row[3] or ""): row[0] for row in rows}
    for unit_id, directorate, sub_directorate, org_group, parent_id in rows:
        if parent_id is not None:
            continue
        if org_group and sub_directorate:
            above = (directorate or "", sub_directorate, "")
        elif sub_directorate:
            above = (directorate or "", "", "")
        else:
            continue
        found = by_path.get(above)
        if found is not None:
            bind.execute(units.update().where(units.c.id == unit_id).values(parent_id=found))


def upgrade() -> None:
    if "parent_id" not in _columns():
        op.add_column(UNITS, sa.Column("parent_id", sa.Integer(), nullable=True))
    if INDEX not in _indexes():
        op.create_index(INDEX, UNITS, ["parent_id"], unique=False)
    if FK not in _foreign_keys():
        with op.batch_alter_table(UNITS) as batch:
            batch.create_foreign_key(FK, UNITS, ["parent_id"], ["id"], ondelete="SET NULL")
    _link_parents()


def downgrade() -> None:
    if FK in _foreign_keys():
        with op.batch_alter_table(UNITS) as batch:
            batch.drop_constraint(FK, type_="foreignkey")
    if INDEX in _indexes():
        op.drop_index(INDEX, table_name=UNITS)
    if "parent_id" in _columns():
        op.drop_column(UNITS, "parent_id")
