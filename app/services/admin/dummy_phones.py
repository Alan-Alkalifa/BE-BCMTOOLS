"""Dummy mobile phones for users who have none, so the people pickers (BIANCA Sign off, RA,
SCCA) show a phone in demos and tests. Never on a production server: the CLI refuses there."""

from __future__ import annotations

from dataclasses import dataclass

from ...extensions import db
from ...models import BiancaAssessment, User
from ..bianca import assessments, lookups


@dataclass
class Filled:
    users: int = 0
    assessments: int = 0


def dummy_phone(user: User) -> str:
    """0812-8000-0023 for user 23: one per user, easy to tell apart from a real number."""
    return f"0812-{8000 + user.id // 10_000:04d}-{user.id % 10_000:04d}"


def fill() -> Filled:
    """Give every user without a phone (no mobile and no business phone) a dummy mobile, then
    copy it onto the draft BIAs whose BCM Coordinator or Alternate had no phone. Submitted and
    final BIAs keep what was signed off."""
    result = Filled()
    for user in db.session.scalars(db.select(User).order_by(User.id)):
        if user.mobile_phone or any(user.business_phones or []):
            continue
        user.mobile_phone = dummy_phone(user)
        result.users += 1
    db.session.flush()

    drafts = db.select(BiancaAssessment).where(BiancaAssessment.status == "draft")
    for bia in db.session.scalars(drafts):
        changed = False
        coordinator = bia.bcm_coordinator_id and db.session.get(User, bia.bcm_coordinator_id)
        if coordinator and not (bia.bcm_coordinator_phone or "").strip():
            bia.bcm_coordinator_phone = lookups.person_dict(coordinator)["phone"]
            changed = True
        for row in bia.alternates:
            if row.user is not None and not (row.phone or "").strip():
                row.phone = lookups.person_dict(row.user)["phone"]
                changed = True
        if changed:
            assessments.sync_alternate_columns(bia)
            result.assessments += 1
    db.session.commit()
    return result
