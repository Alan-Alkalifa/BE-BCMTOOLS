"""Drop the "After an incident" reason for assessment

RAs with reason `after_incident` become `structural_change` (the reason for an unplanned
reassessment). Their renewal date stays: it was one year after the assessment date, which a
Structural change allows.

Revision ID: c8e4a2f6d1b3
Revises: b6d2f8a4c1e7
Create Date: 2026-10-28 17:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "c8e4a2f6d1b3"
down_revision = "b6d2f8a4c1e7"
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execute(
        sa.text(
            "UPDATE ra_assessments SET reason = 'structural_change' WHERE reason = 'after_incident'"
        )
    )


def downgrade():
    # The RAs that were After an incident can't be told apart from other structural changes.
    pass
