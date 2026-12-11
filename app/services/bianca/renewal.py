"""Renewing a BIA: when a final BIA is due for review, and the draft that reviews it.

A final BIA is valid for the review period of its BIA configuration (`review_period_months`,
12 by default) from the day it became final. Its renewal is a new draft copied from it, owned by
the person who made the final BIA (it is their Group's BIA), and linked to it (`renewal_of`).
The owner starts it from the final BIA (Start renewal); BCM Admin can start many at once in
Monitoring > Renewals. A draft made by someone else tells its owner by email.
"""

from __future__ import annotations

import calendar
from datetime import date

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaAttachment, User
from ..admin import rbac
from ..scca.workdays import local_today, now_utc
from . import activity, config


def review_months(bia: BiancaAssessment) -> int:
    return int(getattr(config.load(bia), "REVIEW_PERIOD_MONTHS", 12) or 12)


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def final_date(bia: BiancaAssessment) -> date | None:
    if bia.status != "final":
        return None
    moment = bia.finalised_at or bia.updated_at or bia.created_at
    return moment.date() if moment else None


def due_date(bia: BiancaAssessment) -> date | None:
    """When a final BIA is due for review (None for one that isn't final)."""
    made = final_date(bia)
    return add_months(made, review_months(bia)) if made else None


def open_draft_of_group(bia: BiancaAssessment) -> BiancaAssessment | None:
    return db.session.scalar(
        db.select(BiancaAssessment).where(
            BiancaAssessment.directorate == bia.directorate,
            BiancaAssessment.sub_directorate == bia.sub_directorate,
            BiancaAssessment.org_group == bia.org_group,
            BiancaAssessment.status.in_(("draft", "in_approval")),
        )
    )


def owner_for(src: BiancaAssessment, actor: User) -> User:
    """The final BIA's owner, when they can still work on BIAs; otherwise whoever renews it."""
    owner = src.created_by
    if owner is not None and owner.is_active and "bianca.access" in rbac.permission_codes(owner):
        return owner
    return actor


def can_start(src: BiancaAssessment, user: User | None, permissions: list[str]) -> bool:
    """Start renewal on a final BIA: its owner, someone of its Group who can create BIAs, or
    whoever runs renewals in Monitoring."""
    from . import assessments

    if user is None or src.status != "final":
        return False
    if "bianca.approval.manage" in permissions or assessments.VIEW_ALL in permissions:
        return True
    return "bianca.create" in permissions and (
        assessments.is_owner(src, user) or assessments.same_group(src, user)
    )


def copy_attachments(src: BiancaAssessment, draft: BiancaAssessment) -> None:
    """The final BIA's files, as they are now (its history of organisation structures stays
    with it)."""
    for row in src.attachments:
        if row.superseded_at is not None:
            continue
        draft.attachments.append(
            BiancaAttachment(
                purpose=row.purpose,
                filename=row.filename,
                content_type=row.content_type,
                size=row.size,
                sha256=row.sha256,
                data=row.data,
                uploaded_by_id=row.uploaded_by_id,
                created_at=now_utc(),
            )
        )


def link(src: BiancaAssessment, draft: BiancaAssessment, actor: User) -> None:
    """After the copy: link the draft to the final BIA, log it, and tell the owner."""
    draft.renewal_of_id = src.id
    copy_attachments(src, draft)
    for fn_src, fn_new in zip(src.functions, draft.functions, strict=False):
        for dep_src, dep_new in zip(fn_src.dependencies, fn_new.dependencies, strict=False):
            dep_new.up_justification = dep_src.up_justification
            dep_new.down_justification = dep_src.down_justification
    db.session.flush()
    activity.log(
        draft, "renewal_started", actor, f"Renews {src.ref_no or 'a final BIA'}", mirror_audit=False
    )
    activity.log(src, "renewal_created", actor, f"Renewal draft {draft.ref_no}", mirror_audit=False)
    activity.record("renewal_started", draft, actor, renewal_of=src.ref_no, status_to=draft.status)
    activity.record("renewal_created", src, actor, draft_ref=draft.ref_no)
    owner = draft.created_by
    assigned = None
    from . import organization

    assigned = organization.assigned_owner(draft)
    should_notify = (owner is not None and owner.id != actor.id) or (
        assigned is not None and assigned.id != actor.id
    )
    if should_notify:
        from . import approval

        approval._notify_owner(
            draft,
            f"Renewal of {src.ref_no or 'your BIA'} is ready to fill in",
            [
                f"{actor.display_name} started the renewal of {src.ref_no or 'your BIA'}: a "
                "draft copied from it is ready for you to review, update and submit."
            ],
            config.load(draft),
            template_key="renewal_draft_created",
            context={
                "source_ref_no": src.ref_no or f"BIA #{src.id}",
                "actor_name": actor.display_name or actor.username,
            },
        )


def start(src: BiancaAssessment, actor: User, permissions: list[str]) -> BiancaAssessment:
    """Start renewal on one final BIA (its page): the new draft, or why it can't be made."""
    if not can_start(src, actor, permissions):
        raise ValidationFailed({"renewal": "Only a final BIA of your Group can be renewed."})
    from . import monitoring

    result = monitoring.generate_renewals([src.id], actor, permissions, commit=False)
    if result["created"]:
        return db.session.get(BiancaAssessment, result["created"][0]["id"])
    reason = (result["skipped"] or result["refused"])[0]["reason"]
    raise ValidationFailed({"renewal": reason})


def today() -> date:
    return local_today()
