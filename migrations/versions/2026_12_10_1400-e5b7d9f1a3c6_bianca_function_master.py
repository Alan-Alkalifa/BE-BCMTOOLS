"""Master business function (MoM 10 Dec)
- Tables bianca_function_masters (one row per Group and business function name),
  bianca_function_versions (its content, one version per BIA) and
  bianca_function_master_events (renamed, deactivated, reactivated in Master data).
- bianca_functions.lookup_master_id: the master row a function was looked up from.
- Permissions masterdata.business_function.view (granted to every role holding
  bianca.config.view or bianca.monitor) and masterdata.business_function.manage (to every role
  holding bianca.config.manage or bianca.approval.manage). The menu is added by
  `flask rbac sync`, which runs after the migrations.
- The rows are filled from the BIAs the first time the master is read
  (services/bianca/function_master.py, `fill_once`), or by `flask bianca sync-function-master`.

Revision ID: e5b7d9f1a3c6
Revises: d8f0b2c4e6a1
Create Date: 2026-12-10 14:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e5b7d9f1a3c6"
down_revision = "d8f0b2c4e6a1"
branch_labels = None
depends_on = None

MASTERS = "bianca_function_masters"
VERSIONS = "bianca_function_versions"
EVENTS = "bianca_function_master_events"
FUNCTIONS = "bianca_functions"
LOOKUP_FK = "fk_bianca_functions_lookup_master_id"
# New permission -> the permissions whose holders receive it, and its description.
GRANTS = {
    "masterdata.business_function.view": (
        ("bianca.config.view", "bianca.monitor"),
        "Read Master data > Business functions: the business functions put in the BIAs, with"
        " the history of their content",
    ),
    "masterdata.business_function.manage": (
        ("bianca.config.manage", "bianca.approval.manage"),
        "Rename a business function in Master data > Business functions, or take it off the"
        " lookup of the BIA form",
    ),
}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(MASTERS):
        op.create_table(
            MASTERS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("directorate", sa.String(255)),
            sa.Column("sub_directorate", sa.String(255)),
            sa.Column("org_group", sa.String(255), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("name_key", sa.String(255), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column(
                "updated_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")
            ),
            sa.UniqueConstraint(
                "org_group", "name_key", name="uq_bianca_function_master_group_name"
            ),
        )
    for column in ("directorate", "org_group", "name_key"):
        name = f"ix_{MASTERS}_{column}"
        if name not in _indexes(MASTERS):
            op.create_index(name, MASTERS, [column])

    if not inspector.has_table(VERSIONS):
        op.create_table(
            VERSIONS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "master_id",
                sa.Integer(),
                sa.ForeignKey(f"{MASTERS}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "assessment_id",
                sa.Integer(),
                sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("name_key", sa.String(255), nullable=False),
            sa.Column("period", sa.String(16)),
            sa.Column("content", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "master_id", "assessment_id", name="uq_bianca_function_version_bia"
            ),
        )
    for column in ("master_id", "assessment_id", "name_key"):
        name = f"ix_{VERSIONS}_{column}"
        if name not in _indexes(VERSIONS):
            op.create_index(name, VERSIONS, [column])

    if not inspector.has_table(EVENTS):
        op.create_table(
            EVENTS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "master_id",
                sa.Integer(),
                sa.ForeignKey(f"{MASTERS}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("old_value", sa.String(255)),
            sa.Column("new_value", sa.String(255)),
            sa.Column("by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
            sa.Column("at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    if f"ix_{EVENTS}_master_id" not in _indexes(EVENTS):
        op.create_index(f"ix_{EVENTS}_master_id", EVENTS, ["master_id"])

    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(FUNCTIONS)}
    if "lookup_master_id" not in columns:
        op.add_column(FUNCTIONS, sa.Column("lookup_master_id", sa.Integer(), nullable=True))
    if f"ix_{FUNCTIONS}_lookup_master_id" not in _indexes(FUNCTIONS):
        op.create_index(f"ix_{FUNCTIONS}_lookup_master_id", FUNCTIONS, ["lookup_master_id"])
    keys = {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(FUNCTIONS)}
    if LOOKUP_FK not in keys:
        op.create_foreign_key(
            LOOKUP_FK, FUNCTIONS, MASTERS, ["lookup_master_id"], ["id"], ondelete="SET NULL"
        )

    conn = op.get_bind()
    for code, (holders_of, description) in GRANTS.items():
        find = sa.text("SELECT id FROM permissions WHERE code = :code")
        if conn.execute(find, {"code": code}).scalar() is None:
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description)"
                    " VALUES (:code, 'masterdata', :description)"
                ),
                {"code": code, "description": description},
            )
        permission_id = conn.execute(find, {"code": code}).scalar_one()
        for holder in holders_of:
            conn.execute(
                sa.text(
                    "INSERT INTO role_permissions (role_id, permission_id)"
                    " SELECT DISTINCT rp.role_id, :permission_id FROM role_permissions rp"
                    " JOIN permissions p ON p.id = rp.permission_id"
                    " WHERE p.code = :holders_of AND rp.role_id NOT IN"
                    " (SELECT role_id FROM (SELECT role_id FROM role_permissions"
                    "  WHERE permission_id = :permission_id) AS granted)"
                ),
                {"permission_id": permission_id, "holders_of": holder},
            )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'masterdata.business_function'"))
    for code in GRANTS:
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions WHERE permission_id IN"
                " (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"code": code},
        )
        conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": code})
    keys = {fk["name"] for fk in sa.inspect(conn).get_foreign_keys(FUNCTIONS)}
    if LOOKUP_FK in keys:
        op.drop_constraint(LOOKUP_FK, FUNCTIONS, type_="foreignkey")
    if f"ix_{FUNCTIONS}_lookup_master_id" in _indexes(FUNCTIONS):
        op.drop_index(f"ix_{FUNCTIONS}_lookup_master_id", table_name=FUNCTIONS)
    columns = {column["name"] for column in sa.inspect(conn).get_columns(FUNCTIONS)}
    if "lookup_master_id" in columns:
        op.drop_column(FUNCTIONS, "lookup_master_id")
    inspector = sa.inspect(conn)
    for table in (EVENTS, VERSIONS, MASTERS):
        if inspector.has_table(table):
            op.drop_table(table)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
