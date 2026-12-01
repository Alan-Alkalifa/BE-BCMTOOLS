"""Who can see, edit, approve and comment on an SCCA assessment.

- The assessor (creator) and one contributor edit, while the assessment is a draft.
- The users picked for the sign-off steps can view it, and approve their own step.
- Nobody signs their own SCCA: the assessor and the contributor can't hold a sign-off step
  (picked, default or fixed), and can't approve one even if an old record gives them one.
- Holders of the `scca.view_all` permission (the BCM Admin role) view every assessment.
- Users an access scope rule covers view the generated annual reviews of their directorate's
  applications, read-only (services/scca/scope.py).
- Every SCCA endpoint also needs `scca.access`: no role, no access, even for a signer.
- Nobody deletes an assessment: there is no delete endpoint, so the record and its approval
  history are always kept.
- Comments are written while it is in approval. Result and sign-off is open to everyone who can
  view it. The other tabs (Application, Rating, Interdependencies, Recovery) only to the signer
  of a step that comments on every tab (BCM reviewer in V4.2, set per configuration version),
  and only at that step: someone who also holds another step comments as that other step while
  it is their turn there.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from ...extensions import db
from ...models import SccaAssessment, SccaSignoff, User
from ...models.scca import COMMENT_TABS, OPEN_COMMENT_TABS

VIEW_ALL = "scca.view_all"


@dataclass(frozen=True)
class Permissions:
    can_view: bool
    can_edit: bool
    can_set_contributor: bool
    can_submit: bool
    can_decide: bool
    comment_tabs: tuple[str, ...]

    def as_dict(self) -> dict:
        data = asdict(self)
        data["comment_tabs"] = list(self.comment_tabs)
        return data


def is_admin(roles: list[str]) -> bool:
    """`roles` throughout this module are the user's permission codes."""
    return VIEW_ALL in roles


def _is(user: User | None, other_id: int | None) -> bool:
    return user is not None and other_id is not None and user.id == other_id


def is_assessor(assessment: SccaAssessment, user: User | None) -> bool:
    return _is(user, assessment.created_by_id)


def is_editor(assessment: SccaAssessment, user: User | None) -> bool:
    return is_assessor(assessment, user) or _is(user, assessment.contributor_id)


def editor_ids(assessment: SccaAssessment) -> set[int]:
    """The assessor's and the contributor's user ids (read from the relationships, so a new or
    just-changed SCCA that isn't flushed yet answers right)."""
    people = (assessment.created_by, assessment.contributor)
    return {person.id for person in people if person is not None and person.id is not None}


def own_signoffs(assessment: SccaAssessment) -> list[SccaSignoff]:
    """Sign-off steps held by the assessor or the contributor. Nobody signs their own SCCA
    (segregation of duties): these must get another signer before submit, and are never
    approved by their holder."""
    editors = editor_ids(assessment)
    return [row for row in assessment.signoffs if row.user_id in editors and not row.skipped]


def signoff_roles(assessment: SccaAssessment, user: User | None) -> list[str]:
    return [row.role for row in assessment.signoffs if _is(user, row.user_id)]


def is_pending_approver(assessment: SccaAssessment, user: User | None) -> bool:
    return assessment.status == "in_approval" and assessment.pending_role in signoff_roles(
        assessment, user
    )


def permissions(assessment: SccaAssessment, user: User | None, roles: list[str]) -> Permissions:
    admin = is_admin(roles)
    editor = is_editor(assessment, user)
    signer = bool(signoff_roles(assessment, user))
    can_view = admin or editor or signer
    if not can_view:
        from . import scope

        can_view = scope.can_view_draft(assessment, user, roles)
    draft = assessment.status == "draft"
    in_approval = assessment.status == "in_approval"

    tabs: tuple[str, ...] = ()
    # The assessor and contributor only read the comments: once submitted, the SCCA is the
    # approvers' to question, and a rejection is the way back to draft.
    if in_approval and can_view and not editor:
        from . import config as scca_config
        from .signers import comments_all_tabs

        step = scca_config.for_assessment(assessment).step(assessment.pending_role)
        reviewing = assessment.pending_role in signoff_roles(assessment, user) and (
            comments_all_tabs(step)
        )
        tabs = COMMENT_TABS if reviewing else OPEN_COMMENT_TABS

    return Permissions(
        can_view=can_view,
        can_edit=editor and draft,
        can_set_contributor=(is_assessor(assessment, user) or admin) and draft,
        can_submit=editor and draft,
        can_decide=is_pending_approver(assessment, user) and not editor,
        comment_tabs=tabs,
    )


def visible_to(query, user: User | None, roles: list[str]):
    """Limit a SELECT of assessments to the ones this user may open."""
    if is_admin(roles):
        return query
    if user is None:
        return query.where(db.false())
    from . import scope

    signer = (
        db.select(SccaSignoff.id)
        .where(SccaSignoff.assessment_id == SccaAssessment.id, SccaSignoff.user_id == user.id)
        .exists()
    )
    condition = (
        (SccaAssessment.created_by_id == user.id)
        | (SccaAssessment.contributor_id == user.id)
        | signer
    )
    if drafts := scope.viewable_draft_ids(user, roles):
        condition = condition | SccaAssessment.id.in_(drafts)
    return query.where(condition)


def waiting_for(query, user: User | None):
    """Assessments whose current approval step is assigned to this user."""
    if user is None:
        return query.where(db.false())
    pending = (
        db.select(SccaSignoff.id)
        .where(
            SccaSignoff.assessment_id == SccaAssessment.id,
            SccaSignoff.user_id == user.id,
            SccaSignoff.role == SccaAssessment.pending_role,
        )
        .exists()
    )
    return query.where(SccaAssessment.status == "in_approval", pending)
