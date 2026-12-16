"""The existing mitigation note has its own text

ra_formula_versions.mitigation_note_en: the help line under Existing mitigation measures on an
assessment's Hazards tab (RA configuration > Statements and notes), per version like the other
texts. NULL uses the default. Expand only: one nullable column.

The rule changes with it: existing mitigation measures are needed only when both the probability
and the impact of the risk are 2 or more (the gross risk; a branch's only risk is its residual).
Drafts are recounted under the new rule, as d7f3b9a2c5e8 did for the old one, so a draft whose
hazards are now all rated reads as complete without being saved again. Approved and in-approval
RAs are complete already. Safe to run again.

Revision ID: 4e696b0f0370
Revises: 30f7dfc5a8fc
Create Date: 2026-12-15 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "4e696b0f0370"
down_revision = "30f7dfc5a8fc"
branch_labels = None
depends_on = None

TABLE = "ra_formula_versions"
COLUMN = "mitigation_note_en"


def _has_column() -> bool | None:
    """None without the table (nothing to change)."""
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return None
    return COLUMN in {column["name"] for column in inspector.get_columns(TABLE)}


INPUTS = {
    "head_office": (
        "historical", "probability", "monetary", "human", "reputation", "infrastructure",
        "residual_probability", "residual_monetary", "residual_human", "residual_reputation",
        "residual_infrastructure",
    ),
    "branch": (
        "historical", "probability", "residual_monetary", "residual_human",
        "residual_reputation", "residual_infrastructure",
    ),
}  # fmt: skip
# The risk whose ratings decide: (level, probability, impact) of the stored rating row.
RISK = {
    "head_office": ("r.gross_level", "r.gross_probability", "r.gross_impact"),
    "branch": ("r.residual_level", "r.residual_probability", "r.residual_impact"),
}
# Each pair rated on one side only (N/A on the other) is an open issue too.
PAIRS = {
    "head_office": (
        ("r.gross_probability", "r.gross_impact"),
        ("r.residual_probability", "r.residual_impact"),
    ),
    "branch": (("r.residual_probability", "r.residual_impact"),),
}
BLANK = "(r.mitigation IS NULL OR TRIM(r.mitigation) = '')"


def _recount() -> None:
    """rated_count and, when every hazard now counts, calculated_at of every draft. The SQL is
    built only from the constants above; the kind is a bound parameter."""
    for kind, inputs in INPUTS.items():
        level, probability, impact = RISK[kind]
        conditions = [f"r.{name} IS NOT NULL" for name in inputs]
        needs = f"{level} IS NOT NULL AND {probability} >= 2 AND {impact} >= 2"
        conditions.append(f"NOT ({needs} AND {BLANK})")
        conditions += [
            f"NOT ({p} IS NOT NULL AND {i} IS NOT NULL AND ({p} = 0) <> ({i} = 0))"
            for p, i in PAIRS[kind]
        ]
        drafts = (
            " WHERE status = 'draft' AND formula_version_id IN ("
            " SELECT id FROM ra_formula_versions WHERE kind = :kind)"
        )
        op.execute(
            sa.text(
                "UPDATE ra_assessments SET rated_count = ("  # noqa: S608
                " SELECT COUNT(*) FROM ra_ratings r"
                f" WHERE r.assessment_id = ra_assessments.id AND {' AND '.join(conditions)}"
                f"){drafts}"
            ).bindparams(kind=kind)
        )
        op.execute(
            sa.text(
                "UPDATE ra_assessments SET calculated_at = CURRENT_TIMESTAMP"  # noqa: S608
                f"{drafts} AND calculated_at IS NULL AND rated_count >= ("
                " SELECT COUNT(*) FROM ra_hazards h"
                " WHERE h.formula_version_id = ra_assessments.formula_version_id)"
            ).bindparams(kind=kind)
        )


def upgrade():
    if _has_column() is False:
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))
    if _has_column() is not None:
        _recount()


def downgrade():
    # The recount stays: the earlier rule's counts come back as each draft is saved.
    if _has_column():
        op.drop_column(TABLE, COLUMN)
