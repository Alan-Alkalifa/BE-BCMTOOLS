"""RA: a hazard counts as rated only without open issues; recount the drafts

A hazard with every rating given but no existing mitigation (where the workbook asks for one)
no longer counts as rated. Approved and in-approval RAs are complete, so only drafts change.
The recount below follows the mitigation rule; any other open issue (a probability rated N/A
on one side only) is picked up the next time the draft is saved.

Revision ID: d7f3b9a2c5e8
Revises: c6e2a8f4b1d7
Create Date: 2026-11-10 14:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d7f3b9a2c5e8"
down_revision = "c6e2a8f4b1d7"
branch_labels = None
depends_on = None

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
# Where the workbook asks for the existing mitigation: HO for a gross risk other than 1 x 1,
# branches for every applicable hazard.
NEEDS_MITIGATION = {
    "head_office": "r.gross_level IS NOT NULL AND NOT (r.gross_probability = 1 AND r.gross_impact = 1)",
    "branch": "r.residual_level IS NOT NULL",
}
BLANK = "(r.mitigation IS NULL OR TRIM(r.mitigation) = '')"


def _recount(with_mitigation: bool) -> None:
    for kind, inputs in INPUTS.items():
        conditions = [f"r.{name} IS NOT NULL" for name in inputs]
        if with_mitigation:
            conditions.append(f"NOT ({NEEDS_MITIGATION[kind]} AND {BLANK})")
        op.execute(
            sa.text(
                "UPDATE ra_assessments SET rated_count = ("
                " SELECT COUNT(*) FROM ra_ratings r"
                f" WHERE r.assessment_id = ra_assessments.id AND {' AND '.join(conditions)}"
                ") WHERE status = 'draft' AND formula_version_id IN ("
                " SELECT id FROM ra_formula_versions WHERE kind = :kind)"
            ).bindparams(kind=kind)
        )


def upgrade():
    _recount(with_mitigation=True)


def downgrade():
    _recount(with_mitigation=False)
