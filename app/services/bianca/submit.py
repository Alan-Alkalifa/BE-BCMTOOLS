"""Submit a BIA: the BCM Coordinator ("Dibuat oleh") finishes the draft and sends it on.

Only a complete draft is submitted (the same check as the Excel upload). It becomes `in_approval`
and waits for the first approver (`group_head`); the four sign-off boxes are made, the
coordinator's already signed. Who the approvers are and how they decide is the approval step.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff, User
from ...models.bianca import constants as c
from ..scca.workdays import now_utc
from . import assessments, completeness


def submit(bia: BiancaAssessment, user: User) -> BiancaAssessment:
    if not assessments.is_owner(bia, user):
        raise Conflict("Only the BCM Coordinator who made this BIA submits it.")
    if bia.status != "draft":
        raise Conflict("Only a draft can be submitted.")
    missing = completeness.problems(bia)
    if missing:
        shown = "; ".join(missing[:3]) + (
            f"; and {len(missing) - 3} more" if len(missing) > 3 else ""
        )
        raise ValidationFailed({"bia": f"The BIA isn't complete: {shown}"})
    now = now_utc()
    bia.signoffs.clear()
    db.session.flush()
    for role in c.SIGNOFF_ROLES:
        first = role == c.SIGNOFF_ROLES[0]
        bia.signoffs.append(
            BiancaSignoff(
                role=role,
                user_id=user.id if first else None,
                name=user.display_name if first else None,
                status="approved" if first else "pending",
                decided_at=now if first else None,
                pending_since=now if role == c.SIGNOFF_ROLES[1] else None,
            )
        )
    bia.status = "in_approval"
    bia.pending_role = c.SIGNOFF_ROLES[1]
    bia.submitted_at = now
    bia.updated_by_id = user.id
    bia.events.append(
        BiancaApprovalEvent(action="submitted", role=c.SIGNOFF_ROLES[0], actor_id=user.id)
    )
    db.session.flush()
    return bia
