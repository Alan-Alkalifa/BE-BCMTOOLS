"""Submit a BIA: the BCM Coordinator ("Prepared by") finishes the draft and sends it on.

Only a complete draft is submitted (the same check as the Excel upload). It becomes `in_approval`
and waits for the first assigned approver in its saved configuration. Each configured
sign-off is recorded, with the coordinator's already signed.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff, User
from ..scca.workdays import now_utc
from . import activity, approval, assessments, completeness, config, period, windows


def assignments(
    bia: BiancaAssessment, cfg=None, *, enforce_sod: bool = True
) -> tuple[dict, list[str]]:
    cfg = cfg or config.load(bia)
    selected, problems = {}, []
    blocked = approval.participant_ids(bia) if enforce_sod else set()
    for step in cfg.SIGNOFF_STEPS[1:]:
        user_id = (bia.signoff_users or {}).get(step["code"])
        if step["signer_mode"] == "fixed":
            user_id = step["user_id"]
        elif step["signer_mode"] == "default":
            user_id = user_id or step["user_id"]
        if not user_id:
            if step["required"]:
                problems.append(f"Choose the signer for {step['title']}.")
        elif problem := config.signer_problem(user_id, step.get("bcm_role")):
            problems.append(f"{step['title']}: {problem}")
        elif user_id in blocked:
            problems.append(f"{step['title']}: {approval.PARTICIPANT_SIGNER_ERROR}")
        selected[step["code"]] = user_id
    return selected, problems


def submit(
    bia: BiancaAssessment, user: User, *, enforce_sod: bool = True, check_period: bool = True
) -> BiancaAssessment:
    """`check_period=False`: seeded demo BIAs (one BIA a Group a period, period.py)."""
    if not assessments.is_owner(bia, user):
        raise Conflict("Only the BCM Coordinator who made this BIA submits it.")
    if bia.status != "draft":
        raise Conflict("Only a draft can be submitted.")
    windows.ensure_editable(bia)
    if check_period:
        period.check(bia)  # one BIA a Group a period
    cfg = config.load(bia)
    selected, signer_problems = assignments(bia, cfg, enforce_sod=enforce_sod)
    missing = completeness.problems(bia) + signer_problems
    if missing:
        shown = "; ".join(missing[:3]) + (
            f"; and {len(missing) - 3} more" if len(missing) > 3 else ""
        )
        raise ValidationFailed({"bia": f"The BIA isn't complete: {shown}"})
    now = now_utc()
    bia.signoffs.clear()
    db.session.flush()
    pending_role = next(step["code"] for step in cfg.SIGNOFF_STEPS[1:] if selected[step["code"]])
    for role in cfg.SIGNOFF_ROLES:
        first = role == cfg.SIGNOFF_ROLES[0]
        signer_id = user.id if first else selected[role]
        signer = db.session.get(User, signer_id) if signer_id else None
        bia.signoffs.append(
            BiancaSignoff(
                role=role,
                user_id=signer_id,
                name=signer.display_name if signer else None,
                designation=signer.job_title if signer else None,
                status="approved" if first else "pending" if signer else None,
                decided_at=now if first else None,
                pending_since=now if role == pending_role else None,
            )
        )
    prev_status = bia.status
    bia.status = "in_approval"
    bia.pending_role = pending_role
    bia.submitted_at = now
    bia.updated_by_id = user.id
    bia.events.append(
        BiancaApprovalEvent(action="submitted", role=cfg.SIGNOFF_ROLES[0], actor_id=user.id)
    )
    activity.record(
        "submitted",
        bia,
        user,
        role=pending_role,
        status_from=prev_status,
        status_to=bia.status,
    )
    db.session.flush()
    first = next((s for s in bia.signoffs if s.role == pending_role), None)
    if first is not None:
        approval.notify_turn(bia, first, cfg)
    return bia
