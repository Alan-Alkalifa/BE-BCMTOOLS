"""SCCA: DR Decision Tree (Standard H.03.P.02.01 08.2026, Lampiran 8-10)

- scca_formula_versions.dr_config: DR settings, DR type catalogue and system characteristics of
  a version. Every existing version gets the defaults of the standard.
- scca_assessments: the two DR questions (alternate business process, business acceptance)
  with their notes and the stored decision. Existing SCCAs keep them empty: a final SCCA from
  before the DR decision shows "Not assessed".

Revision ID: a9d3c7e5f2b4
Revises: a7d2e9c4b6f1, b4c7e2a9d1f6
Create Date: 2026-11-17 15:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a9d3c7e5f2b4"
down_revision = ("a7d2e9c4b6f1", "b4c7e2a9d1f6")
branch_labels = None
depends_on = None

VERSIONS = "scca_formula_versions"
ASSESSMENTS = "scca_assessments"
NEW_COLUMNS = (
    ("dr_alt_process", sa.Boolean()),
    ("dr_alt_process_note", sa.Text()),
    ("dr_business_accepts", sa.Boolean()),
    ("dr_accept_note", sa.Text()),
    ("dr_accepted_by", sa.String(255)),
    ("dr_decision", sa.JSON()),
)


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    from app.services.scca.dr import defaults

    if "dr_config" not in _columns(VERSIONS):
        op.add_column(VERSIONS, sa.Column("dr_config", sa.JSON(), nullable=True))
    have = _columns(ASSESSMENTS)
    for name, kind in NEW_COLUMNS:
        if name not in have:
            op.add_column(ASSESSMENTS, sa.Column(name, kind, nullable=True))
    bind = op.get_bind()
    versions = sa.table(VERSIONS, sa.column("id", sa.Integer), sa.column("dr_config", sa.JSON()))
    for (version_id,) in bind.execute(
        sa.select(versions.c.id).where(versions.c.dr_config.is_(None))
    ).all():
        bind.execute(
            versions.update().where(versions.c.id == version_id).values(dr_config=defaults())
        )


def downgrade() -> None:
    have = _columns(ASSESSMENTS)
    for name, _kind in reversed(NEW_COLUMNS):
        if name in have:
            op.drop_column(ASSESSMENTS, name)
    if "dr_config" in _columns(VERSIONS):
        op.drop_column(VERSIONS, "dr_config")
