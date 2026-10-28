"""The RA sign-off workflow.

draft --submit--> in_signoff --approve (each role, in order)--> approved
             <--return (with a comment)--

- A draft is editable. Each sign-off role gets a BCM Tools user before submitting. Prepared by
  is the LIC and Reviewed by the LICOM picked on the assessment (TEAM_SIGNOFF_ROLES); the other
  roles are picked on the Sign-off tab.
- Submitting needs a complete assessment (every hazard rated without open issues) and a signer
  for every role. It locks the assessment and clears earlier approvals.
- Only the signer of the current role approves it; the next role is then up. The last
  approval makes the assessment approved.
- BCM (ra.manage), as SCCA's BCM board: changes the signer of the waiting step (with a reason;
  the new signer is emailed and the reminder clock starts again), or approves the step on the
  signer's behalf when they approved outside BCM Tools (with a reason and the evidence, their
  email or memo, kept with the RA; the signer is emailed).
- The current signer (or someone with ra.manage) can return it to draft with a comment;
  ra.manage can also return an approved assessment. Approvals start over after the next
  submission.
"""

import hashlib
from datetime import UTC, datetime

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaAttachment, RaSignoff, RaSignoffEvent, User
from ...models.ra import KIND_SIGNOFF_ROLES, TEAM_SIGNOFF_ROLES
from ...models.scca import ATTACHMENT_MAX_BYTES, ATTACHMENT_TYPES
from ..admin import audit
from ..common import reject_duplicates
from ..scca.approval import sniff
from . import notifications
from .access import is_manager, signer_problem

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
            problem = signer_problem(signers[item.role], assessment.formula_version.kind)
            if problem:
                errors[f"signoffs.{item.role}.signer_id"] = problem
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


def can_approve(assessment: RaAssessment, user: User | None, permissions=None) -> bool:
    """The signer of the waiting step approves it (BCM approves on their behalf instead)."""
    row = awaiting(assessment)
    return user is not None and row is not None and row.signer_id == user.id


def can_act_for_signer(assessment: RaAssessment, user: User | None, permissions) -> bool:
    """BCM changes the signer of the waiting step or approves it on the signer's behalf."""
    kind = assessment.formula_version.kind
    return user is not None and awaiting(assessment) is not None and is_manager(permissions, kind)


def can_return(assessment: RaAssessment, user: User | None, permissions) -> bool:
    if assessment.status == "approved":
        return user is not None and is_manager(permissions, assessment.formula_version.kind)
    return can_approve(assessment, user) or can_act_for_signer(assessment, user, permissions)


def approve(assessment, comment: str | None, user: User | None, permissions) -> None:
    if not can_approve(assessment, user, permissions):
        raise NotAllowed
    row = signoff(assessment, assessment.current_signoff_role)
    now = _record_approval(assessment, row, user, comment)
    _event(assessment, "approved", row.role, user, comment)
    _advance(assessment, now)
    db.session.commit()


def _clean(text: str | None) -> str:
    return (text or "").strip()


def _waiting_step(assessment: RaAssessment, actor: User | None, permissions) -> RaSignoff:
    if not can_act_for_signer(assessment, actor, permissions):
        raise NotAllowed
    return awaiting(assessment)


def change_signer(
    assessment: RaAssessment, actor: User | None, user_id: int | None, reason: str | None,
    permissions,
) -> bool:  # fmt: skip
    """Hand the waiting step to another user (e.g. the signer is on leave). Returns whether
    the email to the new signer was sent."""
    row = _waiting_step(assessment, actor, permissions)
    errors = {}
    target = db.session.get(User, user_id) if user_id else None
    if target is None:
        errors["user_id"] = "Pick the new signer."
    elif target.id == row.signer_id:
        errors["user_id"] = "This user already signs the step."
    elif problem := signer_problem(target, assessment.formula_version.kind):
        errors["user_id"] = problem.replace("Choose", "Pick")
    reason = _clean(reason)
    if not reason:
        errors["reason"] = "Say why the step moves to someone else."
    if errors:
        raise ValidationFailed(errors)
    previous = row.signer
    _set_signer(row, target)
    # The reminder clock starts again for the new signer.
    row.reminders_sent, row.last_reminded_at, row.escalated_at = 0, None, None
    _event(assessment, "reassigned", row.role, actor, reason, for_user=previous, to_user=target)
    audit.record(
        "ra.signer_changed",
        actor,
        target=assessment,
        detail={
            "role": row.role,
            "from": previous.display_name if previous else None,
            "to": target.display_name,
            "reason": reason,
        },
    )
    db.session.commit()
    return notifications.signer_changed(assessment, target, previous, actor, reason)


def store_attachment(
    assessment: RaAssessment, actor: User | None, filename: str, data: bytes
) -> RaAttachment:
    """Check the evidence by its content (not only its name) and keep it with the RA."""
    if not data:
        raise ValidationFailed({"file": "Attach the evidence: the signer's email or memo."})
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff(data, filename)
    if content_type is None:
        raise ValidationFailed({"file": "Use a PDF, PNG, JPG, Outlook .msg or .eml file."})
    attachment = RaAttachment(
        assessment_id=assessment.id,
        purpose="on_behalf_evidence",
        filename=(filename or f"evidence.{ATTACHMENT_TYPES[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by=actor,
        created_at=_now(),
    )
    db.session.add(attachment)
    db.session.flush()
    return attachment


def approve_on_behalf(
    assessment: RaAssessment, actor: User | None, reason: str | None, filename: str,
    data: bytes, permissions,
) -> bool:  # fmt: skip
    """Approve the waiting step for its signer, who approved outside BCM Tools, with a reason
    and the evidence. Returns whether the email to the signer was sent."""
    row = _waiting_step(assessment, actor, permissions)
    if actor is not None and row.signer_id == actor.id:
        raise ValidationFailed({"form": "You sign this step: approve it on the Sign-off tab."})
    reason = _clean(reason)
    if not reason:
        raise ValidationFailed({"reason": "Say how the signer approved (e.g. by email on 12 Oct)."})
    attachment = store_attachment(assessment, actor, filename, data)
    signer = row.signer
    now = _record_approval(assessment, row, actor, reason)
    row.evidence = attachment
    _event(assessment, "approved", row.role, actor, reason, for_user=signer, attachment=attachment)
    audit.record(
        "ra.approved_on_behalf",
        actor,
        target=assessment,
        detail={
            "role": row.role,
            "signer": signer.display_name if signer else None,
            "reason": reason,
            "attachment_name": attachment.filename,
            "attachment_sha256": attachment.sha256,
        },
    )
    role = row.role
    _advance(assessment, now)
    db.session.commit()
    return notifications.approved_on_behalf(assessment, role, signer, actor, reason)


def _record_approval(assessment, row: RaSignoff, user: User | None, comment) -> datetime:
    now = _now()
    row.approved_at = now
    row.signed_on = now.date()
    row.approved_by = user
    row.comment = comment
    return now


def _advance(assessment: RaAssessment, now: datetime) -> None:
    """The next role is up; after the last one the assessment is approved."""
    order = roles_of(assessment)
    following = order[order.index(assessment.current_signoff_role) + 1 :]
    if following:
        assessment.current_signoff_role = following[0]
    else:
        assessment.status = "approved"
        assessment.current_signoff_role = None
        assessment.approved_at = now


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
    row.approved_at = row.signed_on = row.approved_by = row.comment = row.evidence = None
    # The reminder clock starts again when the assessment is (re)submitted.
    row.reminders_sent, row.last_reminded_at, row.escalated_at = 0, None, None


def _event(
    assessment, action: str, role: str | None, user: User | None, comment: str | None, **extra
):
    assessment.signoff_events.append(
        RaSignoffEvent(
            action=action, role=role, user=user, comment=comment, created_at=_now(), **extra
        )
    )
