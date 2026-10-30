"""RA (head office) and RA Branch are granted separately

- Permissions ra_branch.access, ra_branch.edit and ra_branch.manage. Every role holding ra.access,
  ra.edit or ra.manage also gets the matching ra_branch.* one, so nobody loses access;
  administrators then narrow roles in Roles and permissions.
- Roles RA HQ User (ra.access, ra.edit) and RA Branch User (ra_branch.access, ra_branch.edit).
- The RA Branch menus (Monitoring, Manage, Approval) need ra_branch.access.

Revision ID: d4a8c2f6b1e9
Revises: c8f4a2d6e9b1
Create Date: 2026-10-28 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d4a8c2f6b1e9"
down_revision = "c8f4a2d6e9b1"
branch_labels = None
depends_on = None

PERMISSIONS = {
    "ra_branch.access": (
        "RA Branch: see its menus, the building map and incidents; open its assessments and"
        " branches; sign off when assigned"
    ),
    "ra_branch.edit": (
        "RA Branch: create and edit branches and assessments; delete what you created"
    ),
    "ra_branch.manage": (
        "RA Branch: delete any branch or assessment, change a signer, approve on a signer's"
        " behalf, return or reopen an RA; edit the incident guidebook"
    ),
}
# head office permission -> the branch one every role holding it gets
MATCHING = {
    "ra.access": "ra_branch.access",
    "ra.edit": "ra_branch.edit",
    "ra.manage": "ra_branch.manage",
}
ROLES = {
    "ra_hq_user": (
        "RA HQ User",
        "Creates and works on head office RAs and buildings only (RA, not RA Branch).",
        ("ra.access", "ra.edit"),
    ),
    "ra_branch_user": (
        "RA Branch User",
        "Creates and works on branch RAs and branches only (RA Branch, not RA).",
        ("ra_branch.access", "ra_branch.edit"),
    ),
}
BRANCH_MENUS = ("ra_branch.monitoring", "ra_branch.manage", "ra_branch.approval")


def _id(conn, table, code):
    assert table in {"permissions", "roles"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _grant(conn, role_id, perm_id):
    exists = conn.execute(
        sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
        {"r": role_id, "p": perm_id},
    ).scalar()
    if not exists:
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
            {"r": role_id, "p": perm_id},
        )


def _set_menus(conn, code):
    perm_id = _id(conn, "permissions", code)
    for menu in BRANCH_MENUS:
        conn.execute(
            sa.text("UPDATE menus SET permission_id = :p WHERE code = :m"),
            {"p": perm_id, "m": menu},
        )


def upgrade():
    conn = op.get_bind()
    if "permissions" not in sa.inspect(conn).get_table_names():
        return
    for code, description in PERMISSIONS.items():
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description) VALUES (:c, 'ra', :d)"
                ),
                {"c": code, "d": description},
            )
    for head_office, branch in MATCHING.items():
        source, target = _id(conn, "permissions", head_office), _id(conn, "permissions", branch)
        if not source:
            continue
        holders = conn.execute(
            sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :p"),
            {"p": source},
        ).scalars()
        for role_id in list(holders):
            _grant(conn, role_id, target)
    for code, (name, description, grants) in ROLES.items():
        if not _id(conn, "roles", code):
            conn.execute(
                sa.text(
                    "INSERT INTO roles (code, name, description, is_system) VALUES (:c, :n, :d, 0)"
                ),
                {"c": code, "n": name, "d": description},
            )
        role_id = _id(conn, "roles", code)
        for grant in grants:
            _grant(conn, role_id, _id(conn, "permissions", grant))
    # Only the menus still on ra.access move: an administrator's own choice stays.
    branch_access = _id(conn, "permissions", "ra_branch.access")
    ra_access = _id(conn, "permissions", "ra.access")
    for menu in BRANCH_MENUS:
        conn.execute(
            sa.text("UPDATE menus SET permission_id = :b WHERE code = :m AND permission_id = :a"),
            {"b": branch_access, "m": menu, "a": ra_access},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    if "permissions" not in sa.inspect(conn).get_table_names():
        return
    _set_menus(conn, "ra.access")
    for code in ROLES:
        role_id = _id(conn, "roles", code)
        if role_id:
            conn.execute(sa.text("DELETE FROM user_roles WHERE role_id = :r"), {"r": role_id})
            conn.execute(sa.text("DELETE FROM role_permissions WHERE role_id = :r"), {"r": role_id})
            conn.execute(sa.text("DELETE FROM roles WHERE id = :r"), {"r": role_id})
    for code in PERMISSIONS:
        perm_id = _id(conn, "permissions", code)
        if perm_id:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
