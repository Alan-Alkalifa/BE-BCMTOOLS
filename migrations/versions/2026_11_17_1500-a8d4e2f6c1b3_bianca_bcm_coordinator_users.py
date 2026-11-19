"""BIANCA: the BCM Coordinator and Alternate picked from the user directory

- bianca_assessments.bcm_coordinator_id / bcm_alternate_id: the user picked as BCM Coordinator
  and as Alternate. Their name, NIK, phone and email come from that user (the copies on the BIA
  are kept up to date when it is saved); only what the user directory lacks is typed. Empty for
  a BIA typed before, or uploaded with someone who isn't a user.

Revision ID: a8d4e2f6c1b3
Revises: f2a9c6b3d8e1
Create Date: 2026-11-17 15:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a8d4e2f6c1b3"
down_revision = "f2a9c6b3d8e1"
branch_labels = None
depends_on = None

TABLE = "bianca_assessments"
COLUMNS = ("bcm_coordinator_id", "bcm_alternate_id")


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _foreign_keys() -> set[str]:
    return {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(TABLE) if fk["name"]}


def upgrade() -> None:
    present = _columns()
    for column in COLUMNS:
        if column not in present:
            op.add_column(TABLE, sa.Column(column, sa.Integer(), nullable=True))
            op.create_index(f"ix_{TABLE}_{column}", TABLE, [column])
    keys = _foreign_keys()
    for column in COLUMNS:
        name = f"fk_{TABLE}_{column}"
        if name not in keys and op.get_bind().dialect.name != "sqlite":
            op.create_foreign_key(name, TABLE, "users", [column], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    keys = _foreign_keys()
    present = _columns()
    for column in COLUMNS:
        name = f"fk_{TABLE}_{column}"
        if name in keys and op.get_bind().dialect.name != "sqlite":
            op.drop_constraint(name, TABLE, type_="foreignkey")
        if column in present:
            op.drop_index(f"ix_{TABLE}_{column}", table_name=TABLE)
            op.drop_column(TABLE, column)
