"""RA: the location incident team (LIC and LICOM) are BCM Tools users

Revision ID: e3a7c1d9b5f2
Revises: 7b2e4d9a1c63
Create Date: 2026-10-22 15:00:00.000000

The LIC and the LICOM are picked from the user directory (`lic_user_id`, `licom_user_id`); their
names are still stored, as before, for the reports. The *Prepared by* signer follows the LIC and
the *Reviewed by* signer follows the LICOM. Existing assessments keep their typed names and
signers; a user is set the next time someone picks one.

MySQL commits DDL immediately, so every step checks what is already there.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "e3a7c1d9b5f2"
down_revision = "7b2e4d9a1c63"
branch_labels = None
depends_on = None

TABLE = "ra_assessments"
COLUMNS = ("lic_user_id", "licom_user_id")


def _inspector():
    return sa.inspect(op.get_bind())


def _columns() -> set[str]:
    return {column["name"] for column in _inspector().get_columns(TABLE)}


def upgrade():
    existing = _columns()
    for name in COLUMNS:
        if name not in existing:
            op.add_column(
                TABLE, sa.Column(name, sa.Integer(), sa.ForeignKey("users.id"), nullable=True)
            )


def downgrade():
    # MySQL won't drop a column whose foreign key still exists: drop the key first.
    for fk in _inspector().get_foreign_keys(TABLE):
        if set(fk["constrained_columns"]) & set(COLUMNS) and fk.get("name"):
            op.drop_constraint(fk["name"], TABLE, type_="foreignkey")
    existing = _columns()
    for name in COLUMNS:
        if name in existing:
            op.drop_column(TABLE, name)
