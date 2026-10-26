"""The RA sign-off workflow.

draft --submit--> in_signoff --approve (each role, in order)--> approved
             <--return (with a comment)--

- A draft is editable. Each sign-off role gets a BCM Tools user before submitting. Prepared by
  is the LIC and Reviewed by the LICOM picked on the assessment (TEAM_SIGNOFF_ROLES); the other
  roles are picked on the Sign-off tab.
- Submitting needs a complete assessment (every hazard rated without open issues) and a signer
  for every role. It locks the assessment and clears earlier approvals.
- Only the signer of the current role (or someone with ra.manage, on their behalf) approves
  it; the next role is then up. The last approval makes the assessment approved.
- The current signer (or someone with ra.manage) can return it to draft with a comment;
  ra.manage can also return an approved assessment. Approvals start over after the next
  submission.
"""

from datetime import UTC, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaSignoff, RaSignoffEvent, User
from ...models.ra import KIND_SIGNOFF_ROLES, TEAM_SIGNOFF_ROLES
from ..common import reject_duplicates
from .access import is_manager

LOCKED = {
    "in_signoff": "This assessment is in sign-off. The current signer can return it for changes.",
    "approved": "This assessment is approved and can no longer be changed.",
}


class NotAllowed(Exception):
    """The user may not take this sign-off action (403)."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def roles_of(assessment: RaAssessment) -> tuple[str, ...]:
    return KIND_SIGNOFF_ROLES[assessment.formula_version.kind]


def ensure_draft(assessment: RaAssessment) -> None:
    if assessment.status != "draft":
        raise ValidationFailed({"status": LOCKED[assessment.status]})


def signoff(assessment: RaAssessment, role: str) -> RaSignoff | None:
    return next((row for row in assessment.signoffs if row.role == role), None)


def assign(assessment: RaAssessment, items) -> None:
    """Set who signs each role sent; the designation is the signer's job title. Draft only."""
    ensure_draft(assessment)
    reject_duplicates("signoffs", [item.role for item in items])
    roles = roles_of(assessment)
    errors = {}
    signers = {}
    for item in items:
        if item.role not in roles:
            errors[f"signoffs.{item.role}"] = "Not a sign-off role of this assessment."
        elif item.role in TEAM_SIGNOFF_ROLES:
            member = "LIC" if TEAM_SIGNOFF_ROLES[item.role] == "lic_user" else "LICOM"
            errors[f"signoffs.{item.role}"] = f"Signed by the {member}: change the {member}."
        elif item.signer_id is not None:
            signers[item.role] = db.session.get(User, item.signer_id)
            if signers[item.role] is None:
                errors[f"signoffs.{item.role}.signer_id"] = "Choose a BCM Tools user."
    if errors:
        raise ValidationFailed(errors)

    for item in items:
        row = signoff(assessment, item.role)
        if row is None:
            row = RaSignoff(role=item.role)
            assessment.signoffs.append(row)
        if "signer_id" in item.model_fields_set:
            _set_signer(row, signers.get(item.role))


def _set_signer(row: RaSignoff, signer: User | None) -> None:
    row.signer = signer
    row.name = signer.display_name if signer else None
    row.designation = signer.job_title if signer else None


def follow_team(assessment: RaAssessment) -> None:
    """Prepared by is signed by the LIC, Reviewed by by the LICOM (draft only)."""
    for role, member in TEAM_SIGNOFF_ROLES.items():
        user = getattr(assessment, member)
        if user is None or role not in roles_of(assessment):
            continue  # an older assessment without a picked user keeps its signer
        row = signoff(assessment, role)
        if row is None:
            row = RaSignoff(role=role)
            assessment.signoffs.append(row)
        if row.signer is not user:
            _set_signer(row, user)


def copy_signers(assessment: RaAssessment, source: RaAssessment) -> None:
    """Keep last cycle's signers; their approvals don't carry over."""
    roles = roles_of(assessment)
    for row in source.signoffs:
        if row.role in roles and row.signer is not None:
            copy = RaSignoff(role=row.role, signer=row.signer, name=row.signer.display_name)
            copy.designation = row.signer.job_title
            assessment.signoffs.append(copy)


def submit(assessment: RaAssessment, complete: bool, user: User | None) -> None:
    ensure_draft(assessment)
    errors = {}
    if not complete:
        errors["status"] = "Rate every hazard without open issues before submitting."
    location = assessment.location
    if location is not None and not (
        location.approval_status == "approved" or location.approval_action == "deactivate"
    ):
        noun = "branch" if location.kind == "branch" else "building"
        errors["location_id"] = (
            f"The {noun} is waiting for approval. Submit this RA once someone approves it."
            if location.approval_status == "pending"
            else f"The {noun} was rejected. Fix it and submit it for approval first."
        )
    for role in roles_of(assessment):
        row = signoff(assessment, role)
        if row is None or row.signer is None:
            errors[f"signoffs.{role}"] = "Choose who signs this role."
    if errors:
        raise ValidationFailed(errors)

    for row in assessment.signoffs:
        _clear_approval(row)
    assessment.status = "in_signoff"
    assessment.current_signoff_role = roles_of(assessment)[0]
    assessment.submitted_at = _now()
    assessment.submitted_by = user
    assessment.approved_at = None
    assessment.returned_at = assessment.returned_by = assessment.returned_comment = None
    _event(assessment, "submitted", None, user, None)
    db.session.commit()


def can_approve(assessment: RaAssessment, user: User | None, permissions) -> bool:
    if assessment.status != "in_signoff" or user is None:
        return False
    row = signoff(assessment, assessment.current_signoff_role)
    signer_id = row.signer_id if row else None
    return is_manager(permissions) or signer_id == user.id


def can_return(assessment: RaAssessment, user: User | None, permissions) -> bool:
    if assessment.status == "approved":
        return user is not None and is_manager(permissions)
    return can_approve(assessment, user, permissions)


def approve(assessment, comment: str | None, user: User | None, permissions) -> None:
    if not can_approve(assessment, user, permissions):
        raise NotAllowed
    role = assessment.current_signoff_role
    row = signoff(assessment, role)
    now = _now()
    row.approved_at = now
    row.signed_on = now.date()
    row.approved_by = user
    row.comment = comment
    _event(assessment, "approved", role, user, comment)

    order = roles_of(assessment)
    following = order[order.index(role) + 1 :]
    if following:
        assessment.current_signoff_role = following[0]
    else:
        assessment.status = "approved"
        assessment.current_signoff_role = None
        assessment.approved_at = now
    db.session.commit()


def return_to_draft(assessment, comment: str, user: User | None, permissions) -> None:
    if not can_return(assessment, user, permissions):
        raise NotAllowed
    role = assessment.current_signoff_role
    for row in assessment.signoffs:
        _clear_approval(row)
    assessment.status = "draft"
    assessment.current_signoff_role = None
    assessment.approved_at = None
    assessment.returned_at = _now()
    assessment.returned_by = user
    assessment.returned_comment = comment
    _event(assessment, "returned", role, user, comment)
    db.session.commit()


def awaiting(assessment: RaAssessment) -> RaSignoff | None:
    if assessment.status != "in_signoff":
        return None
    return signoff(assessment, assessment.current_signoff_role)


def _clear_approval(row: RaSignoff) -> None:
    row.approved_at = row.signed_on = row.approved_by = row.comment = None
    # The reminder clock starts again when the assessment is (re)submitted.
    row.reminders_sent, row.last_reminded_at, row.escalated_at = 0, None, None


def _event(assessment, action: str, role: str | None, user: User | None, comment: str | None):
    assessment.signoff_events.append(
        RaSignoffEvent(action=action, role=role, user=user, comment=comment, created_at=_now())
    )
