"""BCP > Manage: the plans of the Groups

- `bcp_plans`: one BCP of a Group, made from its final BIA (BCP-YYYY-NNNN).
- `bcp_functions`: the BIA's business functions as copied, with the condition fields per function.
- `bcp_workarounds`: the procedure rows of each workaround condition (copied from the scenario
  master, then the unit's).
- `bcp_attachments` (the optional appendix) and `bcp_events` (the workflow history).
- The permissions (bcp.access, bcp.create, bcp.view_all, bcp.report.download) and the BCP menu
  are added by `flask rbac sync`; this grants them to the system roles of an existing database,
  as services/admin/rbac.BCP_GRANTS does for a new one.

Revision ID: a3d5f7b9c1e2
Revises: f2c4e6a8b0d1
Create Date: 2026-11-28 14:00:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "a3d5f7b9c1e2"
down_revision = "f2c4e6a8b0d1"
branch_labels = None
depends_on = None

PERMISSIONS = {
    "bcp.access": "See the BCP menu and open the BCPs of the Groups you coordinate",
    "bcp.create": "Create the BCP of a Group you coordinate from its final BIA",
    "bcp.view_all": "Open every BCP, read-only",
    "bcp.report.download": "Download the Word and PDF of a BCP",
}
GRANTS = {
    "bcm_admin": ("bcp.access", "bcp.view_all", "bcp.report.download"),
    "bcm_management": ("bcp.access", "bcp.view_all", "bcp.report.download"),
    "bcm_user": ("bcp.access", "bcp.create", "bcp.report.download"),
    "viewer": ("bcp.access",),
}


def _plan_child(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("bcp_plans.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        *columns,
    )


def upgrade():
    op.create_table(
        "bcp_plans",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ref_no", sa.String(20), nullable=False, unique=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("config_version_id", sa.Integer(), sa.ForeignKey("bcp_config_versions.id")),
        sa.Column(
            "bia_assessment_id",
            sa.Integer(),
            sa.ForeignKey("bianca_assessments.id", ondelete="SET NULL"),
            index=True,
        ),
        sa.Column("bia_ref_no", sa.String(20)),
        sa.Column("bia_finalised_at", sa.DateTime()),
        sa.Column("directorate", sa.String(255), index=True),
        sa.Column("sub_directorate", sa.String(255), index=True),
        sa.Column("org_group", sa.String(255), index=True),
        sa.Column("group_description", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("doc_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("renewal_of_id", sa.Integer(), sa.ForeignKey("bcp_plans.id")),
        sa.Column("coordinator_id", sa.Integer(), sa.ForeignKey("users.id"), index=True),
        sa.Column("alternate_id", sa.Integer(), sa.ForeignKey("users.id"), index=True),
        sa.Column("invalid_reason", sa.Text()),
        sa.Column("submitted_at", sa.DateTime()),
        sa.Column("finalised_at", sa.DateTime()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    _plan_child(
        "bcp_functions",
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("source_function_id", sa.Integer()),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("category", sa.String(32)),
        sa.Column("expected_mtd", sa.String(16)),
        sa.Column("mtd_hours", sa.Numeric(10, 2)),
        sa.Column("apps", sa.JSON()),
        sa.Column("in_bia", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("fields", sa.JSON()),
    )
    _plan_child(
        "bcp_workarounds",
        sa.Column("condition_code", sa.String(40), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("scenario_code", sa.String(40)),
        sa.Column("scenario_name", sa.String(255), nullable=False),
        sa.Column("procedure_code", sa.String(40)),
        sa.Column("procedure", sa.Text(), nullable=False),
        sa.Column("form", sa.Text()),
        sa.Column("pic", sa.Text(), nullable=False),
        sa.Column("functions", sa.JSON()),
    )
    _plan_child(
        "bcp_attachments",
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False
        ),
        sa.Column("uploaded_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    _plan_child(
        "bcp_events",
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("detail", sa.JSON()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    conn = op.get_bind()
    for code, description in PERMISSIONS.items():
        conn.execute(
            sa.text(
                "INSERT INTO permissions (code, module, description)"
                " SELECT :code, 'bcp', :description FROM (SELECT 1) x"
                " WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
            ),
            {"code": code, "description": description},
        )
    for role, codes in GRANTS.items():
        for code in codes:
            conn.execute(
                sa.text(
                    "INSERT INTO role_permissions (role_id, permission_id)"
                    " SELECT r.id, p.id FROM roles r, permissions p"
                    " WHERE r.code = :role AND p.code = :code"
                    " AND NOT EXISTS (SELECT 1 FROM role_permissions rp"
                    "  WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
                ),
                {"role": role, "code": code},
            )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    for role, codes in GRANTS.items():
        for code in codes:
            conn.execute(
                sa.text(
                    "DELETE FROM role_permissions"
                    " WHERE role_id IN (SELECT id FROM roles WHERE code = :role)"
                    " AND permission_id IN (SELECT id FROM permissions WHERE code = :code)"
                ),
                {"role": role, "code": code},
            )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    for name in ("bcp_events", "bcp_attachments", "bcp_workarounds", "bcp_functions", "bcp_plans"):
        op.drop_table(name)
