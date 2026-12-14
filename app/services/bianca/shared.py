"""Cancelled & Shared BIA workflow with parameterized approval steps."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import selectinload
from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BiancaApprovalEvent,
    BiancaAssessment,
    BiancaSharedLink,
    BiancaSharedSignoff,
    BiancaSignoff,
    User,
)
from ..admin import rbac
from ..scca.workdays import local, now_utc, working_days_between
from . import activity, attachments, config
from . import calculator as calc
from . import settings as bianca_settings

LINK_STATUS_LABELS: dict[str, str] = {
    "pending_decision": "Needs Shared BIA",
    "pending_approval": "Shared BIA in approval",
    "active": "Shared",
    "rejected": "Returned for reassignment",
    "closed_only": "Closed only",
    "unlinked": "Unlinked",
}

ACTIVE_OR_PENDING_LINK_STATUSES = ("active", "pending_approval")
ASSIGNABLE_LINK_STATUSES = ("pending_decision", "rejected", "unlinked")


def _norm(value: str | None) -> str:
    return (value or "").strip().lower()


def _user_org(user: User | None) -> tuple[str, str, str] | None:
    if user is None or not user.org_group:
        return None
    return (user.directorate or "", user.sub_directorate or "", user.org_group or "")


def _org_key(
    directorate: str | None, sub_directorate: str | None, org_group: str | None
) -> tuple[str, str, str]:
    return (_norm(directorate), _norm(sub_directorate), _norm(org_group))


def _iso(dt) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def _ref_summary(bia: BiancaAssessment | None) -> dict[str, Any] | None:
    if bia is None:
        return None
    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "status": bia.status,
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "reason": bia.assessment_reason,
        "finalised_at": _iso(bia.finalised_at),
        "cancel_reason": bia.cancel_reason or bia.invalid_reason,
    }


def eligible_targets(source_bia: BiancaAssessment) -> list[BiancaAssessment]:
    """Return active Final BIAs in the same directorate eligible to cover a cancelled group."""
    source_dir = _norm(source_bia.directorate)
    if not source_dir:
        return []
    rows = db.session.scalars(
        db.select(BiancaAssessment)
        .where(
            BiancaAssessment.status == "final",
            BiancaAssessment.id != source_bia.id,
            BiancaAssessment.directorate.is_not(None),
            func.lower(func.trim(BiancaAssessment.directorate)) == source_dir,
        )
        .order_by(BiancaAssessment.org_group.asc(), BiancaAssessment.id.desc())
    ).all()
    return list(rows)


def _step_lookup(cfg: config.Configuration) -> dict[str, dict[str, Any]]:
    return {str(step["code"]): step for step in (cfg.SIGNOFF_STEPS or [])}


def _resolve_signer_id(
    bia: BiancaAssessment | None,
    cfg: config.Configuration,
    step_meta: dict[str, Any],
    side: str,
    role: str,
    overrides: dict[str, int | None],
) -> tuple[int | None, str]:
    key = f"{side}:{role}"
    if key in overrides:
        return overrides[key], "override"
    if role in overrides and f"{side}:{role}" not in overrides:
        return overrides[role], "override"

    if step_meta.get("signer_mode") == "fixed" and step_meta.get("user_id"):
        return int(step_meta["user_id"]), "fixed"

    if bia is not None:
        for signoff in bia.signoffs or []:
            if signoff.role == role and signoff.user_id is not None:
                return signoff.user_id, "signoff"
        mapped = (bia.signoff_users or {}).get(role)
        if mapped:
            return int(mapped), "signoff"
        if step_meta.get("signer_mode") == "creator" or role == "bcm_coordinator":
            uid = bia.bcm_coordinator_id or bia.created_by_id
            if uid:
                return int(uid), "coordinator"
    return None, "unassigned"


def _clean_overrides(raw: dict[str, Any] | None) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for k, v in (raw or {}).items():
        if not isinstance(k, str) or not k.strip():
            continue
        if v is None or v == "":
            out[k.strip()] = None
            continue
        try:
            out[k.strip()] = int(v)
        except (TypeError, ValueError) as exc:
            raise ValidationFailed({f"signers.{k}": "Choose a valid user."}) from exc
    return out


def preview_chain(
    source_bia: BiancaAssessment,
    target_bia: BiancaAssessment | None,
    signer_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the Shared BIA approval chain from active BIA Configuration."""
    active_cfg = config.load()
    source_cfg = config.load(source_bia)
    target_cfg = config.load(target_bia) if target_bia is not None else active_cfg

    rule = active_cfg.SHARED_BIA_APPROVAL or {}
    require_approval = bool(rule.get("require_approval", True))
    origin_codes = [str(code) for code in (rule.get("origin_steps") or [])]
    target_codes = [str(code) for code in (rule.get("target_steps") or [])]

    active_map = _step_lookup(active_cfg)
    source_map = _step_lookup(source_cfg)
    target_map = _step_lookup(target_cfg)
    overrides = _clean_overrides(signer_overrides)

    if not require_approval:
        return {
            "require_approval": False,
            "origin_steps": origin_codes,
            "target_steps": target_codes,
            "steps": [],
        }

    planned: list[dict[str, Any]] = []
    groups = (
        ("origin", origin_codes, source_bia, source_cfg, source_map),
        ("target", target_codes, target_bia, target_cfg, target_map),
    )
    user_ids: set[int] = set()
    for side, codes, bia, cfg, step_map in groups:
        for role in codes:
            meta = step_map.get(role) or active_map.get(role) or {"code": role, "title": role}
            uid, source_kind = _resolve_signer_id(bia, cfg, meta, side, role, overrides)
            if uid is not None:
                user_ids.add(uid)
            planned.append(
                {
                    "key": f"{side}:{role}",
                    "side": side,
                    "role": role,
                    "title": meta.get("title") or active_cfg.ROLE_TITLES.get(role, role),
                    "bcm_role": meta.get("bcm_role"),
                    "signer_mode": meta.get("signer_mode"),
                    "user_id": uid,
                    "source": source_kind,
                    "needs_picker": uid is None,
                }
            )

    profiles = config.signer_profiles(user_ids)
    # Deduplicate when the exact same user + role is configured on both Origin and Target sides.
    deduped: list[dict[str, Any]] = []
    seen_pairs: dict[tuple[str, int], dict[str, Any]] = {}
    for item in planned:
        uid = item["user_id"]
        profile = profiles.get(str(uid)) if uid is not None else None
        item["name"] = profile["display_name"] if profile else None
        item["designation"] = profile["job_title"] if profile else None
        if uid is not None:
            pair = (item["role"], uid)
            if pair in seen_pairs:
                existing = seen_pairs[pair]
                if existing["side"] != item["side"]:
                    existing["side"] = "shared"
                continue
            seen_pairs[pair] = item
        deduped.append(item)

    return {
        "require_approval": True,
        "origin_steps": origin_codes,
        "target_steps": target_codes,
        "steps": deduped,
    }


def _validate_target(source_bia: BiancaAssessment, target_bia: BiancaAssessment | None) -> None:
    if target_bia is None:
        raise ValidationFailed({"target_assessment_id": "Target Shared BIA not found."})
    if target_bia.id == source_bia.id:
        raise ValidationFailed(
            {"target_assessment_id": "A cancelled BIA cannot share with itself."}
        )
    if target_bia.status != "final":
        raise ValidationFailed({"target_assessment_id": "Only a Final BIA can be a Shared BIA."})
    src_dir = _norm(source_bia.directorate)
    tgt_dir = _norm(target_bia.directorate)
    if not src_dir or src_dir != tgt_dir:
        raise ValidationFailed(
            {
                "target_assessment_id": (
                    "Target Shared BIA must belong to the same directorate as the cancelled BIA."
                )
            }
        )


def ensure_link_for_cancelled(
    bia: BiancaAssessment,
    *,
    reason: str | None = None,
    actor_id: int | None = None,
    prior_status: str | None = None,
) -> BiancaSharedLink:
    """Create or return a pending-decision Shared Link row for a cancelled BIA."""
    link = db.session.scalar(
        db.select(BiancaSharedLink).where(BiancaSharedLink.source_assessment_id == bia.id)
    )
    now = now_utc()
    resolved_prior = prior_status or (bia.status if bia.status != "cancelled" else "draft")
    if link is None:
        link = BiancaSharedLink(
            source_assessment_id=bia.id,
            source_prior_status=resolved_prior,
            source_directorate=bia.directorate,
            source_sub_directorate=bia.sub_directorate,
            source_org_group=bia.org_group,
            status="pending_decision",
            cancel_reason=activity.short(reason or bia.cancel_reason or bia.invalid_reason),
            cancelled_by_id=actor_id or bia.cancelled_by_id,
            cancelled_at=bia.cancelled_at or now,
        )
        db.session.add(link)
        db.session.flush()
    return link


def cancel_assessment(
    bia: BiancaAssessment,
    actor: User | None,
    *,
    reason: str | None,
    target_assessment_id: int | None = None,
    share_note: str | None = None,
    signer_overrides: dict[str, Any] | None = None,
) -> tuple[BiancaAssessment, BiancaSharedLink]:
    """Cancel a BIA and create its Shared Link (optionally assigning Target Shared BIA now)."""
    if bia.status == "cancelled":
        raise Conflict("This BIA is already cancelled.")

    dependent_active = db.session.scalar(
        db.select(BiancaSharedLink.id).where(
            BiancaSharedLink.target_assessment_id == bia.id,
            BiancaSharedLink.status.in_(ACTIVE_OR_PENDING_LINK_STATUSES),
        )
    )
    if dependent_active is not None:
        raise Conflict(
            "Other groups currently share or await shared approval with this BIA. "
            "Unlink them before cancelling."
        )

    reason_clean = (reason or "").strip()
    if not reason_clean:
        raise ValidationFailed({"reason": "Please provide a reason for cancelling this BIA."})

    target_bia: BiancaAssessment | None = None
    if target_assessment_id is not None:
        target_bia = db.session.get(BiancaAssessment, target_assessment_id)
        _validate_target(bia, target_bia)

    now = now_utc()
    prior_status = bia.status

    if prior_status == "in_approval":
        db.session.execute(
            db.update(BiancaSignoff)
            .where(
                BiancaSignoff.assessment_id == bia.id,
                BiancaSignoff.status == "pending",
            )
            .values(status="closed", action_token_jti=None, pending_since=None)
            .execution_options(synchronize_session=False)
        )
        db.session.expire(bia, ["signoffs"])

    bia.status = "cancelled"
    bia.cancel_reason = reason_clean
    bia.invalid_reason = reason_clean
    bia.cancelled_at = now
    bia.cancelled_by_id = actor.id if actor else None
    bia.pending_role = None
    bia.needs_update = False
    bia.updated_by_id = actor.id if actor else bia.updated_by_id

    link = db.session.scalar(
        db.select(BiancaSharedLink).where(BiancaSharedLink.source_assessment_id == bia.id)
    )
    if link is None:
        link = BiancaSharedLink(
            source_assessment_id=bia.id,
            source_prior_status=prior_status,
            source_directorate=bia.directorate,
            source_sub_directorate=bia.sub_directorate,
            source_org_group=bia.org_group,
            status="pending_decision",
            cancel_reason=activity.short(reason_clean),
            cancelled_by_id=actor.id if actor else None,
            cancelled_at=now,
        )
        db.session.add(link)
    else:
        link.source_prior_status = prior_status
        link.source_directorate = bia.directorate
        link.source_sub_directorate = bia.sub_directorate
        link.source_org_group = bia.org_group
        link.status = "pending_decision"
        link.cancel_reason = activity.short(reason_clean)
        link.cancelled_by_id = actor.id if actor else None
        link.cancelled_at = now
        link.target_assessment_id = None
        link.pending_step_seq = None

    bia.events.append(
        BiancaApprovalEvent(
            action="cancelled",
            actor_id=actor.id if actor else None,
            note=activity.short(reason_clean),
        )
    )
    activity.record(
        "cancelled",
        bia,
        actor,
        reason=activity.short(reason_clean),
        prior_status=prior_status,
    )
    db.session.flush()

    if target_bia is not None:
        assign_target(
            link,
            target_bia,
            actor,
            share_note=share_note,
            signer_overrides=signer_overrides,
        )

    return bia, link


def assign_target(
    link: BiancaSharedLink,
    target_bia: BiancaAssessment,
    actor: User | None,
    *,
    share_note: str | None = None,
    signer_overrides: dict[str, Any] | None = None,
) -> BiancaSharedLink:
    """Assign a Target Shared BIA to a cancelled link; activates or enters Shared approval."""
    if link.status not in ASSIGNABLE_LINK_STATUSES:
        raise Conflict(
            f"Shared link cannot be assigned while in status '{link.status}'. Unlink first."
        )
    source_bia = link.source_assessment
    _validate_target(source_bia, target_bia)

    plan = preview_chain(source_bia, target_bia, signer_overrides)
    require_approval = bool(plan["require_approval"])
    steps: list[dict[str, Any]] = plan["steps"]

    if require_approval:
        if not steps:
            raise ValidationFailed(
                {
                    "shared_bia": (
                        "Shared BIA approval is enabled, but no approval steps are configured."
                    )
                }
            )
        missing = [f"{s['side']}:{s['role']}" for s in steps if s["user_id"] is None]
        if missing:
            raise ValidationFailed(
                {"signers": "Choose a signer for every required Shared BIA approval step."}
            )
        for s in steps:
            problem = config.signer_problem(int(s["user_id"]), s.get("bcm_role"))
            if problem:
                raise ValidationFailed({f"signers.{s['key']}": problem})

    # Replace any stale signoff rows from an earlier rejected/unlinked cycle.
    for old_step in list(link.signoffs):
        db.session.delete(old_step)
    db.session.flush()

    now = now_utc()
    note_clean = activity.short(share_note)
    link.target_assessment_id = target_bia.id
    link.share_note = note_clean
    link.decision_note = None
    link.submitted_by_id = actor.id if actor else None
    link.submitted_at = now

    if not require_approval:
        link.status = "active"
        link.pending_step_seq = None
        link.approved_at = now
        source_bia.events.append(
            BiancaApprovalEvent(
                action="shared_activated",
                actor_id=actor.id if actor else None,
                note=f"Shared with {target_bia.ref_no or target_bia.org_group}",
            )
        )
        activity.record(
            "shared_activated",
            source_bia,
            actor,
            link_id=link.id,
            target_id=target_bia.id,
            target_ref_no=target_bia.ref_no,
            target_group=target_bia.org_group,
            require_approval=False,
        )
        db.session.flush()
        return link

    profiles = config.signer_profiles([int(s["user_id"]) for s in steps])
    for seq, item in enumerate(steps, start=1):
        uid = int(item["user_id"])
        profile = profiles.get(str(uid), {})
        db.session.add(
            BiancaSharedSignoff(
                link_id=link.id,
                seq=seq,
                side=item["side"],
                role=item["role"],
                title=item["title"],
                user_id=uid,
                name=profile.get("display_name") or item.get("name"),
                designation=profile.get("job_title") or item.get("designation"),
                status="pending",
                pending_since=now if seq == 1 else None,
            )
        )

    link.status = "pending_approval"
    link.pending_step_seq = 1
    link.approved_at = None

    source_bia.events.append(
        BiancaApprovalEvent(
            action="shared_submitted",
            actor_id=actor.id if actor else None,
            note=note_clean
            or f"Requested sharing with {target_bia.ref_no or target_bia.org_group}",
        )
    )
    activity.record(
        "shared_submitted",
        source_bia,
        actor,
        link_id=link.id,
        target_id=target_bia.id,
        target_ref_no=target_bia.ref_no,
        target_group=target_bia.org_group,
        steps=len(steps),
    )
    db.session.flush()
    return link


def mark_closed_only(
    link: BiancaSharedLink, actor: User | None, *, note: str | None = None
) -> BiancaSharedLink:
    """Close out a cancelled BIA without joining any Shared BIA."""
    if link.status not in ASSIGNABLE_LINK_STATUSES:
        raise Conflict("Only unassigned or returned cancelled BIAs can be marked Closed Only.")
    for step in link.signoffs:
        if step.status == "pending":
            step.status = "closed"
            step.pending_since = None
    clean_note = activity.short(note)
    link.status = "closed_only"
    link.target_assessment_id = None
    link.pending_step_seq = None
    link.approved_at = None
    if clean_note:
        link.decision_note = clean_note
    source_bia = link.source_assessment
    source_bia.events.append(
        BiancaApprovalEvent(
            action="shared_closed_only",
            actor_id=actor.id if actor else None,
            note=clean_note or "Closed without shared BIA",
        )
    )
    activity.record("shared_closed_only", source_bia, actor, link_id=link.id, note=clean_note)
    db.session.flush()
    return link


def unlink(
    link: BiancaSharedLink, actor: User | None, *, note: str | None = None
) -> BiancaSharedLink:
    """Remove an active, pending, rejected, or closed-only shared BIA assignment."""
    if link.status == "pending_decision":
        raise Conflict("This cancelled BIA does not have a shared BIA link to unlink.")
    prev_target = link.target_assessment
    for step in link.signoffs:
        if step.status == "pending":
            step.status = "closed"
            step.pending_since = None
    clean_note = activity.short(note)
    link.status = "unlinked"
    link.target_assessment_id = None
    link.pending_step_seq = None
    link.approved_at = None
    if clean_note:
        link.decision_note = clean_note
    source_bia = link.source_assessment
    source_bia.events.append(
        BiancaApprovalEvent(
            action="shared_unlinked",
            actor_id=actor.id if actor else None,
            note=clean_note
            or (
                f"Unlinked from {prev_target.ref_no or prev_target.org_group}"
                if prev_target
                else "Unlinked shared BIA"
            ),
        )
    )
    activity.record(
        "shared_unlinked",
        source_bia,
        actor,
        link_id=link.id,
        previous_target_id=prev_target.id if prev_target else None,
        previous_target_ref_no=prev_target.ref_no if prev_target else None,
        note=clean_note,
    )
    db.session.flush()
    return link


def repoint_on_final(
    old_target_id: int | None, new_final: BiancaAssessment, actor: User | None = None
) -> int:
    """Carry active and pending shared group links forward when a Target Final BIA renews."""
    if not old_target_id or old_target_id == new_final.id:
        return 0
    links = db.session.scalars(
        db.select(BiancaSharedLink).where(
            BiancaSharedLink.target_assessment_id == old_target_id,
            BiancaSharedLink.status.in_(ACTIVE_OR_PENDING_LINK_STATUSES),
        )
    ).all()
    if not links:
        return 0
    for link in links:
        link.target_assessment_id = new_final.id
        activity.record(
            "shared_repointed",
            link.source_assessment,
            actor,
            link_id=link.id,
            old_target_id=old_target_id,
            target_id=new_final.id,
            target_ref_no=new_final.ref_no,
        )
    db.session.flush()
    return len(links)


def _current_step(link: BiancaSharedLink) -> BiancaSharedSignoff | None:
    if link.status != "pending_approval" or link.pending_step_seq is None:
        return None
    for step in link.signoffs:
        if step.seq == link.pending_step_seq and step.status == "pending":
            return step
    return None


def _is_link_submitter(link: BiancaSharedLink, user: User | None) -> bool:
    if user is None:
        return False
    return user.id in {link.submitted_by_id, link.cancelled_by_id}


def _can_act_on_link(link: BiancaSharedLink, user: User, perms: set[str]) -> tuple[bool, bool]:
    """Return (can_decide_directly, can_act_on_behalf)."""
    step = _current_step(link)
    if step is None:
        return False, False
    is_assigned = step.user_id == user.id
    if is_assigned:
        return True, False
    if "bianca.approval.manage" in perms and not _is_link_submitter(link, user):
        return False, True
    return False, False


def serialize_link(link: BiancaSharedLink) -> dict[str, Any]:
    src = link.source_assessment
    tgt = link.target_assessment
    current = _current_step(link)
    return {
        "id": link.id,
        "status": link.status,
        "status_label": LINK_STATUS_LABELS.get(link.status, link.status),
        "source_assessment_id": link.source_assessment_id,
        "source_prior_status": link.source_prior_status,
        "source_directorate": link.source_directorate or (src.directorate if src else None),
        "source_sub_directorate": (
            link.source_sub_directorate or (src.sub_directorate if src else None)
        ),
        "source_org_group": link.source_org_group or (src.org_group if src else None),
        "source": _ref_summary(src),
        "target_assessment_id": link.target_assessment_id,
        "target": _ref_summary(tgt),
        "cancel_reason": link.cancel_reason or (src.cancel_reason if src else None),
        "cancelled_by": link.cancelled_by.display_name if link.cancelled_by else None,
        "cancelled_at": _iso(link.cancelled_at),
        "share_note": link.share_note,
        "decision_note": link.decision_note,
        "submitted_by": link.submitted_by.display_name if link.submitted_by else None,
        "submitted_at": _iso(link.submitted_at),
        "approved_at": _iso(link.approved_at),
        "pending_step_seq": link.pending_step_seq,
        "current_step": (
            {
                "seq": current.seq,
                "side": current.side,
                "role": current.role,
                "title": current.title,
                "user_id": current.user_id,
                "name": current.name,
            }
            if current
            else None
        ),
        "signoffs": [
            {
                "id": s.id,
                "seq": s.seq,
                "side": s.side,
                "role": s.role,
                "title": s.title,
                "user_id": s.user_id,
                "name": s.name,
                "designation": s.designation,
                "status": s.status,
                "current": current is not None and s.id == current.id,
                "decided_at": _iso(s.decided_at),
                "decision_note": s.decision_note,
                "pending_since": _iso(s.pending_since),
                "on_behalf_by": s.on_behalf_by.display_name if s.on_behalf_by else None,
            }
            for s in link.signoffs
        ],
    }


def queue(
    user: User,
    permissions: set[str],
    *,
    status: str | None = None,
    directorate: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """List cancelled BIAs and their shared coverage state for the Cancelled & Shared queue."""
    rows = db.session.scalars(
        db.select(BiancaSharedLink)
        .options(
            selectinload(BiancaSharedLink.source_assessment),
            selectinload(BiancaSharedLink.target_assessment),
            selectinload(BiancaSharedLink.signoffs),
            selectinload(BiancaSharedLink.cancelled_by),
            selectinload(BiancaSharedLink.submitted_by),
        )
        .order_by(BiancaSharedLink.cancelled_at.desc(), BiancaSharedLink.id.desc())
    ).all()

    see_all = "bianca.monitor.all" in permissions or "bianca.approval.manage" in permissions
    user_org = _user_org(user)
    term = _norm(q)
    dir_filter = _norm(directorate)

    counts = {
        "total": 0,
        "pending_decision": 0,
        "pending_approval": 0,
        "active": 0,
        "rejected": 0,
        "closed_only": 0,
        "unlinked": 0,
    }
    items: list[dict[str, Any]] = []
    for link in rows:
        src = link.source_assessment
        src_dir = link.source_directorate or (src.directorate if src else None)
        src_sub = link.source_sub_directorate or (src.sub_directorate if src else None)
        src_grp = link.source_org_group or (src.org_group if src else None)

        if not see_all:
            is_signer = any(s.user_id == user.id for s in link.signoffs)
            in_org = user_org is not None and _org_key(*user_org) == _org_key(
                src_dir, src_sub, src_grp
            )
            is_actor = user.id in {
                link.cancelled_by_id,
                link.submitted_by_id,
                src.created_by_id if src else None,
            }
            if not (is_signer or in_org or is_actor):
                continue

        if dir_filter and _norm(src_dir) != dir_filter:
            continue

        if term:
            tgt = link.target_assessment
            haystack = (
                src.ref_no if src else None,
                src_dir,
                src_sub,
                src_grp,
                link.cancel_reason,
                tgt.ref_no if tgt else None,
                tgt.org_group if tgt else None,
            )
            if not any(term in (val or "").lower() for val in haystack):
                continue

        counts["total"] += 1
        if link.status in counts:
            counts[link.status] += 1

        if status and link.status != status:
            continue
        items.append(serialize_link(link))

    return {"items": items, "counts": counts}


def covered_group_map() -> dict[tuple[str, str, str], dict[str, Any]]:
    """Map normalized source org paths of active shared links to target Final BIA info."""
    rows = db.session.scalars(
        db.select(BiancaSharedLink)
        .options(selectinload(BiancaSharedLink.target_assessment))
        .where(
            BiancaSharedLink.status == "active",
            BiancaSharedLink.target_assessment_id.is_not(None),
        )
    ).all()
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for link in rows:
        tgt = link.target_assessment
        if tgt is None or tgt.status != "final":
            continue
        key = _org_key(link.source_directorate, link.source_sub_directorate, link.source_org_group)
        if not any(key):
            continue
        out[key] = {
            "link_id": link.id,
            "source_assessment_id": link.source_assessment_id,
            "target_assessment_id": tgt.id,
            "target_ref_no": tgt.ref_no,
            "target_org_group": tgt.org_group,
            "target_directorate": tgt.directorate,
            "approved_at": _iso(link.approved_at),
        }
    return out


def active_sources_by_target(
    target_ids: list[int] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    """Map target Final BIA id -> active covered groups list."""
    stmt = (
        db.select(BiancaSharedLink)
        .options(selectinload(BiancaSharedLink.source_assessment))
        .where(
            BiancaSharedLink.status == "active",
            BiancaSharedLink.target_assessment_id.is_not(None),
        )
    )
    if target_ids is not None:
        if not target_ids:
            return {}
        stmt = stmt.where(BiancaSharedLink.target_assessment_id.in_(target_ids))
    rows = db.session.scalars(stmt).all()
    out: dict[int, list[dict[str, Any]]] = {}
    for link in rows:
        if link.target_assessment_id is None:
            continue
        src = link.source_assessment
        out.setdefault(link.target_assessment_id, []).append(
            {
                "link_id": link.id,
                "source_assessment_id": link.source_assessment_id,
                "source_ref_no": src.ref_no if src else None,
                "org_group": link.source_org_group or (src.org_group if src else None),
                "sub_directorate": link.source_sub_directorate
                or (src.sub_directorate if src else None),
                "directorate": link.source_directorate or (src.directorate if src else None),
                "approved_at": _iso(link.approved_at),
            }
        )
    return out


def link_for_source(source_bia_id: int) -> dict[str, Any] | None:
    link = db.session.scalar(
        db.select(BiancaSharedLink)
        .options(
            selectinload(BiancaSharedLink.source_assessment),
            selectinload(BiancaSharedLink.target_assessment),
            selectinload(BiancaSharedLink.signoffs),
            selectinload(BiancaSharedLink.cancelled_by),
            selectinload(BiancaSharedLink.submitted_by),
        )
        .where(BiancaSharedLink.source_assessment_id == source_bia_id)
    )
    return serialize_link(link) if link else None


def shared_target_ids_for_org(
    org: tuple[str, str, str] | None, *, include_directorate: str | None = None
) -> set[int]:
    """Return Target BIA ids accessible to a user via active shared coverage."""
    rows = db.session.scalars(
        db.select(BiancaSharedLink).where(
            BiancaSharedLink.status == "active",
            BiancaSharedLink.target_assessment_id.is_not(None),
        )
    ).all()
    out: set[int] = set()
    norm_org = _org_key(*org) if org else None
    norm_dir = _norm(include_directorate)
    for link in rows:
        if link.target_assessment_id is None:
            continue
        link_key = _org_key(
            link.source_directorate, link.source_sub_directorate, link.source_org_group
        )
        if norm_org and link_key == norm_org:
            out.add(link.target_assessment_id)
        elif norm_dir and link_key[0] == norm_dir:
            out.add(link.target_assessment_id)
    return out


def has_active_share_access(bia: BiancaAssessment, user: User) -> bool:
    org = _user_org(user)
    if not org:
        return False
    return bia.id in shared_target_ids_for_org(org)


# --- Approvals integration ------------------------------------------------------------------


def _pending_links() -> list[BiancaSharedLink]:
    return list(
        db.session.scalars(
            db.select(BiancaSharedLink)
            .options(
                selectinload(BiancaSharedLink.source_assessment),
                selectinload(BiancaSharedLink.target_assessment),
                selectinload(BiancaSharedLink.signoffs),
                selectinload(BiancaSharedLink.submitted_by),
            )
            .where(BiancaSharedLink.status == "pending_approval")
            .order_by(BiancaSharedLink.submitted_at.asc(), BiancaSharedLink.id.asc())
        ).all()
    )


def _waiting_shared_row(
    link: BiancaSharedLink,
    step: BiancaSharedSignoff,
    *,
    is_participant: bool = False,
    steps_before_mine: int | None = None,
) -> dict[str, Any]:
    src = link.source_assessment
    tgt = link.target_assessment
    tgt_cfg = config.load(tgt) if tgt else config.load()
    highest = calc.highest_category([fn.category for fn in tgt.functions], tgt_cfg) if tgt else None
    now = now_utc()
    current = _current_step(link)
    since = (current.pending_since if current else None) or step.pending_since or link.submitted_at
    since_dt = since or now
    submitter = link.submitted_by
    row: dict[str, Any] = {
        "kind": "shared",
        "id": link.id,
        "shared_link_id": link.id,
        "ref_no": src.ref_no if src else f"#{link.source_assessment_id}",
        "org_group": link.source_org_group or (src.org_group if src else None),
        "sub_directorate": link.source_sub_directorate or (src.sub_directorate if src else None),
        "directorate": link.source_directorate or (src.directorate if src else None),
        "target_id": tgt.id if tgt else None,
        "target_ref_no": tgt.ref_no if tgt else None,
        "target_org_group": tgt.org_group if tgt else None,
        "functions": len(tgt.functions) if tgt else 0,
        "highest_category": highest,
        "reason": "shared_bia",
        "step": current.role if current else step.role,
        "step_title": (
            f"Shared BIA · [{current.side.capitalize()}] {current.title}"
            if current
            else f"Shared BIA · [{step.side.capitalize()}] {step.title}"
        ),
        "signer": current.name if current else step.name,
        "approver": step.name,
        "approver_id": step.user_id,
        "my_step": step.role,
        "my_step_title": f"[{step.side.capitalize()}] {step.title}",
        "submitted_by": (submitter.display_name or submitter.username) if submitter else None,
        "submitted_at": _iso(link.submitted_at),
        "pending_since": _iso(since),
        "waiting_since": _iso(since_dt),
        "working_days_waiting": working_days_between(since_dt, now) if since else None,
        "is_participant": is_participant,
    }
    if steps_before_mine is not None:
        row["steps_before_mine"] = steps_before_mine
    return row


def inbox(user: User) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for link in _pending_links():
        step = _current_step(link)
        if step is None or step.user_id != user.id:
            continue
        items.append(_waiting_shared_row(link, step))
    return items


def upcoming(user: User) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for link in _pending_links():
        current = _current_step(link)
        if current is None:
            continue
        my_step = next(
            (
                s
                for s in link.signoffs
                if s.user_id == user.id and s.status == "pending" and s.seq > current.seq
            ),
            None,
        )
        if my_step is None:
            continue
        ahead = sum(
            1 for s in link.signoffs if s.status == "pending" and current.seq <= s.seq < my_step.seq
        )
        items.append(_waiting_shared_row(link, my_step, steps_before_mine=ahead))
    return items


def history(user: User, *, action: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
    rows = db.session.scalars(
        db.select(BiancaSharedSignoff)
        .options(
            selectinload(BiancaSharedSignoff.link).selectinload(BiancaSharedLink.source_assessment),
            selectinload(BiancaSharedSignoff.link).selectinload(BiancaSharedLink.target_assessment),
        )
        .where(
            BiancaSharedSignoff.status.in_(("approved", "rejected")),
            (
                (BiancaSharedSignoff.decided_by_id == user.id)
                | (
                    BiancaSharedSignoff.decided_by_id.is_(None)
                    & (BiancaSharedSignoff.user_id == user.id)
                )
            ),
        )
        .order_by(BiancaSharedSignoff.decided_at.desc(), BiancaSharedSignoff.id.desc())
    ).all()

    term = _norm(q)
    items: list[dict[str, Any]] = []
    for step in rows:
        link = step.link
        if action and step.status != action:
            continue
        src = link.source_assessment
        tgt = link.target_assessment
        if term and not any(
            term in (v or "").lower()
            for v in (
                src.ref_no if src else None,
                link.source_org_group,
                link.source_directorate,
                tgt.ref_no if tgt else None,
                tgt.org_group if tgt else None,
            )
        ):
            continue
        items.append(
            {
                "kind": "shared",
                "id": step.id,
                "shared_link_id": link.id,
                "action": step.status,
                "role": step.role,
                "role_title": f"Shared BIA · [{step.side.capitalize()}] {step.title}",
                "step_title": f"Shared BIA · [{step.side.capitalize()}] {step.title}",
                "note": step.decision_note,
                "at": _iso(step.decided_at),
                "decided_at": _iso(step.decided_at),
                "assessment": {
                    "kind": "shared",
                    "id": link.id,
                    "shared_link_id": link.id,
                    "ref_no": src.ref_no if src else f"#{link.source_assessment_id}",
                    "org_group": link.source_org_group or (src.org_group if src else None),
                    "directorate": link.source_directorate or (src.directorate if src else None),
                    "target_ref_no": tgt.ref_no if tgt else None,
                    "target_org_group": tgt.org_group if tgt else None,
                    "status": link.status,
                    "pending_role": None,
                    "in_revision": False,
                    "highest_category": None,
                },
            }
        )
    return items


def board(
    actor: User,
    *,
    step: str | None = None,
    approver_id: int | None = None,
    level: str | None = None,
    category: str | None = None,
    q: str | None = None,
    include_steps: bool = False,
) -> list[dict[str, Any]]:
    now = now_utc()
    s_cfg = bianca_settings.get()
    reminder_days = int(s_cfg.get("reminder_after_days", 3))
    escalation_days = int(s_cfg.get("escalate_after_days", 7))
    term = _norm(q)
    active_steps = _step_lookup(config.load()) if include_steps else {}

    items: list[dict[str, Any]] = []
    for link in _pending_links():
        signoff = _current_step(link)
        if signoff is None:
            continue
        src = link.source_assessment
        tgt = link.target_assessment
        tgt_cfg = config.load(tgt) if tgt else config.load()
        highest = (
            calc.highest_category([fn.category for fn in tgt.functions], tgt_cfg) if tgt else None
        )
        since = signoff.pending_since or link.submitted_at or now
        wait_days = max(0, working_days_between(since, now))
        reminders = signoff.reminders_sent or 0
        escalated_at = signoff.escalated_at.date().isoformat() if signoff.escalated_at else None
        row_level = (
            "escalated"
            if escalated_at or wait_days >= escalation_days
            else "reminder"
            if wait_days >= reminder_days
            else "ok"
        )
        if step and signoff.role != step:
            continue
        if approver_id and signoff.user_id != approver_id:
            continue
        if level and row_level != level:
            continue
        if category and highest != category:
            continue
        if term and not any(
            term in (v or "").lower()
            for v in (
                src.ref_no if src else None,
                link.source_org_group,
                link.source_sub_directorate,
                link.source_directorate,
                tgt.ref_no if tgt else None,
                tgt.org_group if tgt else None,
                signoff.name,
            )
        ):
            continue
        can_direct, can_behalf = _can_act_on_link(link, actor, {"bianca.approval.manage"})
        entry: dict[str, Any] = {
            "kind": "shared",
            "id": link.id,
            "shared_link_id": link.id,
            "ref_no": src.ref_no if src else f"#{link.source_assessment_id}",
            "org_group": link.source_org_group or (src.org_group if src else None),
            "sub_directorate": link.source_sub_directorate,
            "directorate": link.source_directorate,
            "target_id": tgt.id if tgt else None,
            "target_ref_no": tgt.ref_no if tgt else None,
            "target_org_group": tgt.org_group if tgt else None,
            "functions": len(tgt.functions) if tgt else 0,
            "highest_category": highest,
            "step": signoff.role,
            "step_title": f"Shared BIA · [{signoff.side.capitalize()}] {signoff.title}",
            "approver_id": signoff.user_id,
            "approver": signoff.name,
            "waiting_since": since.date().isoformat(),
            "working_days_waiting": wait_days,
            "reminders_sent": reminders,
            "escalated_at": escalated_at,
            "level": row_level,
            "submitted_at": _iso(link.submitted_at),
            "working_days_in_signoff": max(
                0, working_days_between(link.submitted_at or since, now)
            ),
            "can_act": can_direct or can_behalf,
        }
        if include_steps:
            src_steps = _step_lookup(config.load(src)) if src else {}
            tgt_steps = _step_lookup(tgt_cfg)
            entry["steps"] = [
                {
                    "key": f"{s.side}:{s.role}",
                    "side": s.side,
                    "role": s.role,
                    "title": f"[{s.side.capitalize()}] {s.title}",
                    "bcm_role": (
                        (src_steps if s.side == "origin" else tgt_steps).get(s.role)
                        or active_steps.get(s.role)
                        or {}
                    ).get("bcm_role"),
                    "name": s.name,
                    "status": s.status,
                    "current": s.id == signoff.id,
                    "on_behalf_by": s.on_behalf_by.display_name if s.on_behalf_by else None,
                }
                for s in link.signoffs
            ]
        items.append(entry)
    return items


def detail(link: BiancaSharedLink, user: User, permissions: set[str]) -> dict[str, Any]:
    can_direct, can_behalf = _can_act_on_link(link, user, permissions)
    data = serialize_link(link)
    data["can_decide"] = can_direct
    data["can_act_on_behalf"] = can_behalf
    return data


def approve(
    link: BiancaSharedLink,
    user: User,
    permissions: set[str],
    *,
    note: str | None = None,
) -> BiancaSharedLink:
    """Approve the current Shared BIA sign-off step (or advance / activate)."""
    if link.status != "pending_approval":
        raise Conflict("This Shared BIA request is not waiting for approval.")
    step = _current_step(link)
    if step is None:
        raise Conflict("This Shared BIA request has no pending approval step.")

    can_direct, can_behalf = _can_act_on_link(link, user, permissions)
    if not (can_direct or can_behalf):
        if _is_link_submitter(link, user) and "bianca.approval.manage" in permissions:
            raise Forbidden(
                "You submitted or cancelled this BIA, so you cannot approve it on behalf."
            )
        raise Forbidden("Only the assigned approver or BCM admin can approve this step.")

    now = now_utc()
    clean_note = (note or "").strip() or None
    step.status = "approved"
    step.decided_at = now
    step.decided_by_id = user.id
    step.decision_note = clean_note

    next_step = next(
        (s for s in link.signoffs if s.seq > step.seq and s.status == "pending"),
        None,
    )
    src = link.source_assessment
    tgt = link.target_assessment

    if next_step is not None:
        next_step.pending_since = now
        link.pending_step_seq = next_step.seq
        src.events.append(
            BiancaApprovalEvent(
                action="shared_approved",
                role=step.role,
                actor_id=user.id,
                note=clean_note,
            )
        )
        activity.record(
            "shared_approved",
            src,
            user,
            link_id=link.id,
            step=step.role,
            side=step.side,
            on_behalf=can_behalf and not can_direct,
            target_id=tgt.id if tgt else None,
            target_ref_no=tgt.ref_no if tgt else None,
            note=activity.short(clean_note),
        )
    else:
        link.status = "active"
        link.pending_step_seq = None
        link.approved_at = now
        link.decision_note = clean_note
        src.events.append(
            BiancaApprovalEvent(
                action="shared_activated",
                role=step.role,
                actor_id=user.id,
                note=f"Shared with {tgt.ref_no or tgt.org_group}" if tgt else "Shared BIA approved",
            )
        )
        activity.record(
            "shared_activated",
            src,
            user,
            link_id=link.id,
            target_id=tgt.id if tgt else None,
            target_ref_no=tgt.ref_no if tgt else None,
            target_group=tgt.org_group if tgt else None,
            on_behalf=can_behalf and not can_direct,
        )

    db.session.flush()
    return link


def reject(
    link: BiancaSharedLink,
    user: User,
    permissions: set[str],
    *,
    reason: str | None = None,
) -> BiancaSharedLink:
    """Return a Shared BIA request to the Cancelled & Shared queue without reopening draft."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed({"note": "Say why this Shared BIA link is being returned."})
    if link.status != "pending_approval":
        raise Conflict("This Shared BIA request is not waiting for approval.")
    step = _current_step(link)
    if step is None:
        raise Conflict("This Shared BIA request has no pending approval step.")

    can_direct, can_behalf = _can_act_on_link(link, user, permissions)
    if not (can_direct or can_behalf):
        if _is_link_submitter(link, user) and "bianca.approval.manage" in permissions:
            raise Forbidden(
                "You submitted or cancelled this BIA, so you cannot intervene in its approval."
            )
        raise Forbidden("Only the assigned approver or BCM admin can return this request.")

    now = now_utc()
    step.status = "rejected"
    step.decided_at = now
    step.decided_by_id = user.id
    step.decision_note = activity.short(clean_reason)

    for other in link.signoffs:
        if other.id != step.id and other.status == "pending":
            other.status = "closed"
            other.pending_since = None

    link.status = "rejected"
    link.pending_step_seq = None
    link.decision_note = activity.short(clean_reason)

    src = link.source_assessment
    tgt = link.target_assessment
    src.events.append(
        BiancaApprovalEvent(
            action="shared_rejected",
            role=step.role,
            actor_id=user.id,
            note=activity.short(clean_reason),
        )
    )
    activity.record(
        "shared_rejected",
        src,
        user,
        link_id=link.id,
        step=step.role,
        side=step.side,
        target_id=tgt.id if tgt else None,
        target_ref_no=tgt.ref_no if tgt else None,
        note=activity.short(clean_reason),
    )
    db.session.flush()
    return link


def nudge(link: BiancaSharedLink, actor: User) -> tuple[BiancaSharedLink, bool]:
    """Remind the current Shared BIA approver now; once per step per day."""
    if link.status != "pending_approval":
        raise Conflict("This Shared BIA request is not waiting for approval.")
    step = _current_step(link)
    if step is None or step.status != "pending":
        raise Conflict("This Shared BIA request has no sign-off step waiting.")
    if step.user_id is None:
        raise Conflict("This step has no assigned signer yet.")

    now = now_utc()
    if step.last_reminded_at and local(step.last_reminded_at).date() == local(now).date():
        raise Conflict("The approver was already reminded today. Try again tomorrow.")

    step.reminders_sent = (step.reminders_sent or 0) + 1
    step.last_reminded_at = now
    src = link.source_assessment
    src.events.append(
        BiancaApprovalEvent(
            action="shared_nudged",
            role=step.role,
            actor_id=actor.id,
            to_user_id=step.user_id,
        )
    )
    db.session.flush()

    from . import approval

    cfg = config.load(src)
    signer = db.session.get(User, step.user_id) if step.user_id else None
    step_title = f"Shared BIA · [{step.side.capitalize()}] {step.title}"
    since = step.pending_since or link.submitted_at or link.created_at or now
    days = max(0, working_days_between(since, now))
    sent = False
    send_err: str | None = None
    if signer and signer.email:
        sent, send_err = approval._send_template_result(
            "reminder_manual",
            signer.email,
            src,
            cfg,
            f"/bianca/approval/shared/{link.id}",
            "Review Shared BIA in BCM Tools",
            context={
                "actor_name": actor.display_name or actor.username,
                "step_title": step_title,
                "days_waiting": days,
                "approver_name": signer.display_name or signer.username,
            },
            actions=None,
        )
    else:
        send_err = "Signer has no email address."

    signer_name = signer.display_name if signer else None
    if sent:
        activity.record(
            "shared_nudged",
            src,
            actor,
            link_id=link.id,
            role=step.role,
            side=step.side,
            to_name=signer_name,
        )
    else:
        activity.record_failure(
            "shared_nudged",
            src,
            actor,
            role=step.role,
            to_name=signer_name,
            error=send_err
            or activity.last_mail_error([signer.email] if signer and signer.email else [], src),
        )
    return link, sent


def reassign(
    link: BiancaSharedLink,
    actor: User,
    user_id: int,
    reason: str | None,
    role: str | None = None,
) -> tuple[BiancaSharedLink, bool]:
    """Assign/reassign a pending Shared BIA sign-off step (current or admin-selected)."""
    from . import approval

    if link.status != "pending_approval":
        raise Conflict("This Shared BIA request is not waiting for approval.")
    if _is_link_submitter(link, actor):
        raise Forbidden(
            "You submitted or cancelled this BIA, so you cannot intervene in its approval."
        )
    current = _current_step(link)
    if current is None or current.status != "pending":
        raise Conflict("This Shared BIA request has no sign-off step waiting.")

    admin = approval.is_admin(actor)
    if role:
        selected = next(
            (s for s in link.signoffs if f"{s.side}:{s.role}" == role),
            None,
        )
        if selected is None:
            selected = next(
                (s for s in link.signoffs if s.role == role and s.status != "approved"),
                None,
            ) or next((s for s in link.signoffs if s.role == role), None)
        if selected is None:
            raise ValidationFailed({"role": "Choose a valid sign-off step."})
        if selected.id != current.id:
            if not admin:
                raise Forbidden("Only an Administrator can assign another approval step.")
            if selected.status == "approved":
                raise Conflict("This step has already been approved.")
            if selected.seq < current.seq:
                raise Conflict("This step has already passed.")
        step = selected
    else:
        step = current

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed({"reason": "Say why the step moves to someone else."})
    target = db.session.get(User, user_id)
    if target is None or not target.is_active:
        raise ValidationFailed({"user_id": "Choose an active user."})
    if target.id == step.user_id:
        raise ValidationFailed({"user_id": "This user already holds the step."})
    if "bianca.access" not in rbac.permission_codes(target):
        raise ValidationFailed({"user_id": "This user does not have BIA access."})
    if _is_link_submitter(link, target):
        raise ValidationFailed(
            {
                "user_id": (
                    "The user who submitted or cancelled this Shared BIA "
                    "cannot be assigned as a signer."
                )
            }
        )

    src = link.source_assessment
    tgt = link.target_assessment
    side_bia = src if step.side == "origin" else tgt
    side_cfg = config.load(side_bia) if side_bia is not None else config.load()
    step_cfg = (
        _step_lookup(side_cfg).get(step.role) or _step_lookup(config.load()).get(step.role) or {}
    )
    if bcm_role := step_cfg.get("bcm_role"):
        if problem := config.signer_problem(target.id, bcm_role):
            raise ValidationFailed({"user_id": problem})

    previous_id = step.user_id
    previous = db.session.get(User, previous_id) if previous_id else None
    now = now_utc()
    is_current = step.id == current.id
    step.user_id = target.id
    step.name = target.display_name or target.username
    step.designation = target.job_title
    step.status = "pending"
    if is_current:
        step.pending_since = now
        step.reminders_sent = 0
        step.last_reminded_at = None
        step.escalated_at = None

    src.events.append(
        BiancaApprovalEvent(
            action="shared_reassigned",
            role=step.role,
            actor_id=actor.id,
            note=clean_reason,
            from_user_id=previous_id,
            to_user_id=target.id,
        )
    )
    activity.record(
        "shared_reassigned",
        src,
        actor,
        link_id=link.id,
        role=step.role,
        side=step.side,
        from_name=previous.display_name if previous else None,
        to_name=target.display_name or target.username,
        note=activity.short(clean_reason),
    )
    db.session.flush()

    cfg = config.load(src)
    step_title = f"Shared BIA · [{step.side.capitalize()}] {step.title}"
    sent = False
    target_err: str | None = None
    if target.email:
        sent, target_err = approval._send_template_result(
            "reassigned_to",
            target.email,
            src,
            cfg,
            f"/bianca/approval/shared/{link.id}",
            "Review Shared BIA in BCM Tools" if is_current else "Open Shared BIA",
            context={
                "step_title": step_title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "new_signer": target.display_name or target.username,
            },
            actions=None,
        )
    else:
        target_err = "New signer has no email address."
    if not sent:
        approval._record_email_failure(
            src,
            actor,
            [target.email] if target.email else [],
            role=step.role,
            to_name=target.display_name or target.username,
            error=target_err,
        )
    if previous and previous.email and previous.id != target.id:
        prev_sent, prev_err = approval._send_template_result(
            "reassigned_from",
            previous.email,
            src,
            cfg,
            f"/bianca/approval/shared/{link.id}",
            "Open Shared BIA",
            context={
                "step_title": step_title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "new_signer": target.display_name or target.username,
            },
        )
        if not prev_sent:
            approval._record_email_failure(
                src,
                actor,
                [previous.email],
                role=step.role,
                to_name=previous.display_name or previous.username,
                error=prev_err,
            )
    return link, sent


def approve_on_behalf(
    link: BiancaSharedLink,
    actor: User,
    reason: str | None,
    filename: str | None,
    data: bytes,
) -> tuple[BiancaSharedLink, bool]:
    """Approve the current Shared BIA step on behalf of its approver, with reason and evidence."""
    from . import approval

    if link.status != "pending_approval":
        raise Conflict("This Shared BIA request is not waiting for approval.")
    if _is_link_submitter(link, actor):
        raise Forbidden(
            "You submitted or cancelled this BIA, so you cannot intervene in its approval."
        )
    step = _current_step(link)
    if step is None or step.status != "pending":
        raise Conflict("This Shared BIA request has no sign-off step waiting.")

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed(
            {"reason": "Say how the approver approved (e.g. by email on 12 Oct)."}
        )
    approver_id = step.user_id
    approver = db.session.get(User, approver_id) if approver_id else None
    if approver_id == actor.id:
        raise Conflict("You are the assigned signer of this step. Approve it normally instead.")
    if _is_link_submitter(link, approver):
        raise Conflict(
            "This step's approver submitted or cancelled this Shared BIA and can't approve it."
            " Reassign the step to someone else first."
        )

    src = link.source_assessment
    tgt = link.target_assessment
    attachment = attachments.store_evidence(src, actor, filename, data)
    now = now_utc()
    step.status = "approved"
    step.decided_at = now
    step.decided_by_id = actor.id
    step.on_behalf_by_id = actor.id
    step.decision_note = clean_reason

    src.events.append(
        BiancaApprovalEvent(
            action="shared_approved_on_behalf",
            role=step.role,
            actor_id=actor.id,
            note=f"{clean_reason} [Evidence: {attachment.filename}]",
            from_user_id=approver_id,
        )
    )

    next_step = next(
        (s for s in link.signoffs if s.seq > step.seq and s.status == "pending"),
        None,
    )
    if next_step is not None:
        next_step.pending_since = now
        link.pending_step_seq = next_step.seq
        activity.record(
            "shared_approved_on_behalf",
            src,
            actor,
            link_id=link.id,
            role=step.role,
            side=step.side,
            approver=approver.display_name if approver else None,
            attachment_name=attachment.filename,
            target_id=tgt.id if tgt else None,
            target_ref_no=tgt.ref_no if tgt else None,
            note=activity.short(clean_reason),
        )
    else:
        link.status = "active"
        link.pending_step_seq = None
        link.approved_at = now
        link.decision_note = clean_reason
        src.events.append(
            BiancaApprovalEvent(
                action="shared_activated",
                role=step.role,
                actor_id=actor.id,
                note=f"Shared with {tgt.ref_no or tgt.org_group}" if tgt else "Shared BIA approved",
            )
        )
        activity.record(
            "shared_approved_on_behalf",
            src,
            actor,
            link_id=link.id,
            role=step.role,
            side=step.side,
            approver=approver.display_name if approver else None,
            attachment_name=attachment.filename,
            target_id=tgt.id if tgt else None,
            target_ref_no=tgt.ref_no if tgt else None,
            note=activity.short(clean_reason),
        )
        activity.record(
            "shared_activated",
            src,
            actor,
            link_id=link.id,
            target_id=tgt.id if tgt else None,
            target_ref_no=tgt.ref_no if tgt else None,
            target_group=tgt.org_group if tgt else None,
            on_behalf=True,
        )

    db.session.flush()

    cfg = config.load(src)
    step_title = f"Shared BIA · [{step.side.capitalize()}] {step.title}"
    if approver and approver.email:
        approver_sent, approver_err = approval._send_template_result(
            "approved_on_behalf",
            approver.email,
            src,
            cfg,
            f"/bianca/approval/shared/{link.id}",
            "Open Shared BIA",
            context={
                "step_title": step_title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "approver_name": approver.display_name or approver.username,
            },
        )
        if not approver_sent:
            approval._record_email_failure(
                src,
                actor,
                [approver.email],
                role=step.role,
                to_name=approver.display_name or approver.username,
                error=approver_err,
            )

    sent = True
    if next_step is not None and next_step.user_id:
        next_signer = db.session.get(User, next_step.user_id)
        if next_signer and next_signer.email:
            next_title = f"Shared BIA · [{next_step.side.capitalize()}] {next_step.title}"
            sent, next_err = approval._send_template_result(
                "submitted",
                next_signer.email,
                src,
                cfg,
                f"/bianca/approval/shared/{link.id}",
                "Review Shared BIA in BCM Tools",
                context={
                    "step_title": next_title,
                    "approver_name": next_signer.display_name or next_signer.username,
                    "actor_name": actor.display_name or actor.username,
                },
                actions=None,
            )
            if not sent:
                approval._record_email_failure(
                    src,
                    actor,
                    [next_signer.email],
                    role=next_step.role,
                    to_name=next_signer.display_name or next_signer.username,
                    error=next_err,
                )
        else:
            sent = False

    return link, sent
