"""BIANCA: the directory and HR data of the organization structure (D94, D97, 10 Dec 2026)

- bianca_org_source_uploads: one upload of the directory (LDAP) or HR export file.
- bianca_org_source_people: each person's NIP, name and unit in that upload (not the file).
- bianca_org_unit_overrides: the people for whom a BCM Admin chose the HR unit ("Use HR data").
- bianca_organization_detected.source_upload_id: the directory upload that proposed a change.

All new; nothing existing changes.

Revision ID: 299153cca4ac
Revises: 408de498cfec
Create Date: 2026-12-10 10:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "299153cca4ac"
down_revision = "408de498cfec"
branch_labels = None
depends_on = None

UPLOADS = "bianca_org_source_uploads"
PEOPLE = "bianca_org_source_people"
OVERRIDES = "bianca_org_unit_overrides"
DETECTED = "bianca_organization_detected"
DETECTED_FK = "fk_bianca_organization_detected_source_upload_id"
DETECTED_INDEX = "ix_bianca_organization_detected_source_upload_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def _foreign_keys(table: str) -> set[str]:
    return {key["name"] for key in _inspector().get_foreign_keys(table) if key.get("name")}


def _unit_columns() -> list[sa.Column]:
    return [
        sa.Column(name, sa.String(255), nullable=False)
        for name in ("directorate", "sub_directorate", "org_group")
    ]


def upgrade() -> None:
    tables = _tables()
    if UPLOADS not in tables:
        op.create_table(
            UPLOADS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("source", sa.String(16), nullable=False),
            sa.Column("file_name", sa.String(255), nullable=False),
            sa.Column("people", sa.Integer(), nullable=False),
            sa.Column("warning", sa.String(255), nullable=True),
            sa.Column(
                "uploaded_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("uploaded_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    if "ix_bianca_org_source_uploads_source" not in _indexes(UPLOADS):
        op.create_index("ix_bianca_org_source_uploads_source", UPLOADS, ["source"])
    if PEOPLE not in tables:
        op.create_table(
            PEOPLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "upload_id",
                sa.Integer(),
                sa.ForeignKey(f"{UPLOADS}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("nip", sa.String(64), nullable=False),
            sa.Column("name", sa.String(255), nullable=True),
            *_unit_columns(),
        )
    if "ix_bianca_org_source_people_upload_nip" not in _indexes(PEOPLE):
        op.create_index("ix_bianca_org_source_people_upload_nip", PEOPLE, ["upload_id", "nip"])
    if OVERRIDES not in tables:
        op.create_table(
            OVERRIDES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("nip", sa.String(64), nullable=False),
            *_unit_columns(),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column(
                "set_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("set_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("ended_at", sa.DateTime(), nullable=True),
            sa.Column(
                "ended_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("end_reason", sa.String(16), nullable=True),
        )
    if "ix_bianca_org_unit_overrides_nip" not in _indexes(OVERRIDES):
        op.create_index("ix_bianca_org_unit_overrides_nip", OVERRIDES, ["nip"])
    if "source_upload_id" not in _columns(DETECTED):
        op.add_column(DETECTED, sa.Column("source_upload_id", sa.Integer(), nullable=True))
    if DETECTED_INDEX not in _indexes(DETECTED):
        op.create_index(DETECTED_INDEX, DETECTED, ["source_upload_id"])
    if DETECTED_FK not in _foreign_keys(DETECTED):
        with op.batch_alter_table(DETECTED) as batch:
            batch.create_foreign_key(
                DETECTED_FK, UPLOADS, ["source_upload_id"], ["id"], ondelete="SET NULL"
            )


def downgrade() -> None:
    # The uploaded copies and the HR-unit choices go with their tables.
    if DETECTED_FK in _foreign_keys(DETECTED):
        with op.batch_alter_table(DETECTED) as batch:
            batch.drop_constraint(DETECTED_FK, type_="foreignkey")
    if DETECTED_INDEX in _indexes(DETECTED):
        op.drop_index(DETECTED_INDEX, table_name=DETECTED)
    if "source_upload_id" in _columns(DETECTED):
        op.drop_column(DETECTED, "source_upload_id")
    tables = _tables()
    for table in (OVERRIDES, PEOPLE, UPLOADS):
        if table in tables:
            op.drop_table(table)
