"""Who may sign an SCCA step, and the live default and fixed signers (picked on
Administration > SCCA configuration > Sign-off steps).

A step's signer mode comes from the SCCA's configuration version:
- chosen: the assessor picks the signer;
- default: the live default signer is filled in on a new SCCA and the assessor may change it;
- fixed: the live fixed signer signs; it is set at Submit and nobody on the SCCA can change it.
  If the fixed signer is away, BCM reassigns the step (approval.reassign).
"""

from __future__ import annotations

from datetime import UTC, datetime

from ...extensions import db
from ...models import SccaSignoff, SccaStepSigner, User
from ..admin import rbac
from .access import editor_ids


def can_take_part(user: User) -> bool:
    """Contributors and signers must be active and hold `scca.access`."""
    return bool(user.is_active) and "scca.access" in rbac.permission_codes(user)


def role_codes(user: User) -> set[str]:
    return {role.code for role in user.roles}


def signer_problem(step, user: User, cfg=None) -> str | None:
    """Why `user` can't sign `step` (a config.Step), or None."""
    from .assessments import NO_ACCESS

    if not can_take_part(user):
        return NO_ACCESS
    if step is not None and step.signer_roles and not (role_codes(user) & set(step.signer_roles)):
        names = ", ".join(step.signer_roles)
        return f"{step.title} is signed by a user with the role {names}."
    return None


def live_signers() -> dict[str, SccaStepSigner]:
    return {row.step_code: row for row in db.session.scalars(db.select(SccaStepSigner))}


def live_signer(step_code: str) -> User | None:
    row = db.session.scalars(db.select(SccaStepSigner).filter_by(step_code=step_code)).first()
    return row.user if row is not None else None


def set_live_signer(step_code: str, user: User | None, actor: User | None) -> SccaStepSigner:
    row = db.session.scalars(db.select(SccaStepSigner).filter_by(step_code=step_code)).first()
    if row is None:
        row = SccaStepSigner(step_code=step_code)
        db.session.add(row)
    row.user = user
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    return row


def comments_all_tabs(step) -> bool:
    """Whether the signer of this step comments on every tab: the live setting, else the
    step's flag in the SCCA's configuration version."""
    if step is None:
        return False
    row = db.session.scalars(db.select(SccaStepSigner).filter_by(step_code=step.code)).first()
    if row is not None and row.comments_all_tabs is not None:
        return bool(row.comments_all_tabs)
    return bool(step.comments_all_tabs)


def set_comments_all_tabs(step_code: str, value: bool, actor: User | None) -> SccaStepSigner:
    row = db.session.scalars(db.select(SccaStepSigner).filter_by(step_code=step_code)).first()
    if row is None:
        row = SccaStepSigner(step_code=step_code)
        db.session.add(row)
    row.comments_all_tabs = value
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    return row


def fill(row: SccaSignoff, user: User | None) -> None:
    """Put `user` on the sign-off row with their directory profile (kept for the reports)."""
    if user is None or row.user_id != user.id:
        row.status, row.decided_at, row.decision_note = None, None, None
    row.user = user
    row.name = (user.display_name or user.email) if user else None
    row.designation = user.job_title if user else None
    row.sub_dir = (user.sub_directorate or user.department) if user else None


def prefill(assessment, cfg) -> None:
    """Fill the default and fixed steps of a new SCCA with the live signers (when they may
    sign). Steps that already have a signer keep it, except fixed steps. A default signer who
    is the SCCA's assessor or contributor is left out (nobody signs their own SCCA); a fixed
    one is kept and stops Submit with a message (approval.submit_problems)."""
    live = live_signers()
    rows = {row.role: row for row in assessment.signoffs}
    editors = editor_ids(assessment)
    for step in cfg.steps:
        if step.signer_mode == "chosen":
            continue
        setting = live.get(step.code)
        user = setting.user if setting is not None else None
        row = rows.get(step.code)
        if step.signer_mode == "default" and row is not None and row.user_id is not None:
            continue
        if step.signer_mode == "default" and user is not None and user.id in editors:
            continue  # nobody signs their own SCCA: the assessor picks someone else
        if user is None or signer_problem(step, user) is not None:
            if step.signer_mode == "fixed" and row is not None:
                fill(row, None)
            continue
        if row is None:
            row = SccaSignoff(role=step.code)
            assessment.signoffs.append(row)
            rows[step.code] = row
        if row.user_id != user.id:
            fill(row, user)


def fixed_signers(cfg) -> tuple[dict[str, User], list[str]]:
    """The live fixed signer of each fixed step, and the steps that have none who may sign."""
    found: dict[str, User] = {}
    missing: list[str] = []
    live = live_signers()
    for step in cfg.steps:
        if step.signer_mode != "fixed":
            continue
        setting = live.get(step.code)
        user = setting.user if setting is not None else None
        if user is None or signer_problem(step, user) is not None:
            missing.append(step.title)
        else:
            found[step.code] = user
    return found, missing


def apply_fixed(assessment, cfg) -> list[str]:
    """At Submit: put the live fixed signer on each fixed step. Problems name the steps that
    have no fixed signer who may sign."""
    found, missing = fixed_signers(cfg)
    problems = [
        f"{title} has no fixed signer who can sign. Ask BCM to set one in"
        " Administration > SCCA configuration > Sign-off steps."
        for title in missing
    ]
    rows = {row.role: row for row in assessment.signoffs}
    for code, user in found.items():
        row = rows.get(code)
        if row is None:
            row = SccaSignoff(role=code)
            assessment.signoffs.append(row)
        if row.user_id != user.id:
            fill(row, user)
    return problems
