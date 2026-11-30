"""Review comments on a BIA, one thread per tab.

While a BIA is in approval, every approver of it (the signers of its sign-off steps) can comment
on every tab. Comments stay with the BIA afterwards and everyone who can open it reads them; the
owner reads them to fix what was asked when it comes back for changes.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaComment, User
from ..scca.workdays import now_utc
from . import activity

TABS = {
    "sign": "Sign off page",
    "ra": "RA questionnaire",
    "functions": "Business functions",
    "appendix": "Appendix",
    "approval": "Approval template",
}
MAX_LENGTH = 4000


def can_comment(bia: BiancaAssessment, user: User | None) -> bool:
    # The approvers: the signers of its steps, other than the owner (who prepared it).
    return (
        user is not None
        and bia.status == "in_approval"
        and bia.created_by_id != user.id
        and any(step.user_id == user.id for step in bia.signoffs)
    )


def _role_of(bia: BiancaAssessment, user: User) -> str | None:
    step = next((s for s in bia.signoffs if s.user_id == user.id and s.status == "pending"), None)
    step = step or next((s for s in bia.signoffs if s.user_id == user.id), None)
    return step.role if step else None


def comment_rows(bia: BiancaAssessment) -> list[dict]:
    from . import config

    titles = config.load(bia).ROLE_TITLES
    rows = db.session.scalars(
        db.select(BiancaComment)
        .where(BiancaComment.assessment_id == bia.id)
        .order_by(BiancaComment.created_at, BiancaComment.id)
    ).all()
    return [
        {
            "id": row.id,
            "tab": row.tab,
            "role": row.role,
            "role_title": titles.get(row.role, row.role) if row.role else None,
            "author": row.author.display_name if row.author else None,
            "author_id": row.author_id,
            "body": row.body,
            "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
        }
        for row in rows
    ]


def add(bia: BiancaAssessment, user: User, tab: str, body: str | None) -> BiancaComment:
    if not can_comment(bia, user):
        raise ValidationFailed(
            {"body": "Only the BIA's approvers can comment, while it is in approval."}
        )
    if tab not in TABS:
        raise ValidationFailed({"tab": f"Pick one of: {', '.join(TABS)}."})
    text = (body or "").strip()
    if not text:
        raise ValidationFailed({"body": "Write the comment."})
    if len(text) > MAX_LENGTH:
        raise ValidationFailed({"body": f"Keep it to {MAX_LENGTH} characters."})
    row = BiancaComment(
        assessment_id=bia.id,
        tab=tab,
        role=_role_of(bia, user),
        author_id=user.id,
        body=text,
        created_at=now_utc(),
    )
    db.session.add(row)
    activity.log(bia, "commented", user, f"{TABS[tab]}: {text[:200]}", mirror_audit=False)
    activity.record("comment_added", bia, user, tab=tab, role=row.role, note=activity.short(text))
    db.session.flush()
    return row
