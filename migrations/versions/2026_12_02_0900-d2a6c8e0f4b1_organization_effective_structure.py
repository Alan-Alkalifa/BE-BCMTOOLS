"""Organization structure: the structure in effect is its own data; HR and LDAP unit lists

- bianca_organization_units becomes the whole structure in effect, one row per unit at every
  level. New columns `origin` (ldap | hr | manual | bia) and `updated_by_import_id`. Until now
  the structure was read from the users' HR fields and these rows only held extra details; the
  data step below writes a row for every unit the users name, so nothing disappears.
- bianca_organization_imports / bianca_organization_import_units: each unit list uploaded (HR,
  or an LDAP export until the LDAP connection exists) with its original file, a preview until
  someone confirms or discards it.

`hr_overlay` stays (an older build may still read it) but is no longer used.

Revision ID: d2a6c8e0f4b1
Revises: a8c2e4f6b0d1
Create Date: 2026-12-02 09:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import unicodedata
from collections import Counter, defaultdict

import sqlalchemy as sa
from alembic import op

revision = "d2a6c8e0f4b1"
down_revision = "a8c2e4f6b0d1"
branch_labels = None
depends_on = None

UNITS = "bianca_organization_units"
IMPORTS = "bianca_organization_imports"
IMPORT_UNITS = "bianca_organization_import_units"
FK_IMPORT = "fk_bianca_organization_units_updated_by_import_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _create_imports() -> None:
    tables = _tables()
    if IMPORTS not in tables:
        op.create_table(
            IMPORTS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("source", sa.String(8), nullable=False),
            sa.Column("file_name", sa.String(255), nullable=False),
            sa.Column(
                "file",
                sa.LargeBinary().with_variant(sa.dialects.mysql.MEDIUMBLOB(), "mysql"),
                nullable=False,
            ),
            sa.Column("effective_date", sa.Date(), nullable=False),
            sa.Column("reference", sa.String(255), nullable=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("counts", sa.JSON(), nullable=True),
            sa.Column("base_change_id", sa.Integer(), nullable=True),
            sa.Column(
                "uploaded_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("uploaded_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column(
                "confirmed_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        )
        op.create_index(f"ix_{IMPORTS}_status", IMPORTS, ["status"])
    if IMPORT_UNITS not in tables:
        op.create_table(
            IMPORT_UNITS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "import_id",
                sa.Integer(),
                sa.ForeignKey(f"{IMPORTS}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("line", sa.Integer(), nullable=False),
            sa.Column("directorate", sa.String(255), nullable=False),
            sa.Column("sub_directorate", sa.String(255), nullable=False, server_default=""),
            sa.Column("org_group", sa.String(255), nullable=False, server_default=""),
            sa.Column("code", sa.String(64), nullable=True),
        )
        op.create_index(f"ix_{IMPORT_UNITS}_import_id", IMPORT_UNITS, ["import_id"])


def _add_unit_columns() -> None:
    columns = _columns(UNITS)
    if "origin" not in columns:
        op.add_column(
            UNITS, sa.Column("origin", sa.String(8), nullable=False, server_default="manual")
        )
        # Before this change a row was either HR's unit with extra details or the BIA's own.
        op.get_bind().execute(
            sa.text(
                f"UPDATE {UNITS} SET origin = CASE WHEN hr_overlay THEN 'hr' ELSE 'bia' END"  # noqa: S608
            )
        )
    if "updated_by_import_id" not in columns:
        with op.batch_alter_table(UNITS) as batch:
            batch.add_column(sa.Column("updated_by_import_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(
                FK_IMPORT, IMPORTS, ["updated_by_import_id"], ["id"], ondelete="SET NULL"
            )


def _prefixes(path: tuple[str, str, str]):
    directorate, sub_directorate, org_group = path
    yield (directorate, "", "")
    if sub_directorate:
        yield (directorate, sub_directorate, "")
        if org_group:
            yield (directorate, sub_directorate, org_group)


def _same(name: str) -> str:
    """A name as MySQL's utf8mb4_0900_ai_ci compares it: no case, no accents, no outer spaces."""
    decomposed = unicodedata.normalize("NFKD", name.strip())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _paths_to_add(people: list, existing: list) -> list[tuple[str, str, str]]:
    """Every unit the people name that the table lacks, once per unit as MySQL compares names
    (two spellings would break uq_bianca_organization_path halfway through the migration).
    Each level takes the table's spelling, else the one most people use."""
    spelling: dict[tuple, str] = {}
    for row in existing:
        parts = tuple((value or "").strip() for value in row)
        key = tuple(_same(part) for part in parts)
        size = sum(1 for part in parts if part)
        if size:
            spelling.setdefault(key[:size], parts[size - 1])
    votes: dict[tuple, Counter] = defaultdict(Counter)
    for row in people:
        path = tuple((value or "").strip() for value in row)
        for prefix in _prefixes(path):  # type: ignore[arg-type]
            size = sum(1 for part in prefix if part)
            votes[tuple(_same(part) for part in prefix[:size])][prefix[size - 1]] += 1
    for key, counter in votes.items():
        spelling.setdefault(key, counter.most_common(1)[0][0])
    have = {tuple(_same(value or "") for value in row) for row in existing}
    paths = []
    for key in votes:
        names = tuple(spelling[key[:size]] for size in range(1, len(key) + 1))
        path = (*names, *("",) * (3 - len(names)))
        if (*key, *("",) * (3 - len(key))) not in have:
            paths.append(path)
    return sorted(paths)


def _units_from_users() -> None:
    """A row for every unit the active users name, as `register()` used to show them."""
    if "users" not in _tables():
        return
    conn = op.get_bind()
    people = conn.execute(
        sa.text(
            "SELECT directorate, sub_directorate, org_group FROM users"
            " WHERE is_active AND directorate IS NOT NULL AND directorate <> ''"
        )
    ).all()
    existing = conn.execute(
        sa.text(f"SELECT directorate, sub_directorate, org_group FROM {UNITS}")  # noqa: S608
    ).all()
    rows = [
        {
            "directorate": d,
            "sub_directorate": s,
            "org_group": g,
            "is_active": True,
            "hr_overlay": True,
            "origin": "hr",
        }
        for d, s, g in _paths_to_add(people, existing)
    ]
    if rows:
        op.bulk_insert(sa.table(UNITS, *(sa.column(key) for key in rows[0])), rows)


def upgrade():
    _create_imports()
    _add_unit_columns()
    _units_from_users()


def downgrade():
    # The rows written for the users' units are not told apart from the others, so they stay;
    # an older build reads them as HR units with no details (hr_overlay), as before.
    if "updated_by_import_id" in _columns(UNITS):
        with op.batch_alter_table(UNITS) as batch:
            batch.drop_constraint(FK_IMPORT, type_="foreignkey")
            batch.drop_column("updated_by_import_id")
    if "origin" in _columns(UNITS):
        with op.batch_alter_table(UNITS) as batch:
            batch.drop_column("origin")
    tables = _tables()
    if IMPORT_UNITS in tables:
        op.drop_table(IMPORT_UNITS)
    if IMPORTS in tables:
        op.drop_table(IMPORTS)
