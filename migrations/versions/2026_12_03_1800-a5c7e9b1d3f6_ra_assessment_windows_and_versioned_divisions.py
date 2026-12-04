"""RA assessment windows; divisions and team diagrams in the configuration versions

- Assessment windows, as SCCA's, per module (RA HO and RA Branch): `ra_assessment_windows` (in
  a configuration version), `ra_window_exceptions`, `ra_window_notices`,
  `ra_formula_versions.availability` and `ra_assessments.window_id`, `window_exception_id` and
  `edit_until`.
- Divisions and team diagrams move into the configuration versions (`ra_version_divisions`,
  `ra_version_diagrams`, `ra_location_occupants.division_ref`). Copied, the same values:
  the divisions into the active version and the open draft of both modules (a division keeps
  its number), each module's diagrams into all its versions (an RA reads its own version's, so
  an RA on a retired version keeps showing the uploaded chart). `ra_divisions` and
  `ra_diagrams` are kept, read only, until a later release.
- The assessment period (`ra_settings.assessment_period`) becomes windows in the module's
  active version (and its open draft, so publishing it keeps them): a date period one window
  (repeating every year as it was set; periods that overlap are one), quarters one yearly
  window per ticked quarter. They cover New building and Annual review, which become "Windows
  only"; the Annual review cut-off is a year after the window's end, so the conversion does
  not narrow which buildings can be reviewed. A module whose period was off gets nothing. The
  column is kept until a later release.
- Permissions ra.window.exception and ra_branch.window.exception (Administrator and BCM
  Admin) and the Window exceptions menus under RA HO and RA Branch.

Revision ID: a5c7e9b1d3f6
Revises: f7b9d1c3e5a8
Create Date: 2026-12-03 18:00:00

Additive. MySQL commits DDL immediately, so every step checks what is already there and the
copies skip what is already copied. The downgrade removes the new tables and columns: changes
made to divisions, diagrams and windows after the upgrade are lost, and the old tables and the
assessment period apply again as they were left.
"""

import calendar
import json
import uuid
from datetime import date

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "a5c7e9b1d3f6"
down_revision = "f7b9d1c3e5a8"
branch_labels = None
depends_on = None

KINDS = ("head_office", "branch")
PERMISSIONS = (
    (
        "ra.window.exception",
        "Open one building for one reason outside RA's assessment windows (window exceptions)",
        "ra.window_exceptions",
        "ra",
        "/ra/window-exceptions",
    ),
    (
        "ra_branch.window.exception",
        "Open one branch for one reason outside RA Branch's assessment windows (window exceptions)",
        "ra_branch.window_exceptions",
        "ra_branch",
        "/ra-branch/window-exceptions",
    ),
)
ROLES = ("administrator", "bcm_admin")
QUARTERS = {
    1: ((1, 1), (3, 31), "Q1 (Jan to Mar)"),
    2: ((4, 1), (6, 30), "Q2 (Apr to Jun)"),
    3: ((7, 1), (9, 30), "Q3 (Jul to Sep)"),
    4: ((10, 1), (12, 31), "Q4 (Oct to Dec)"),
}
PERIOD_REASONS = ["new_building", "annual_review"]
NEW_TABLES = (
    "ra_window_notices",
    "ra_version_diagrams",
    "ra_version_divisions",
    "ra_window_exceptions",
    "ra_assessment_windows",
)
ASSESSMENT_COLUMNS = ("window_id", "window_exception_id", "edit_until")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _fk(column: str, target: str, ondelete: str | None = None, **kwargs):
    return sa.Column(column, sa.Integer(), sa.ForeignKey(target, ondelete=ondelete), **kwargs)


def _create_tables() -> None:
    tables = _tables()
    if "ra_assessment_windows" not in tables:
        op.create_table(
            "ra_assessment_windows",
            sa.Column("id", sa.Integer(), primary_key=True),
            _fk(
                "formula_version_id",
                "ra_formula_versions.id",
                "CASCADE",
                nullable=False,
                index=True,
            ),
            sa.Column("key", sa.String(32), nullable=False, index=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("reasons", sa.JSON(), nullable=False),
            sa.Column("starts_on", sa.Date(), nullable=False),
            sa.Column("ends_on", sa.Date(), nullable=False),
            sa.Column("grace_days", sa.SmallInteger(), nullable=False, server_default="0"),
            sa.Column("reminder_days", sa.JSON(), nullable=False),
            sa.Column("due_by", sa.Date()),
            sa.Column("repeat_yearly", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
    if "ra_window_exceptions" not in tables:
        op.create_table(
            "ra_window_exceptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(16), nullable=False, index=True),
            sa.Column("reason", sa.String(32), nullable=False),
            _fk("location_id", "ra_locations.id", "SET NULL", index=True),
            sa.Column("location_name", sa.String(255)),
            sa.Column("ends_on", sa.Date(), nullable=False),
            sa.Column("note", sa.Text(), nullable=False),
            _fk("granted_by_id", "users.id", "SET NULL"),
            sa.Column("granted_at", sa.DateTime(), nullable=False),
            _fk("updated_by_id", "users.id", "SET NULL"),
            sa.Column("updated_at", sa.DateTime()),
            _fk("revoked_by_id", "users.id", "SET NULL"),
            sa.Column("revoked_at", sa.DateTime()),
        )
    if "ra_window_notices" not in tables:
        op.create_table(
            "ra_window_notices",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("window_key", sa.String(32), nullable=False, index=True),
            sa.Column("notice", sa.String(20), nullable=False),
            sa.Column("days_before", sa.SmallInteger(), nullable=False),
            _fk("user_id", "users.id", "CASCADE", nullable=False),
            sa.Column("sent_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "kind",
                "window_key",
                "notice",
                "days_before",
                "user_id",
                name="uq_ra_window_notices",
            ),
        )
    if "ra_version_divisions" not in tables:
        op.create_table(
            "ra_version_divisions",
            sa.Column("id", sa.Integer(), primary_key=True),
            _fk(
                "formula_version_id",
                "ra_formula_versions.id",
                "CASCADE",
                nullable=False,
                index=True,
            ),
            sa.Column("ref", sa.Integer(), nullable=False, index=True),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("mtd", sa.String(32), nullable=False),
            sa.Column("critical_rating", sa.String(32), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.UniqueConstraint("formula_version_id", "ref", name="uq_ra_version_divisions_ref"),
        )
    if "ra_version_diagrams" not in tables:
        op.create_table(
            "ra_version_diagrams",
            sa.Column("id", sa.Integer(), primary_key=True),
            _fk(
                "formula_version_id",
                "ra_formula_versions.id",
                "CASCADE",
                nullable=False,
                index=True,
            ),
            sa.Column("diagram", sa.String(32), nullable=False),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("content_type", sa.String(100), nullable=False),
            sa.Column("width", sa.Integer(), nullable=False),
            sa.Column("height", sa.Integer(), nullable=False),
            sa.Column("size", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column(
                "data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False
            ),
            _fk("updated_by_id", "users.id", "SET NULL"),
            sa.Column("updated_at", sa.DateTime()),
            sa.UniqueConstraint("formula_version_id", "diagram", name="uq_ra_version_diagrams"),
        )


def _add_columns() -> None:
    if "availability" not in _columns("ra_formula_versions"):
        op.add_column("ra_formula_versions", sa.Column("availability", sa.JSON(), nullable=True))
    columns = _columns("ra_assessments")
    if "window_id" not in columns:
        op.add_column("ra_assessments", _fk("window_id", "ra_assessment_windows.id", "SET NULL"))
    if "window_exception_id" not in columns:
        op.add_column(
            "ra_assessments", _fk("window_exception_id", "ra_window_exceptions.id", "SET NULL")
        )
    if "edit_until" not in columns:
        op.add_column("ra_assessments", sa.Column("edit_until", sa.Date(), nullable=True))
    for column in ("window_id", "window_exception_id"):
        name = f"ix_ra_assessments_{column}"
        if name not in _indexes("ra_assessments"):
            op.create_index(name, "ra_assessments", [column])
    if "division_ref" not in _columns("ra_location_occupants"):
        op.add_column("ra_location_occupants", sa.Column("division_ref", sa.Integer()))
    if "ix_ra_location_occupants_division_ref" not in _indexes("ra_location_occupants"):
        op.create_index(
            "ix_ra_location_occupants_division_ref", "ra_location_occupants", ["division_ref"]
        )


# --- copying the divisions and diagrams -----------------------------------------------------


def _versions(conn, kind: str, current_only: bool) -> list[int]:
    """The version ids of a module; `current_only`: the active one and the open draft."""
    query = "SELECT id FROM ra_formula_versions WHERE kind = :kind"
    if current_only:
        query += " AND status IN ('active', 'draft')"
    return [row[0] for row in conn.execute(sa.text(query), {"kind": kind})]


def _copy_divisions(conn) -> None:
    for kind in KINDS:
        for version in _versions(conn, kind, current_only=True):
            conn.execute(
                sa.text(
                    "INSERT INTO ra_version_divisions"
                    " (formula_version_id, ref, name, mtd, critical_rating, is_active)"
                    " SELECT :version, d.id, d.name, d.mtd, d.critical_rating, d.is_active"
                    " FROM ra_divisions d WHERE NOT EXISTS (SELECT 1 FROM ra_version_divisions v"
                    "  WHERE v.formula_version_id = :version AND v.ref = d.id)"
                ),
                {"version": version},
            )
    conn.execute(
        sa.text(
            "UPDATE ra_location_occupants SET division_ref = division_id"
            " WHERE division_ref IS NULL AND division_id IS NOT NULL"
        )
    )


def _copy_diagrams(conn) -> None:
    for kind in KINDS:
        for version in _versions(conn, kind, current_only=False):
            conn.execute(
                sa.text(
                    "INSERT INTO ra_version_diagrams (formula_version_id, diagram, filename,"
                    " content_type, width, height, size, sha256, data, updated_by_id, updated_at)"
                    " SELECT :version, d.diagram, d.filename, d.content_type, d.width, d.height,"
                    " d.size, d.sha256, d.data, d.updated_by_id, d.updated_at"
                    " FROM ra_diagrams d WHERE d.kind = :kind AND NOT EXISTS"
                    " (SELECT 1 FROM ra_version_diagrams v"
                    "  WHERE v.formula_version_id = :version AND v.diagram = d.diagram)"
                ),
                {"version": version, "kind": kind},
            )


# --- the assessment period becomes windows ---------------------------------------------------


def _on(year: int, month: int, day: int) -> date:
    """29 Feb in a year that has none is 28 Feb."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _a_year_later(day: date) -> date:
    return _on(day.year + 1, day.month, day.day)


def _parse(value) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _periods(rule: dict) -> list[tuple[date, date]]:
    saved = rule.get("periods")
    if saved is None:
        # Saved while there could be only one period.
        saved = [rule]
    found = []
    for item in saved:
        if not isinstance(item, dict):
            continue
        start, end = _parse(item.get("start_date")), _parse(item.get("end_date"))
        if start and end:
            found.append((start, end))
    return found


def _merge(spans: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """Periods that overlap or touch are one (windows of a reason can't overlap)."""
    merged: list[tuple[date, date]] = []
    for start, end in sorted(spans):
        if merged and (start - merged[-1][1]).days <= 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _date_windows(rule: dict, year: int) -> list[tuple[str, date, date, bool]]:
    """(name, first day, last day, repeats yearly) of a Dates setting."""
    periods = _periods(rule)
    if not periods:
        return []
    if rule.get("repeat_yearly", True) is False:
        spans = _merge([(start, end) for start, end in periods if start <= end])
        repeat = False
    else:
        # Only day and month count; an end before the start is in the next year.
        every = []
        for start, end in periods:
            crosses = (end.month, end.day) < (start.month, start.day)
            for each in range(year - 3, year + 3):
                every.append(
                    (
                        _on(each, start.month, start.day),
                        _on(each + 1 if crosses else each, end.month, end.day),
                    )
                )
        merged = _merge(every)
        if any((end - start).days >= 365 for start, end in merged):
            return []  # Open all year round: nothing to limit.
        # From last year on, so a period that is running now (over New Year) is covered.
        spans = [(start, end) for start, end in merged if start.year == year - 1]
        repeat = True
    return [
        ("Assessment period" if len(spans) == 1 else f"Assessment period {number}", s, e, repeat)
        for number, (s, e) in enumerate(spans, start=1)
    ]


def _period_windows(rule: dict, year: int) -> list[tuple[str, date, date, bool]]:
    if not rule.get("limit"):
        return []
    if rule.get("mode") == "quarters":
        ticked = sorted({q for q in rule.get("quarters") or [] if q in QUARTERS})
        return [
            (name, date(year - 1, *start), date(year - 1, *end), True)
            for start, end, name in (QUARTERS[q] for q in ticked)
        ]
    return _date_windows(rule, year)


def _saved_periods(conn) -> dict:
    row = conn.execute(
        sa.text("SELECT assessment_period FROM ra_settings ORDER BY id LIMIT 1")
    ).first()
    value = row[0] if row else None
    if isinstance(value, (str, bytes)):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _convert_period(conn) -> None:
    saved = _saved_periods(conn)
    year = date.today().year
    windows = sa.table(
        "ra_assessment_windows",
        sa.column("formula_version_id", sa.Integer()),
        sa.column("key", sa.String()),
        sa.column("name", sa.String()),
        sa.column("reasons", sa.JSON()),
        sa.column("starts_on", sa.Date()),
        sa.column("ends_on", sa.Date()),
        sa.column("grace_days", sa.Integer()),
        sa.column("reminder_days", sa.JSON()),
        sa.column("due_by", sa.Date()),
        sa.column("repeat_yearly", sa.Boolean()),
        sa.column("sort_order", sa.Integer()),
    )
    versions = sa.table(
        "ra_formula_versions", sa.column("id", sa.Integer()), sa.column("availability", sa.JSON())
    )
    for kind in KINDS:
        rule = saved.get(kind) or {}
        # The branch follows the head office's setting unless told not to.
        if kind == "branch" and rule.get("same_as_head_office", True) is not False:
            rule = saved.get("head_office") or {}
        found = _period_windows(rule, year)
        if not found:
            continue
        targets = [
            version
            for version in _versions(conn, kind, current_only=True)
            if not conn.execute(
                sa.text(
                    "SELECT 1 FROM ra_assessment_windows WHERE formula_version_id = :v LIMIT 1"
                ),
                {"v": version},
            ).first()
        ]
        # The same key in the active version and the draft: the same campaign.
        keys = [uuid.uuid4().hex for _ in found]
        for version in targets:
            for order, ((name, start, end, repeat), key) in enumerate(
                zip(found, keys, strict=True)
            ):
                conn.execute(
                    windows.insert().values(
                        formula_version_id=version,
                        key=key,
                        name=name,
                        reasons=PERIOD_REASONS,
                        starts_on=start,
                        ends_on=end,
                        grace_days=0,
                        reminder_days=[30, 14, 3],
                        due_by=_a_year_later(end),
                        repeat_yearly=repeat,
                        sort_order=order,
                    )
                )
            conn.execute(
                versions.update()
                .where(versions.c.id == version)
                .values(availability={reason: "windows" for reason in PERIOD_REASONS})
            )


# --- permissions and menus --------------------------------------------------------------------


def _permissions(conn) -> None:
    for code, description, menu, parent, route in PERMISSIONS:
        module = "ra"
        conn.execute(
            sa.text(
                "INSERT INTO permissions (code, module, description)"
                " SELECT :code, :module, :description FROM (SELECT 1) x"
                " WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
            ),
            {"code": code, "module": module, "description": description},
        )
        for role in ROLES:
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
        conn.execute(
            sa.text(
                "INSERT INTO menus"
                " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
                " SELECT :menu, 'Window exceptions', 'i-lucide-calendar-clock', :route,"
                "  parent.id, 40, perm.id, 1"
                " FROM menus parent, permissions perm"
                " WHERE parent.code = :parent AND perm.code = :code"
                " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = :menu)"
            ),
            {"menu": menu, "route": route, "parent": parent, "code": code},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    _create_tables()
    _add_columns()
    conn = op.get_bind()
    _copy_divisions(conn)
    _copy_diagrams(conn)
    _convert_period(conn)
    _permissions(conn)


def downgrade():
    conn = op.get_bind()
    for code, _description, menu, _parent, _route in PERMISSIONS:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :menu"), {"menu": menu})
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions"
                " WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"code": code},
        )
        conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": code})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    for fk in sa.inspect(conn).get_foreign_keys("ra_assessments"):
        if set(fk["constrained_columns"]) & {"window_id", "window_exception_id"} and fk.get("name"):
            op.drop_constraint(fk["name"], "ra_assessments", type_="foreignkey")
    for column in ASSESSMENT_COLUMNS:
        name = f"ix_ra_assessments_{column}"
        if name in _indexes("ra_assessments"):
            op.drop_index(name, table_name="ra_assessments")
        if column in _columns("ra_assessments"):
            op.drop_column("ra_assessments", column)
    if "ix_ra_location_occupants_division_ref" in _indexes("ra_location_occupants"):
        op.drop_index("ix_ra_location_occupants_division_ref", table_name="ra_location_occupants")
    if "division_ref" in _columns("ra_location_occupants"):
        op.drop_column("ra_location_occupants", "division_ref")
    if "availability" in _columns("ra_formula_versions"):
        op.drop_column("ra_formula_versions", "availability")
    for table in NEW_TABLES:
        if table in _tables():
            op.drop_table(table)
