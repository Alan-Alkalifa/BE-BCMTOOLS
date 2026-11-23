"""Merge the Master data branch with the BIA configuration, and retire the MTD master

The MTD choices of BIANCA now come from the BIA configuration (Administration > BIA
configuration, versioned): Expected MTD with its category, and the upstream / downstream MTD.
So the separate MTD master of the Master data branch goes:

- table bianca_mtds is dropped (its choices are the configuration's own lists);
- permission master.mtd.manage is removed with its grants;
- masterdata.access (the Master data page, which now links to BIA configuration, Master
  building and Applications) is also given to every role that holds bianca.config.view, so who
  can read the BIA configuration finds it in Master data.

Revision ID: d4b8f2a6e9c3
Revises: c5e8a1d4f7b3, e7d1b4f9a6c2
Create Date: 2026-11-19 09:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d4b8f2a6e9c3"
down_revision = ("c5e8a1d4f7b3", "e7d1b4f9a6c2")
branch_labels = None
depends_on = None

TABLE = "bianca_mtds"
OLD_PERMISSION = "master.mtd.manage"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _permission_id(conn, code: str):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()


def upgrade():
    tables = _tables()
    if TABLE in tables:
        op.drop_table(TABLE)
    if not {"permissions", "role_permissions"} <= tables:
        return
    conn = op.get_bind()
    old = _permission_id(conn, OLD_PERMISSION)
    if old:
        conn.execute(sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": old})
        if "menus" in tables:
            conn.execute(
                sa.text("UPDATE menus SET permission_id = NULL WHERE permission_id = :p"),
                {"p": old},
            )
        conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": old})
    access = _permission_id(conn, "masterdata.access")
    config = _permission_id(conn, "bianca.config.view")
    if access and config:
        holders = conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"), {"p": config}
        ).scalars().all()  # fmt: skip
        for role_id in holders:
            granted = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": access},
            ).scalar()
            if not granted:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": access},
                )
    if "users" in tables:
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    # The MTD master isn't brought back: its choices live in the BIA configuration. Going
    # below e7d1b4f9a6c2 drops nothing more (that migration checks what is there).
    pass
