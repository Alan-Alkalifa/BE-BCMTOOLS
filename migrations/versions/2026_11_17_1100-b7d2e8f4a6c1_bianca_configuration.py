"""Versioned BIA parameters and dynamic personnel counts, preserving legacy columns.

Revision ID: b7d2e8f4a6c1
Revises: a3b7c9d1e5f2
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "b7d2e8f4a6c1"
down_revision = "a3b7c9d1e5f2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bianca_config_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(20), nullable=False, unique=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("slot", sa.String(10), unique=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("based_on_id", sa.Integer(), sa.ForeignKey("bianca_config_versions.id")),
        sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("requested_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("requested_at", sa.DateTime()),
        sa.Column("published_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("published_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    with op.batch_alter_table("bianca_assessments") as batch:
        batch.add_column(sa.Column("config_version_id", sa.Integer()))
        batch.add_column(sa.Column("personnel_counts", sa.JSON()))
        batch.add_column(sa.Column("personnel_notes", sa.JSON()))
        batch.add_column(sa.Column("signoff_users", sa.JSON()))
        batch.create_foreign_key("fk_bianca_config_version", "bianca_config_versions", ["config_version_id"], ["id"])
        batch.create_index("ix_bianca_assessments_config_version_id", ["config_version_id"])
    conn = op.get_bind()
    versions = sa.table("bianca_config_versions", sa.column("code"), sa.column("name"),
                        sa.column("status"), sa.column("slot"), sa.column("revision"),
                        sa.column("payload", sa.JSON()), sa.column("published_at", sa.DateTime()))
    payload = json.loads((Path(__file__).parents[1] / "data" / "bianca_config_v1.json").read_text(encoding="utf-8"))
    conn.execute(versions.insert().values(code="V1", name="BIA workbook baseline", status="active",
                                         slot="active", revision=1, payload=payload,
                                         published_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    version_id = conn.execute(sa.text("SELECT id FROM bianca_config_versions WHERE code='V1'")).scalar()
    table = sa.table("bianca_assessments", sa.column("id"), sa.column("config_version_id"),
                     sa.column("personnel_counts", sa.JSON()), sa.column("personnel_notes", sa.JSON()))
    grades = [g["code"] for g in payload["staff_grades"]]
    rows = conn.execute(sa.text("SELECT id, staff_senior, staff_middle, staff_manager, staff_non_staff, staff_others, staff_others_note FROM bianca_assessments")).mappings().all()
    for row in rows:
        conn.execute(table.update().where(table.c.id == row["id"]).values(
            config_version_id=version_id, personnel_counts={g: row[g] for g in grades},
            personnel_notes={"staff_others": row["staff_others_note"]} if row["staff_others_note"] else {},
        ))
    # This pull previously advertised routes not implemented by the Manage-only feature.
    # Hide those two built-in entries until their execution screens exist; keep Manage visible.
    conn.execute(sa.text("UPDATE menus SET is_active=0 WHERE code IN ('bianca.monitoring','bianca.approval') AND route IN ('/bianca/monitoring','/bianca/approval')"))


def downgrade():
    with op.batch_alter_table("bianca_assessments") as batch:
        batch.drop_index("ix_bianca_assessments_config_version_id")
        batch.drop_constraint("fk_bianca_config_version", type_="foreignkey")
        for name in ("signoff_users", "personnel_notes", "personnel_counts", "config_version_id"):
            batch.drop_column(name)
    op.drop_table("bianca_config_versions")
