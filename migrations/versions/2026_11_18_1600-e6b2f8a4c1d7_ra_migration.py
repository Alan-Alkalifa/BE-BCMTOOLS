"""RA migration: runs, what marks a migrated RA, and who may run it

- ra_migration_runs: one row per run of Administration > RA migration (who, when, the result
  per workbook, and when it was undone), as scca_migration_runs.
- ra_assessments.migrated_at, migration_run_id, approved_outside_on: an RA brought in from a
  signed workbook, its run, and the day it was approved on paper.
- ra.migrate (RA group), given to every role holding scca.migrate, and the menu
  Administration > RA migration.
Everyone's permissions are read again on their next request.

Revision ID: e6b2f8a4c1d7
Revises: d5a9e3c7f1b4
Create Date: 2026-11-18 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e6b2f8a4c1d7"
down_revision = "d5a9e3c7f1b4"
branch_labels = None
depends_on = None

RUNS = "ra_migration_runs"
RAS = "ra_assessments"
FK = "fk_ra_assessments_migration_run_id_ra_migration_runs"
INDEX = "ix_ra_assessments_migration_run_id"
PERMISSION = "ra.migrate"
DESCRIPTION = (
    "Bring signed RA and RA Branch workbooks into BCM Tools (Administration > RA migration)"
)
MENU = "admin.ra_migration"


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _id(conn, table: str, code: str):
    return conn.execute(
        sa.text(f"SELECT id FROM {table} WHERE code = :c"),  # noqa: S608 (fixed table names)
        {"c": code},
    ).scalar()


def upgrade() -> None:
    if RUNS not in _tables():
        op.create_table(
            RUNS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("imported", sa.Integer(), server_default="0", nullable=False),
            sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
            sa.Column("failed", sa.Integer(), server_default="0", nullable=False),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("finished", sa.Boolean(), server_default="0", nullable=False),
            sa.Column("undone_at", sa.DateTime(), nullable=True),
            sa.Column("undone_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
    columns = _columns(RAS)
    if "migrated_at" not in columns:
        op.add_column(RAS, sa.Column("migrated_at", sa.DateTime(), nullable=True))
    if "migration_run_id" not in columns:
        op.add_column(RAS, sa.Column("migration_run_id", sa.Integer(), nullable=True))
    if "approved_outside_on" not in columns:
        op.add_column(RAS, sa.Column("approved_outside_on", sa.Date(), nullable=True))
    if INDEX not in {index["name"] for index in _inspector().get_indexes(RAS)}:
        op.create_index(INDEX, RAS, ["migration_run_id"])
    if op.get_bind().dialect.name != "sqlite":
        if FK not in {fk["name"] for fk in _inspector().get_foreign_keys(RAS)}:
            op.create_foreign_key(FK, RAS, RUNS, ["migration_run_id"], ["id"], ondelete="SET NULL")

    if not {"permissions", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    if not _id(conn, "permissions", PERMISSION):
        conn.execute(
            sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, 'ra', :d)"),
            {"c": PERMISSION, "d": DESCRIPTION},
        )
    added, source = _id(conn, "permissions", PERMISSION), _id(conn, "permissions", "scca.migrate")
    if source:
        roles = conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"),
            {"p": source},
        ).scalars()
        for role_id in list(roles):
            held = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": added},
            ).scalar()
            if not held:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": added},
                )
    if "menus" in _tables() and not _id(conn, "menus", MENU):
        parent = _id(conn, "menus", "admin")
        if parent:
            conn.execute(
                sa.text(
                    "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                    " permission_id, is_active) VALUES (:c, 'RA migration', 'i-lucide-file-up',"
                    " '/admin/ra-migration', :pa, 48, :pe, 1)"
                ),
                {"c": MENU, "pa": parent, "pe": added},
            )
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade() -> None:
    conn = op.get_bind()
    if {"permissions", "role_permissions"} <= _tables():
        if "menus" in _tables():
            conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU})
        added = _id(conn, "permissions", PERMISSION)
        if added:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": added}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": added})
    if op.get_bind().dialect.name != "sqlite":
        if FK in {fk["name"] for fk in _inspector().get_foreign_keys(RAS)}:
            op.drop_constraint(FK, RAS, type_="foreignkey")
    if INDEX in {index["name"] for index in _inspector().get_indexes(RAS)}:
        op.drop_index(INDEX, RAS)
    columns = _columns(RAS)
    for name in ("approved_outside_on", "migration_run_id", "migrated_at"):
        if name in columns:
            op.drop_column(RAS, name)
    if RUNS in _tables():
        op.drop_table(RUNS)
