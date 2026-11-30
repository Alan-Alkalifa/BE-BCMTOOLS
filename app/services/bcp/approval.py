"""BCP > Approval: sequential step sign-offs, inbox/upcoming/history queues, and BCM board.

Deliberately excludes reminder/escalation timers, email notifications, and BCP monitoring.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpEvent, BcpPlan, BcpSignoff, User
from ..admin import audit, rbac
from ..sanitize import append_safe
from ..scca.workdays import local_today, now_utc, working_days_between
from . import attachments, config, monitoring, reminders, signers

HISTORY_ACTIONS = ("submitted", "approved", "rejected", "approved_on_behalf")
WAITING_STEP_GROUPS = {
    "prepared": "Prepared by",
    "reviewed": "Reviewed by",
    "rcu": "Risk Control Unit",
    "mandatory": "Mandatory reviewer",
    "approval": "Approval by",
}


def is_admin(user: User | None) -> bool:
    """True when `user` holds the `administrator` system role."""
    return user is not None and any(r.code == rbac.ADMINISTRATOR for r in user.roles)


def is_participant(plan: BcpPlan, user: User | None) -> bool:
    """True when `user` created or coordinates this BCP (cannot act on its board unless Admin)."""
    if user is None:
        return False
    return user.id in {plan.created_by_id, plan.coordinator_id, plan.alternate_id}


def can_board_act(plan: BcpPlan, user: User | None) -> bool:
    """True when `user` has board permission and is allowed to intervene on this BCP."""
    if user is None or "bcp.approval.manage" not in rbac.permission_codes(user):
        return False
    return is_admin(user) or not is_participant(plan, user)


def current_step(plan: BcpPlan) -> BcpSignoff | None:
    """The pending sign-off step the BCP is waiting on (None unless in approval)."""
    if plan.status != "in_approval" or not plan.pending_step:
        return None
    return next((s for s in plan.signoffs if s.step_code == plan.pending_step), None)


def can_decide(plan: BcpPlan, user: User | None) -> bool:
    step = current_step(plan)
    return (
        user is not None
        and step is not None
        and step.status == "pending"
        and step.user_id == user.id
    )


def signoff_rows(plan: BcpPlan) -> list[dict]:
    """Ordered sign-off steps of `plan` for the Summary BIA & Approval decision panels."""
    cfg = config.load(plan.config_version_id)
    bcm_roles = {
        s["code"]: s.get("bcm_role") for s in cfg.payload.get("approval_steps", [])
    }
    rows = []
    for row in sorted(plan.signoffs, key=lambda s: s.seq):
        behalf_user = (
            row.on_behalf_by
            or (db.session.get(User, row.on_behalf_by_id) if row.on_behalf_by_id else None)
        )
        evidence = row.evidence_attachment
        rows.append(
            {
                "id": row.id,
                "code": row.step_code,
                "group": row.step_group,
                "title": row.title,
                "signer_mode": row.signer_mode,
                "bcm_role": bcm_roles.get(row.step_code),
                "user_id": row.user_id,
                "name": row.name,
                "position": row.position,
                "required": row.required,
                "status": row.status,
                "current": (
                    plan.status == "in_approval"
                    and row.step_code == plan.pending_step
                    and row.status == "pending"
                ),
                "pending_since": row.pending_since.isoformat() + "Z" if row.pending_since else None,
                "decided_at": row.decided_at.isoformat() + "Z" if row.decided_at else None,
                "note": row.note,
                "on_behalf_by": (
                    (behalf_user.display_name or behalf_user.email) if behalf_user else None
                ),
                "evidence_attachment_id": row.evidence_attachment_id,
                "evidence_filename": evidence.filename if evidence else None,
            }
        )
    return rows


def last_rejection(plan: BcpPlan) -> dict | None:
    """When back in draft after a return for changes, return the rejecting step & reason."""
    if not plan.in_revision:
        return None
    rejected = next(
        (s for s in sorted(plan.signoffs, key=lambda s: s.seq) if s.status == "rejected"), None
    )
    if rejected is None:
        return None
    return {
        "step_code": rejected.step_code,
        "title": rejected.title,
        "by": rejected.name,
        "note": rejected.note,
        "at": rejected.decided_at.isoformat() + "Z" if rejected.decided_at else None,
    }


def _next_step(plan: BcpPlan, after_seq: int) -> BcpSignoff | None:
    for step in sorted(plan.signoffs, key=lambda s: s.seq):
        if (
            step.seq > after_seq
            and step.status == "pending"
            and (step.user_id is not None or step.signer_mode == "fixed")
        ):
            return step
    return None


def _check_signer(plan: BcpPlan, user: User) -> BcpSignoff:
    if plan.status != "in_approval":
        raise Conflict("This BCP isn't waiting for approval.")
    step = current_step(plan)
    if step is None or step.status != "pending":
        raise Conflict("This BCP has no sign-off step waiting.")
    if step.user_id != user.id:
        raise Forbidden("Only the signer of the current step decides it.")
    return step


def _advance_or_finalise(plan: BcpPlan, step: BcpSignoff, actor: User, now) -> None:
    following = _next_step(plan, step.seq)
    if following is not None:
        following.pending_since = now
        plan.pending_step = following.step_code
    else:
        plan.status = "final"
        plan.pending_step = None
        plan.finalised_at = now
        plan.events.append(
            BcpEvent(
                action="finalised",
                actor_id=actor.id,
                detail={"step": step.step_code, "title": step.title},
            )
        )
        audit.record("bcp.finalised", actor, target=plan, detail={"ref_no": plan.ref_no})


def approve(plan: BcpPlan, user: User, note: str | None = None) -> BcpPlan:
    """Approve the active sign-off step; advance to the next signer or mark Final."""
    step = _check_signer(plan, user)
    now = now_utc()
    clean_note = (note or "").strip() or None
    step.status = "approved"
    step.decided_at = now
    step.note = clean_note
    plan.events.append(
        BcpEvent(
            action="approved",
            actor_id=user.id,
            detail={"step": step.step_code, "title": step.title, "note": clean_note},
        )
    )
    audit.record(
        "bcp.approved",
        user,
        target=plan,
        detail={"ref_no": plan.ref_no, "step": step.step_code, "title": step.title},
    )
    _advance_or_finalise(plan, step, user, now)
    plan.revision += 1
    plan.updated_by_id = user.id
    db.session.commit()
    return plan


def reject(plan: BcpPlan, user: User, note: str | None) -> BcpPlan:
    """Return the BCP to draft for revisions; requires a reason."""
    reason = (note or "").strip()
    if not reason:
        raise ValidationFailed({"note": "Say what has to change."})
    step = _check_signer(plan, user)
    now = now_utc()
    step.status = "rejected"
    step.decided_at = now
    step.note = reason
    for other in plan.signoffs:
        if other is not step and other.status == "pending":
            other.status = None
            other.pending_since = None
    plan.status = "draft"
    plan.pending_step = None
    plan.revision += 1
    plan.updated_by_id = user.id
    plan.events.append(
        BcpEvent(
            action="rejected",
            actor_id=user.id,
            detail={"step": step.step_code, "title": step.title, "note": reason},
        )
    )
    audit.record(
        "bcp.rejected",
        user,
        target=plan,
        detail={"ref_no": plan.ref_no, "step": step.step_code, "title": step.title},
    )
    db.session.commit()
    return plan


# --- queues -------------------------------------------------------------------------------------


def _submitted_by_name(plan: BcpPlan) -> str | None:
    submitted = next((e for e in reversed(plan.events) if e.action == "submitted"), None)
    actor = db.session.get(User, submitted.actor_id) if submitted and submitted.actor_id else None
    if actor is None and plan.created_by_id:
        actor = db.session.get(User, plan.created_by_id)
    return (actor.display_name or actor.email) if actor else None


def _critical_count(plan: BcpPlan) -> int:
    cfg = config.load(plan.config_version_id)
    critical = cfg.payload["scope"]["workaround_categories"]
    return sum(1 for fn in plan.functions if fn.in_bia and fn.category in critical)


def _wait_days(plan: BcpPlan, step: BcpSignoff | None, now) -> tuple[str, int]:
    since = (
        (step.pending_since if step and step.pending_since else None)
        or plan.submitted_at
        or plan.updated_at
        or now
    )
    return since.date().isoformat(), max(0, working_days_between(since, now))


def _signoff_wait_days(plan: BcpPlan, now) -> int:
    since = plan.submitted_at or plan.updated_at or now
    return max(0, working_days_between(since, now))


def _step_reminders(plan: BcpPlan, step_code: str | None) -> tuple[int, str | None]:
    if not step_code:
        return 0, None
    nudges = [
        e
        for e in plan.events
        if e.action == "reminded" and (e.detail or {}).get("step") == step_code
    ]
    if not nudges:
        return 0, None
    latest = max((e.created_at for e in nudges if e.created_at), default=None)
    return len(nudges), latest.isoformat() + "Z" if latest else None


_LEVEL_ORDER = {"ok": 0, "reminder": 1, "escalated": 2}


def sort_rows(items: list[dict], sort: str | None = None, direction: str = "asc") -> list[dict]:
    """Sort inbox or board rows by a known column, falling back to longest waiting first."""
    if not sort:
        return sorted(items, key=lambda r: (-r["working_days_waiting"], r["id"]))
    reverse = direction.lower() == "desc"
    if sort in ("working_days_waiting", "working_days_in_signoff", "reminders_sent", "critical"):
        return sorted(
            items,
            key=lambda r: (r.get(sort) if r.get(sort) is not None else 0, r["id"]),
            reverse=reverse,
        )
    if sort in ("level", "wait_level"):
        return sorted(
            items,
            key=lambda r: (
                _LEVEL_ORDER.get(r.get("level") or r.get("wait_level") or "ok", 0),
                r["id"],
            ),
            reverse=reverse,
        )
    if sort in ("waiting_since", "submitted_at"):
        filled = [r for r in items if r.get(sort)]
        empty = [r for r in items if not r.get(sort)]
        filled.sort(key=lambda r: (r[sort], r["id"]), reverse=reverse)
        return filled + empty
    if sort in ("ref_no", "name", "org_group", "step_title", "approver", "submitted_by"):
        return sorted(
            items,
            key=lambda r: ((r.get(sort) or "").lower(), r["id"]),
            reverse=reverse,
        )
    return sorted(items, key=lambda r: (-r["working_days_waiting"], r["id"]))


def _paginate(items: list, page: int, per_page: int, max_per_page: int = 100) -> dict:
    per_page = max(1, min(per_page, max_per_page))
    page = max(1, page)
    start = (page - 1) * per_page
    return {
        "items": items[start : start + per_page],
        "total": len(items),
        "page": page,
        "per_page": per_page,
    }


def inbox(
    user: User,
    *,
    sort: str | None = None,
    direction: str = "asc",
    page: int = 1,
    per_page: int = 20,
    paginate: bool = True,
) -> dict | list[dict]:
    """BCPs currently waiting on `user` to decide."""
    now = now_utc()
    rows = db.session.scalars(
        db.select(BcpPlan)
        .where(BcpPlan.status == "in_approval")
        .order_by(BcpPlan.submitted_at.asc(), BcpPlan.id.asc())
    ).all()
    items = []
    for plan in rows:
        step = current_step(plan)
        if step is None or step.status != "pending" or step.user_id != user.id:
            continue
        waiting_since, wait_days = _wait_days(plan, step, now)
        level = monitoring.wait_level(wait_days)
        rem_count, rem_last = _step_reminders(plan, step.step_code)
        items.append(
            {
                "id": plan.id,
                "ref_no": plan.ref_no,
                "name": plan.name,
                "org_group": plan.org_group,
                "sub_directorate": plan.sub_directorate,
                "directorate": plan.directorate,
                "critical": _critical_count(plan),
                "step_code": step.step_code,
                "step_title": step.title,
                "submitted_by": _submitted_by_name(plan),
                "submitted_at": plan.submitted_at.isoformat() + "Z" if plan.submitted_at else None,
                "waiting_since": waiting_since,
                "working_days_waiting": wait_days,
                "level": level,
                "wait_level": level,
                "reminders_sent": rem_count,
                "last_reminded_at": rem_last,
            }
        )
    ordered = sort_rows(items, sort, direction)
    return _paginate(ordered, page, per_page) if paginate else ordered


def upcoming(user: User, *, page: int = 1, per_page: int = 10) -> dict:
    """BCPs in approval where `user` holds a later pending step."""
    now = now_utc()
    rows = db.session.scalars(
        db.select(BcpPlan)
        .where(BcpPlan.status == "in_approval")
        .order_by(BcpPlan.submitted_at.asc(), BcpPlan.id.asc())
    ).all()
    items = []
    for plan in rows:
        cur = current_step(plan)
        if cur is None or cur.user_id == user.id:
            continue
        later = next(
            (
                s
                for s in sorted(plan.signoffs, key=lambda item: item.seq)
                if s.seq > cur.seq and s.status == "pending" and s.user_id == user.id
            ),
            None,
        )
        if later is None:
            continue
        waiting_since, wait_days = _wait_days(plan, cur, now)
        level = monitoring.wait_level(wait_days)
        items.append(
            {
                "id": plan.id,
                "ref_no": plan.ref_no,
                "name": plan.name,
                "org_group": plan.org_group,
                "sub_directorate": plan.sub_directorate,
                "directorate": plan.directorate,
                "step_code": cur.step_code,
                "step_title": cur.title,
                "signer": cur.name,
                "my_step_code": later.step_code,
                "my_step_title": later.title,
                "waiting_since": waiting_since,
                "working_days_waiting": wait_days,
                "level": level,
                "wait_level": level,
            }
        )
    items.sort(key=lambda r: (-r["working_days_waiting"], r["id"]))
    return _paginate(items, page, per_page)


def history(
    user: User,
    *,
    action: str | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = 1,
    per_page: int = 20,
    paginate: bool = True,
) -> dict | list[dict]:
    """Approval decisions & submissions recorded by `user`, newest first."""
    actions = (action,) if action in HISTORY_ACTIONS else HISTORY_ACTIONS
    query = (
        db.select(BcpEvent)
        .join(BcpPlan, BcpEvent.plan_id == BcpPlan.id)
        .where(BcpEvent.actor_id == user.id, BcpEvent.action.in_(actions))
        .order_by(BcpEvent.id.desc())
    )
    if date_from:
        query = query.where(BcpEvent.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        query = query.where(
            BcpEvent.created_at < datetime.combine(date_to + timedelta(days=1), time.min)
        )
    term = (q or "").strip()
    if term:
        like = f"%{term}%"
        query = query.where(
            BcpPlan.ref_no.ilike(like)
            | BcpPlan.name.ilike(like)
            | BcpPlan.org_group.ilike(like)
            | BcpPlan.directorate.ilike(like)
        )
    if paginate:
        found = db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)
        events_list = found.items
    else:
        found = None
        events_list = db.session.scalars(query).all()
    plan_ids = {event.plan_id for event in events_list}
    plans_by_id = (
        {
            p.id: p
            for p in db.session.scalars(db.select(BcpPlan).where(BcpPlan.id.in_(plan_ids)))
        }
        if plan_ids
        else {}
    )
    items = []
    for event in events_list:
        plan = plans_by_id.get(event.plan_id)
        if plan is None:
            continue
        detail = event.detail or {}
        items.append(
            {
                "id": event.id,
                "plan_id": plan.id,
                "ref_no": plan.ref_no,
                "name": plan.name,
                "org_group": plan.org_group,
                "directorate": plan.directorate,
                "action": event.action,
                "step_title": detail.get("title") or detail.get("step"),
                "note": detail.get("note"),
                "at": event.created_at.isoformat() + "Z" if event.created_at else None,
                "status_now": plan.status,
                "pending_step": plan.pending_step,
            }
        )
    if not paginate:
        return items
    return {"items": items, "total": found.total, "page": found.page, "per_page": found.per_page}


# --- BCM board ----------------------------------------------------------------------------------


def board(
    actor: User,
    *,
    step_group: str | None = None,
    directorate: str | None = None,
    approver_id: int | None = None,
    level: str | None = None,
    state: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    sort: str | None = None,
    direction: str = "asc",
    include_steps: bool = False,
) -> list[dict]:
    """Every BCP currently in approval, for BCM / Administrators on the approval board."""
    now = now_utc()
    effective_level = level or state
    rows = db.session.scalars(
        db.select(BcpPlan)
        .where(BcpPlan.status == "in_approval")
        .order_by(BcpPlan.submitted_at.asc(), BcpPlan.id.asc())
    ).all()
    term = (q or "").strip().lower()
    can_manage = "bcp.approval.manage" in rbac.permission_codes(actor)
    admin = is_admin(actor)
    items: list[dict] = []
    for plan in rows:
        step = current_step(plan)
        if directorate and plan.directorate != directorate:
            continue
        if step_group and (step is None or step.step_group != step_group):
            continue
        if approver_id and (step is None or step.user_id != approver_id):
            continue
        if effective_level == "unassigned" and step is not None and step.user_id is not None:
            continue
        if date_from and (plan.submitted_at is None or plan.submitted_at.date() < date_from):
            continue
        if date_to and (plan.submitted_at is None or plan.submitted_at.date() > date_to):
            continue
        step_title = step.title if step else plan.pending_step
        approver_name = step.name if step else None
        if term and not any(
            term in (val or "").lower()
            for val in (
                plan.ref_no,
                plan.name,
                plan.org_group,
                plan.sub_directorate,
                plan.directorate,
                approver_name,
                step_title,
            )
        ):
            continue
        waiting_since, wait_days = _wait_days(plan, step, now)
        wait_level = monitoring.wait_level(wait_days)
        if effective_level in ("ok", "reminder", "escalated") and wait_level != effective_level:
            continue
        rem_count, rem_last = _step_reminders(plan, step.step_code if step else None)
        cfg = config.load(plan.config_version_id)
        item = {
            "id": plan.id,
            "ref_no": plan.ref_no,
            "name": plan.name,
            "org_group": plan.org_group,
            "sub_directorate": plan.sub_directorate,
            "directorate": plan.directorate,
            "critical": _critical_count(plan),
            "config_code": cfg.code,
            "step_code": step.step_code if step else plan.pending_step,
            "step_group": step.step_group if step else None,
            "step_title": step_title,
            "approver": approver_name,
            "approver_id": step.user_id if step else None,
            "submitted_by": _submitted_by_name(plan),
            "submitted_at": plan.submitted_at.isoformat() + "Z" if plan.submitted_at else None,
            "waiting_since": waiting_since,
            "working_days_waiting": wait_days,
            "working_days_in_signoff": _signoff_wait_days(plan, now),
            "level": wait_level,
            "wait_level": wait_level,
            "reminders_sent": rem_count,
            "last_reminded_at": rem_last,
            "can_act": can_manage and (admin or not is_participant(plan, actor)),
        }
        if include_steps:
            item["steps"] = signoff_rows(plan)
        items.append(item)
    return sort_rows(items, sort, direction)


def _check_board_step(plan: BcpPlan, actor: User, step_code: str | None = None) -> BcpSignoff:
    admin = is_admin(actor)
    if plan.status != "in_approval":
        raise Conflict("This BCP isn't waiting for approval.")
    if not admin and is_participant(plan, actor):
        raise Forbidden(
            "You created or coordinate this BCP, so you cannot intervene in its approval."
        )
    if step_code and step_code != plan.pending_step:
        if not admin:
            raise Forbidden("Only an Administrator can assign another approval step.")
        step = next((s for s in plan.signoffs if s.step_code == step_code), None)
        if step is None:
            raise ValidationFailed({"step_code": "Choose a valid sign-off step."})
        if step.status == "approved":
            raise Conflict("This step has already been approved.")
        return step
    step = current_step(plan)
    if step is None or step.status != "pending":
        raise Conflict("This BCP has no sign-off step waiting.")
    return step


def reassign(
    plan: BcpPlan,
    actor: User,
    user_id: int,
    reason: str | None,
    step_code: str | None = None,
) -> BcpPlan:
    """Assign or reassign a pending BCP approval step to another active user."""
    step = _check_board_step(plan, actor, step_code)
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed({"reason": "Say why the step moves to someone else."})
    target = db.session.get(User, user_id)
    if target is None or not target.is_active:
        raise ValidationFailed({"user_id": "Choose an active user."})
    if target.id == step.user_id:
        raise ValidationFailed({"user_id": "This user already holds the step."})
    if "bcp.access" not in rbac.permission_codes(target):
        raise ValidationFailed({"user_id": "This user does not have BCP access."})

    payload = config.load(plan.config_version_id).payload
    cfg_step = next(
        (s for s in payload["approval_steps"] if s["code"] == step.step_code),
        {"code": step.step_code, "group": step.step_group, "bcm_role": None},
    )
    admin = is_admin(actor)
    if problem := signers.role_problem(target.id, cfg_step.get("bcm_role")):
        raise ValidationFailed({"user_id": f"{target.display_name or target.email} {problem}."})
    if not admin and step.step_group != "prepared" and is_participant(plan, target):
        raise ValidationFailed(
            {"user_id": "The BCP creator, coordinator or alternate cannot approve their own BCP."}
        )

    previous_name = step.name
    now = now_utc()
    is_current = step.step_code == plan.pending_step
    step.user_id = target.id
    step.name = target.display_name or target.email
    step.position = target.job_title
    step.status = "pending"
    if is_current:
        step.pending_since = now
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(
        BcpEvent(
            action="reassigned",
            actor_id=actor.id,
            detail={
                "step": step.step_code,
                "title": step.title,
                "from": previous_name,
                "to": step.name,
                "note": clean_reason,
            },
        )
    )
    audit.record(
        "bcp.reassigned",
        actor,
        target=plan,
        detail={
            "ref_no": plan.ref_no,
            "step": step.step_code,
            "from": previous_name,
            "to": step.name,
        },
    )
    db.session.commit()
    return plan


def approve_on_behalf(
    plan: BcpPlan,
    actor: User,
    reason: str | None,
    filename: str | None,
    data: bytes,
) -> BcpPlan:
    """Approve the current BCP step on behalf of its signer, with reason and evidence."""
    step = _check_board_step(plan, actor)
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed(
            {"reason": "Say how the approver approved (e.g. by email on 12 Oct)."}
        )
    evidence = attachments.store_evidence(plan, actor, filename, data)
    now = now_utc()
    previous_name = step.name
    step.status = "approved"
    step.decided_at = now
    step.note = clean_reason
    step.on_behalf_by_id = actor.id
    step.evidence_attachment_id = evidence.id
    plan.events.append(
        BcpEvent(
            action="approved_on_behalf",
            actor_id=actor.id,
            detail={
                "step": step.step_code,
                "title": step.title,
                "on_behalf_of": previous_name,
                "filename": evidence.filename,
                "note": clean_reason,
            },
        )
    )
    audit.record(
        "bcp.approved_on_behalf",
        actor,
        target=plan,
        detail={
            "ref_no": plan.ref_no,
            "step": step.step_code,
            "on_behalf_of": previous_name,
        },
    )
    _advance_or_finalise(plan, step, actor, now)
    plan.revision += 1
    plan.updated_by_id = actor.id
    db.session.commit()
    return plan


def nudge(plan: BcpPlan, actor: User) -> dict:
    """Send a manual approval reminder for the active step via Monitoring's reminder helper."""
    _check_board_step(plan, actor)
    result = reminders.remind_approvals([plan.id], actor)
    reminded = result["reminded"][0] if result["reminded"] else None
    skipped = result["skipped"][0] if result["skipped"] else None
    return {
        "reminded": reminded is not None,
        "sent": bool(reminded and reminded.get("sent")),
        "signer": reminded.get("signer") if reminded else None,
        "reminders_sent": reminded.get("reminders_sent") if reminded else 0,
        "reason": skipped.get("reason") if skipped else None,
    }


def nudge_many(plan_ids: list[int], actor: User) -> dict:
    """Bulk send approval reminders from the BCM board (matches BIANCA/SCCA bulk nudge)."""
    valid_ids: list[int] = []
    skipped: list[dict] = []
    for plan_id in dict.fromkeys(plan_ids):
        plan = db.session.get(BcpPlan, plan_id)
        if plan is None:
            skipped.append({"id": plan_id, "ref_no": None, "reason": "BCP not found."})
            continue
        try:
            _check_board_step(plan, actor)
        except (Conflict, Forbidden) as exc:
            skipped.append(
                {"id": plan.id, "ref_no": plan.ref_no, "reason": exc.description or str(exc)}
            )
            continue
        valid_ids.append(plan.id)

    sent: list[dict] = []
    failed: list[dict] = []
    if valid_ids:
        outcome = reminders.remind_approvals(valid_ids, actor)
        for row in outcome["reminded"]:
            entry = {
                "id": row["id"],
                "ref_no": row["ref_no"],
                "signer": row.get("signer"),
                "reminders_sent": row.get("reminders_sent"),
            }
            if row.get("sent"):
                sent.append(entry)
            else:
                failed.append(entry)
        skipped.extend(outcome["skipped"])
    return {"sent": sent, "skipped": skipped, "failed": failed}


INBOX_COLUMNS: list[tuple[str, Callable[[dict], object]]] = [
    ("BCP ref. no.", lambda r: r["ref_no"]),
    ("BCP name", lambda r: r["name"]),
    ("Group", lambda r: r["org_group"]),
    ("Directorate", lambda r: r["directorate"]),
    ("Critical functions", lambda r: r["critical"]),
    ("My step", lambda r: r["step_title"]),
    ("Submitted by", lambda r: r["submitted_by"]),
    ("Submitted at", lambda r: (r["submitted_at"] or "")[:10] or None),
    ("Status", lambda r: r.get("level") or r.get("wait_level")),
    ("Waiting days", lambda r: r["working_days_waiting"]),
    ("Reminders sent", lambda r: r.get("reminders_sent", 0)),
]

HISTORY_COLUMNS: list[tuple[str, Callable[[dict], object]]] = [
    ("When", lambda r: (r["at"] or "")[:19].replace("T", " ") or None),
    ("BCP ref. no.", lambda r: r["ref_no"]),
    ("BCP name", lambda r: r["name"]),
    ("Group", lambda r: r["org_group"]),
    ("Step", lambda r: r["step_title"]),
    ("Action", lambda r: r["action"]),
    ("Note", lambda r: r["note"]),
    ("Status now", lambda r: (r["status_now"] or "").replace("_", " ")),
]

BOARD_COLUMNS: list[tuple[str, Callable[[dict], object]]] = [
    ("BCP ref. no.", lambda r: r["ref_no"]),
    ("BCP name", lambda r: r["name"]),
    ("Group", lambda r: r["org_group"]),
    ("Directorate", lambda r: r["directorate"]),
    ("Sub directorate", lambda r: r["sub_directorate"]),
    ("Critical functions", lambda r: r["critical"]),
    ("Config version", lambda r: r["config_code"]),
    ("Current step", lambda r: r["step_title"]),
    ("Step group", lambda r: WAITING_STEP_GROUPS.get(r["step_group"] or "", r["step_group"] or "")),
    ("Approver", lambda r: r["approver"]),
    ("Status", lambda r: r.get("level") or r.get("wait_level")),
    ("Submitted by", lambda r: r["submitted_by"]),
    ("Submitted at", lambda r: (r["submitted_at"] or "")[:10] or None),
    ("Waiting since", lambda r: r["waiting_since"]),
    ("Working days waiting", lambda r: r["working_days_waiting"]),
    ("Working days in approval", lambda r: r.get("working_days_in_signoff")),
    ("Reminders sent", lambda r: r.get("reminders_sent", 0)),
]


def export_xlsx(
    title: str,
    filter_text: str,
    sheet_name: str,
    columns: list[tuple[str, Callable[[dict], object]]],
    rows: list[dict],
) -> bytes:
    """Render an approval view (inbox, history, or board) to an Excel workbook."""
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name[:31]
    sheet.append([title])
    sheet["A1"].font = Font(bold=True, size=13)
    sheet.append([f"Filters: {filter_text}"])
    sheet.append([f"Exported {local_today().isoformat()} · {len(rows)} rows"])
    sheet.append([])
    sheet.append([name for name, _ in columns])
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        append_safe(sheet, [getter(row) for _, getter in columns])
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    for index, (name, _) in enumerate(columns, start=1):
        width = max(
            [len(name)]
            + [
                len(str(sheet.cell(r, index).value or ""))
                for r in range(header, sheet.max_row + 1)
            ]
        )
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = min(width + 2, 48)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def export_board_xlsx(rows: list[dict], filter_text: str) -> bytes:
    """Export the filtered BCP approval board list to Excel."""
    return export_xlsx("BCP Approval Board", filter_text, "BCP Approval Board", BOARD_COLUMNS, rows)
