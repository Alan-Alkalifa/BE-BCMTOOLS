"""Review comments on an RA's tabs, as SCCA's (services/scca/approval.py add_comment and
services/scca/access.py permissions().comment_tabs).

- Comments are written only while the RA is in approval (in_signoff), and stay with it after a
  rejection: the assessor reads them while revising.
- The assessor (LIC / BOSM, its creator) and the LICOM / NRSOH read them but never add them:
  once submitted the RA is the approvers' to question, and a rejection is the way back.
- Anyone else who can open the RA (its signers, BCM) comments on the open tab, Sign-off
  (OPEN_COMMENT_TABS).
- The signer of the current step comments on every tab (COMMENT_TABS) when that step has
  *Comments on every tab*: the live setting of RA configuration > Sign-off steps, else the
  step's flag in the RA's configuration version (signers.comments_all_tabs).
"""

from __future__ import annotations

from datetime import UTC, datetime

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaComment, User
from ...models.ra import COMMENT_TABS, OPEN_COMMENT_TABS
from ..sanitize import clean_text
from . import activity, scope, signers, texts

MAX_LENGTH = 2_000


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _signs(assessment: RaAssessment, user: User | None) -> list[str]:
    """The steps of this RA the user signs."""
    if user is None:
        return []
    return [row.role for row in assessment.signoffs if row.signer_id == user.id]


def reviews_every_tab(assessment: RaAssessment, user: User | None) -> bool:
    """The user signs the current step, and that step comments on every tab."""
    role = assessment.current_signoff_role
    if assessment.status != "in_signoff" or role not in _signs(assessment, user):
        return False
    kind = assessment.formula_version.kind
    return signers.comments_all_tabs(kind, texts.step(assessment.formula_version, role))


def comment_tabs(assessment: RaAssessment, user: User | None, permissions) -> tuple[str, ...]:
    """The tabs the user may comment on now (none outside approval, none for the assessor and
    the LICOM)."""
    if assessment.status != "in_signoff" or user is None:
        return ()
    if scope.is_editor(assessment, user) or not scope.can_view(assessment, user, permissions):
        return ()
    return COMMENT_TABS if reviews_every_tab(assessment, user) else OPEN_COMMENT_TABS


def _author_role(assessment: RaAssessment, user: User | None, tab: str) -> str:
    """The step the comment is written as: the current step for a tab only it comments on, else
    the step the author signs (the current one first), "admin" for BCM."""
    if tab not in OPEN_COMMENT_TABS:
        return assessment.current_signoff_role or "admin"
    signs = _signs(assessment, user)
    if assessment.current_signoff_role in signs:
        return assessment.current_signoff_role
    return signs[0] if signs else "admin"


def add(
    assessment: RaAssessment, actor: User | None, permissions, tab: str, body: str
) -> RaComment:
    if tab not in COMMENT_TABS:
        raise ValidationFailed({"tab": f"Must be one of: {', '.join(COMMENT_TABS)}."})
    if assessment.status != "in_signoff":
        raise Conflict("Comments can be added while the RA is in approval.")
    if scope.is_editor(assessment, actor):
        raise Forbidden(
            "You assess this RA or lead its incident team, so you can read the review comments"
            " but not add them."
        )
    if tab not in comment_tabs(assessment, actor, permissions):
        raise Forbidden()
    text = clean_text(body or "")[:MAX_LENGTH]
    if not text:
        raise ValidationFailed({"body": "Write a comment."})
    comment = RaComment(
        tab=tab, body=text, author=actor, author_role=_author_role(assessment, actor, tab)
    )
    comment.created_at = _now()
    assessment.comments.append(comment)
    activity.record(
        "comment_added",
        actor,
        assessment,
        tab=tab,
        step=comment.author_role,
        comment=text if len(text) <= 200 else f"{text[:199]}…",
    )
    db.session.commit()
    return comment
