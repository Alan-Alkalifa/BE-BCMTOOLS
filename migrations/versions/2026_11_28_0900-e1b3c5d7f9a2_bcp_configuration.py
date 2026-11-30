"""BCP configuration: versioned BCP parameters, V1 from Template BCP Unit Kerja ver.23_2026

- `bcp_config_versions` holds one payload per version, like `bianca_config_versions`: one
  active, at most one draft, the rest retired.
- V1 is the frozen baseline in migrations/data/bcp_config_v1.json.
- The permissions (bcp.config.*) and the Administration > BCP configuration menus are added by
  `flask rbac sync`, which runs after the migrations (app/migrate.py). Only the Administrator
  holds them at first.

Revision ID: e1b3c5d7f9a2
Revises: d8f1a3c5e7b9
Create Date: 2026-11-28 09:00:00
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "e1b3c5d7f9a2"
down_revision = "d8f1a3c5e7b9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bcp_config_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(20), nullable=False, unique=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("slot", sa.String(10), unique=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("based_on_id", sa.Integer(), sa.ForeignKey("bcp_config_versions.id")),
        sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("requested_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("requested_at", sa.DateTime()),
        sa.Column("published_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("published_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    versions = sa.table(
        "bcp_config_versions",
        sa.column("code"),
        sa.column("name"),
        sa.column("status"),
        sa.column("slot"),
        sa.column("revision"),
        sa.column("payload", sa.JSON()),
        sa.column("published_at", sa.DateTime()),
    )
    payload = json.loads(
        (Path(__file__).parents[1] / "data" / "bcp_config_v1.json").read_text(encoding="utf-8")
    )
    op.get_bind().execute(
        versions.insert().values(
            code="V1",
            name="BCP template ver.23 baseline",
            status="active",
            slot="active",
            revision=1,
            payload=payload,
            published_at=datetime.now(UTC).replace(tzinfo=None),
        )
    )


def downgrade():
    op.drop_table("bcp_config_versions")
