"""move ra contacts, occupants, recovery team and call tree to locations

Revision ID: 1c22a03d930d
Revises: 6583d0fe9585
Create Date: 2026-10-19 06:00:33.644145

The building profile (Section B contacts and the LCP sheets) belongs to the location rather than
to each yearly assessment. Each location takes the rows of its most recent assessment that has
any; the old per-assessment tables are then dropped. These tables were never released, so this
expands and contracts in one step.

MySQL commits DDL immediately, so a failed run can't roll back. Every step therefore checks what
is already there, and the migration can be run again on a database that a failed run left
half-way (new tables created, old ones still present). Tables are dropped directly: MySQL refuses
to drop an index that a foreign key still uses, and dropping the table removes its indexes.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '1c22a03d930d'
down_revision = '6583d0fe9585'
branch_labels = None
depends_on = None

CONTACT_COLUMNS = ("kind", "seq", "name", "phone", "group_name", "floor", "address")
OCCUPANT_COLUMNS = (
    "seq", "floor", "directorate", "unit_name", "company", "employee_count", "disabled_count",
    "pregnant_count", "pregnant_due_dates", "shift_work", "shift_times", "mtd", "has_bcp",
    "alternate_site", "remarks",
)
TEAM_COLUMNS = ("seq", "team", "role", "name", "mobile", "home_phone")
CALL_TREE_COLUMNS = ("level", "seq", "caller", "contact_name", "division", "mobile", "home_phone")

# (old per-assessment table, new per-location table, columns)
MOVES = (
    ("ra_contacts", "ra_location_contacts", CONTACT_COLUMNS),
    ("ra_occupant_units", "ra_location_occupants", OCCUPANT_COLUMNS),
    ("ra_recovery_team_members", "ra_location_recovery_team", TEAM_COLUMNS),
    ("ra_call_tree_entries", "ra_location_call_tree", CALL_TREE_COLUMNS),
)


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _is_empty(table: str) -> bool:
    return op.get_bind().execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar() == 0


def _create_location_tables():
    existing = _tables()
    if 'ra_location_contacts' not in existing:
        op.create_table('ra_location_contacts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('phone', sa.String(length=255), nullable=True),
        sa.Column('group_name', sa.String(length=255), nullable=True),
        sa.Column('floor', sa.String(length=32), nullable=True),
        sa.Column('address', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['location_id'], ['ra_locations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_location_contacts_location_id', 'ra_location_contacts', ['location_id'])

    if 'ra_location_occupants' not in existing:
        op.create_table('ra_location_occupants',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('floor', sa.String(length=64), nullable=True),
        sa.Column('directorate', sa.String(length=255), nullable=True),
        sa.Column('unit_name', sa.String(length=500), nullable=False),
        sa.Column('company', sa.String(length=255), nullable=True),
        sa.Column('employee_count', sa.Integer(), nullable=True),
        sa.Column('disabled_count', sa.Integer(), nullable=True),
        sa.Column('pregnant_count', sa.Integer(), nullable=True),
        sa.Column('pregnant_due_dates', sa.Text(), nullable=True),
        sa.Column('shift_work', sa.Boolean(), nullable=True),
        sa.Column('shift_times', sa.String(length=255), nullable=True),
        sa.Column('mtd', sa.String(length=64), nullable=True),
        sa.Column('has_bcp', sa.Boolean(), nullable=True),
        sa.Column('alternate_site', sa.Boolean(), nullable=True),
        sa.Column('remarks', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['location_id'], ['ra_locations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_location_occupants_location_id', 'ra_location_occupants', ['location_id'])

    if 'ra_location_recovery_team' not in existing:
        op.create_table('ra_location_recovery_team',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('team', sa.String(length=32), nullable=False),
        sa.Column('role', sa.String(length=255), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('mobile', sa.String(length=255), nullable=True),
        sa.Column('home_phone', sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(['location_id'], ['ra_locations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_location_recovery_team_location_id', 'ra_location_recovery_team', ['location_id'])

    if 'ra_location_call_tree' not in existing:
        op.create_table('ra_location_call_tree',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('level', sa.SmallInteger(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('caller', sa.String(length=255), nullable=True),
        sa.Column('contact_name', sa.String(length=255), nullable=False),
        sa.Column('division', sa.String(length=255), nullable=True),
        sa.Column('mobile', sa.String(length=255), nullable=True),
        sa.Column('home_phone', sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(['location_id'], ['ra_locations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_location_call_tree_location_id', 'ra_location_call_tree', ['location_id'])


def _create_assessment_tables():
    existing = _tables()
    if 'ra_contacts' not in existing:
        op.create_table('ra_contacts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('assessment_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('phone', sa.String(length=255), nullable=True),
        sa.Column('group_name', sa.String(length=255), nullable=True),
        sa.Column('floor', sa.String(length=32), nullable=True),
        sa.Column('address', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['assessment_id'], ['ra_assessments.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_contacts_assessment_id', 'ra_contacts', ['assessment_id'])

    if 'ra_occupant_units' not in existing:
        op.create_table('ra_occupant_units',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('assessment_id', sa.Integer(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('floor', sa.String(length=64), nullable=True),
        sa.Column('directorate', sa.String(length=255), nullable=True),
        sa.Column('unit_name', sa.String(length=500), nullable=False),
        sa.Column('company', sa.String(length=255), nullable=True),
        sa.Column('employee_count', sa.Integer(), nullable=True),
        sa.Column('disabled_count', sa.Integer(), nullable=True),
        sa.Column('pregnant_count', sa.Integer(), nullable=True),
        sa.Column('pregnant_due_dates', sa.Text(), nullable=True),
        sa.Column('shift_work', sa.Boolean(), nullable=True),
        sa.Column('shift_times', sa.String(length=255), nullable=True),
        sa.Column('mtd', sa.String(length=64), nullable=True),
        sa.Column('has_bcp', sa.Boolean(), nullable=True),
        sa.Column('alternate_site', sa.Boolean(), nullable=True),
        sa.Column('remarks', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['assessment_id'], ['ra_assessments.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_occupant_units_assessment_id', 'ra_occupant_units', ['assessment_id'])

    if 'ra_recovery_team_members' not in existing:
        op.create_table('ra_recovery_team_members',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('assessment_id', sa.Integer(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('team', sa.String(length=32), nullable=False),
        sa.Column('role', sa.String(length=255), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('mobile', sa.String(length=255), nullable=True),
        sa.Column('home_phone', sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(['assessment_id'], ['ra_assessments.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_recovery_team_members_assessment_id', 'ra_recovery_team_members', ['assessment_id'])

    if 'ra_call_tree_entries' not in existing:
        op.create_table('ra_call_tree_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('assessment_id', sa.Integer(), nullable=False),
        sa.Column('level', sa.SmallInteger(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('caller', sa.String(length=255), nullable=True),
        sa.Column('contact_name', sa.String(length=255), nullable=False),
        sa.Column('division', sa.String(length=255), nullable=True),
        sa.Column('mobile', sa.String(length=255), nullable=True),
        sa.Column('home_phone', sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(['assessment_id'], ['ra_assessments.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_ra_call_tree_entries_assessment_id', 'ra_call_tree_entries', ['assessment_id'])


def upgrade():
    _create_location_tables()
    existing = _tables()
    for old, new, columns in MOVES:
        if old not in existing or not _is_empty(new):
            continue  # already copied by an earlier, interrupted run
        cols = ", ".join(columns)
        picked = ", ".join(f"o.{c}" for c in columns)
        # Per location, the most recent assessment that has rows in this table.
        op.execute(sa.text(f"""
            INSERT INTO {new} (location_id, {cols})
            SELECT a.location_id, {picked}
            FROM {old} o JOIN ra_assessments a ON a.id = o.assessment_id
            WHERE a.id = (
                SELECT a2.id FROM ra_assessments a2
                WHERE a2.location_id = a.location_id
                  AND EXISTS (SELECT 1 FROM {old} o2 WHERE o2.assessment_id = a2.id)
                ORDER BY a2.period_year DESC, a2.id DESC
                LIMIT 1
            )
        """))
    for old, _new, _columns in MOVES:
        if old in existing:
            op.drop_table(old)


def downgrade():
    _create_assessment_tables()
    existing = _tables()
    for old, new, columns in MOVES:
        if new not in existing or not _is_empty(old):
            continue
        cols = ", ".join(columns)
        picked = ", ".join(f"n.{c}" for c in columns)
        # Back onto each location's most recent assessment.
        op.execute(sa.text(f"""
            INSERT INTO {old} (assessment_id, {cols})
            SELECT (
                SELECT a.id FROM ra_assessments a WHERE a.location_id = n.location_id
                ORDER BY a.period_year DESC, a.id DESC LIMIT 1
            ), {picked}
            FROM {new} n
            WHERE EXISTS (SELECT 1 FROM ra_assessments a WHERE a.location_id = n.location_id)
        """))
    for _old, new, _columns in MOVES:
        if new in existing:
            op.drop_table(new)
