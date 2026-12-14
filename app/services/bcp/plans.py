"""BCP > Manage: which Groups need a BCP, making one from the Group's final BIA, and who may
open or change it.

A Group needs a BCP when its latest final BIA has a business function in a category the BCP
configuration's scope requires (Business Critical by default). Only that BIA's BCM coordinator
or alternate makes and edits the BCP (D27); a Group has one BCP at most (draft, in approval or
final; a final one changes only through its renewal), however many final BIAs it has. A holder of
`bcp.manage_all` (BCM Admin and the Administrator, decision 5 Dec 2026 replacing D39's "BCM Admin
only reads") may do both for every Group.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...extensions import db
from ...models import BcpEvent, BcpPlan, BiancaAssessment, OrganizationUnit, User
from ...models.bcp.plan import ENDED
from ..admin import audit, rbac
from ..scca.workdays import local_today
from . import (
    attachments,
    completeness,
    config,
    copy,
    images,
    signers,
    sync,
    template,
    ui_names,
)

PATH = ("directorate", "sub_directorate", "org_group")


def path_of(row) -> tuple[str, str, str]:
    directorate, sub_directorate, org_group = ((getattr(row, f) or "").strip() for f in PATH)
    return directorate, sub_directorate, org_group


def _normalised(column):
    return db.func.trim(db.func.coalesce(column, ""))


def latest_final_bias() -> list[BiancaAssessment]:
    """The latest final BIA of each Group (directorate, sub directorate, group)."""
    rows = db.session.scalars(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.status == "final")
        .order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc())
    )
    latest: dict[tuple, BiancaAssessment] = {}
    for row in rows:
        latest.setdefault(path_of(row), row)
    return list(latest.values())


def required_categories() -> list[str]:
    return config.load().payload["scope"]["required_categories"]


def critical_count(bia: BiancaAssessment, categories: list[str] | None = None) -> int:
    categories = categories if categories is not None else required_categories()
    return sum(1 for fn in bia.functions if fn.category in categories)


def active_plan_for(path: tuple[str, str, str], *, lock: bool = False) -> BcpPlan | None:
    """The Group's BCP that isn't ended: being written, in approval or in force (final)."""
    query = db.select(BcpPlan).where(BcpPlan.status.not_in(ENDED))
    for field, value in zip(PATH, path, strict=True):
        query = query.where(_normalised(getattr(BcpPlan, field)) == value)
    query = query.order_by(BcpPlan.id.desc()).limit(1)
    if lock:
        # A locking read sees the BCPs committed since this request began: a plain read keeps
        # MySQL's snapshot from before the wait, and would miss the BCP another request just made.
        query = query.with_for_update()
    return db.session.scalar(query)


def _lock_group(path: tuple[str, str, str]) -> None:
    """Make BCP creation of one Group wait its turn: lock the Group's unit of the organization
    structure. The BIA lock alone isn't enough while a Group can have two final BIAs (each
    coordinator would lock a different one and both make a BCP)."""
    db.session.scalar(
        db.select(OrganizationUnit.id)
        .where(
            *(
                getattr(OrganizationUnit, field) == value
                for field, value in zip(PATH, path, strict=True)
            )
        )
        .with_for_update()
    )


MANAGE_ALL = "bcp.manage_all"


def manages_all(user: User | None) -> bool:
    """May this user make and change any Group's BCP, not only the Groups they coordinate?"""
    return user is not None and MANAGE_ALL in rbac.permission_codes(user)


def _coordinates(bia: BiancaAssessment, user: User) -> bool:
    return user.id in (bia.bcm_coordinator_id, bia.bcm_alternate_id)


def may_create(bia: BiancaAssessment, user: User) -> bool:
    codes = rbac.permission_codes(user)
    return MANAGE_ALL in codes or ("bcp.create" in codes and _coordinates(bia, user))


def eligible(user: User) -> list[dict]:
    categories = required_categories()
    items = []
    for bia in latest_final_bias():
        critical = critical_count(bia, categories)
        if not critical or not may_create(bia, user) or active_plan_for(path_of(bia)):
            continue
        items.append(
            {
                "bia_id": bia.id,
                "bia_ref_no": bia.ref_no,
                "finalised_at": bia.finalised_at.isoformat() + "Z" if bia.finalised_at else None,
                "directorate": bia.directorate,
                "sub_directorate": bia.sub_directorate,
                "org_group": bia.org_group,
                "functions": len(bia.functions),
                "critical": critical,
            }
        )
    return sorted(items, key=lambda item: (item["org_group"] or "").lower())


# Two coordinators creating at once may still pick the same number (the year's first one has no
# row to lock): the loser takes the next free number instead of failing.
REF_NO_ATTEMPTS = 3


def next_ref_no(on: date) -> str:
    prefix = f"BCP-{on.year}-"
    # A locking read: it sees numbers committed since this transaction began and makes a
    # concurrent create wait on the year's latest number until this one commits.
    latest = db.session.scalar(
        db.select(BcpPlan.ref_no)
        .where(BcpPlan.ref_no.like(f"{prefix}%"))
        .order_by(BcpPlan.ref_no.desc())
        .limit(1)
        .with_for_update()
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


def add_numbered(plan: BcpPlan) -> None:
    """Add a new BCP with its number, taking the next free one when another took it first."""
    for attempt in range(1, REF_NO_ATTEMPTS + 1):
        try:
            with db.session.begin_nested():
                db.session.add(plan)
                db.session.flush()
            break
        except IntegrityError:
            if attempt == REF_NO_ATTEMPTS:
                raise
            with db.session.no_autoflush:
                plan.ref_no = next_ref_no(local_today())


def create(bia_id: int, actor: User) -> BcpPlan:
    bia = db.session.scalar(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.id == bia_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if bia is None:
        raise NotFound()
    if not may_create(bia, actor):
        raise Forbidden(
            "Only the Group's BCM coordinator or alternate, or BCM Admin, can create its BCP."
        )
    latest = next((row for row in latest_final_bias() if path_of(row) == path_of(bia)), None)
    if bia.status != "final" or latest is None or latest.id != bia.id:
        raise Conflict("This BIA is not the Group's latest final BIA.")
    if not critical_count(bia):
        raise Conflict("This Group has no business critical function in its final BIA.")
    _lock_group(path_of(bia))
    if existing := active_plan_for(path_of(bia), lock=True):
        if existing.status == "final":
            raise Conflict(
                f"This Group already has a BCP: {existing.ref_no} is in force. Renew it instead."
            )
        raise Conflict(f"This Group already has a BCP: {existing.ref_no} is being written.")
    version = config.active_version() or config.seed()
    plan = BcpPlan(
        ref_no=next_ref_no(local_today()),
        name=bia.org_group or bia.ref_no or "BCP",
        config_version_id=version.id,
        status="draft",
        created_by_id=actor.id,
        updated_by_id=actor.id,
    )
    copy.from_bia(plan, bia)
    copy.workarounds(plan, version.payload)
    template.fill_defaults(plan, bia, version.payload, actor, only_empty=False)
    plan.events.append(BcpEvent(action="created", actor_id=actor.id, detail={"bia": bia.ref_no}))
    add_numbered(plan)
    audit.record("bcp.created", actor, target=plan, detail={"ref_no": plan.ref_no})
    db.session.commit()
    return plan


def can_view(plan: BcpPlan, user: User) -> bool:
    is_signer = any(s.user_id == user.id or s.on_behalf_by_id == user.id for s in plan.signoffs)
    return (
        user.id in (plan.coordinator_id, plan.alternate_id, plan.created_by_id)
        or is_signer
        or _monitors(plan, user)
        # Whoever may change every BCP may open every BCP too.
        or manages_all(user)
    )


def _monitors(plan: BcpPlan, user: User) -> bool:
    """BCP Monitoring opens any BCP with bcp.view_all, the BCPs of one's own directorate with
    bcp.monitor (as BIA Monitoring)."""
    codes = set(rbac.permission_codes(user))
    if "bcp.view_all" in codes:
        return True
    mine = (user.directorate or "").strip()
    return "bcp.monitor" in codes and bool(mine) and (plan.directorate or "").strip() == mine


def can_edit(plan: BcpPlan, user: User) -> bool:
    return plan.status == "draft" and (
        manages_all(user) or user.id in (plan.coordinator_id, plan.alternate_id)
    )


LOCKED = {
    "in_approval": "This BCP is in approval and can't be changed.",
    "final": "This BCP is final and can't be changed.",
    "invalid": "This BCP is invalid (the organization changed) and can't be changed.",
    "cancelled": "This BCP was cancelled and can't be changed.",
    "superseded": "This BCP was superseded and can't be changed.",
}


def edit_refusal(plan: BcpPlan, user: User) -> str | None:
    """Why `user` can't change `plan` (None when they can), worded by its status."""
    if plan.status != "draft":
        return LOCKED.get(plan.status, "Only a draft BCP can be changed.")
    if not manages_all(user) and user.id not in (plan.coordinator_id, plan.alternate_id):
        return "Only the Group's BCM coordinator or alternate, or BCM Admin, can change this BCP."
    return None


# --- What the pages read ------------------------------------------------------------------------


def _iso(value) -> str | None:
    return value.isoformat() + "Z" if value else None


def _person(user_id: int | None) -> dict | None:
    user = db.session.get(User, user_id) if user_id else None
    if user is None:
        return None
    return {
        "id": user.id,
        "name": user.display_name or user.email,
        "nik": user.employee_id,
        "phone": user.mobile_phone,
        "email": user.email,
    }


def bia_version(plan: BcpPlan) -> int | None:
    """The BCP's BIA as the Group's n-th final BIA, from 1 (D61, "BIA Version" of the
    production Inquiry BCP)."""
    if plan.bia_finalised_at is None:
        return None
    query = db.select(db.func.count(BiancaAssessment.id)).where(
        BiancaAssessment.status == "final",
        BiancaAssessment.finalised_at < plan.bia_finalised_at,
    )
    for field, value in zip(PATH, path_of(plan), strict=True):
        query = query.where(_normalised(getattr(BiancaAssessment, field)) == value)
    return (db.session.scalar(query) or 0) + 1


def events(plan: BcpPlan) -> list[dict]:
    """The Workflow History, newest first."""
    names: dict[int, str | None] = {}
    rows = []
    for event in sorted(plan.events, key=lambda e: e.id, reverse=True):
        if event.actor_id and event.actor_id not in names:
            actor = db.session.get(User, event.actor_id)
            names[event.actor_id] = (actor.display_name or actor.email) if actor else None
        rows.append(
            {
                "id": event.id,
                "action": event.action,
                "actor": names.get(event.actor_id) if event.actor_id else None,
                "detail": event.detail or {},
                "at": _iso(event.created_at),
            }
        )
    return rows


def view(plan: BcpPlan, user: User) -> dict:
    from . import approval, renewal

    cfg = config.load(plan.config_version_id)
    latest = config.active_version()
    payload = cfg.payload
    critical = payload["scope"]["workaround_categories"]
    conditions = [c for c in payload["workaround"]["conditions"] if c["active"]]
    rows_by_condition: dict[str, list] = {}
    for row in plan.workarounds:
        rows_by_condition.setdefault(row.condition_code, []).append(
            {
                "id": row.id,
                "scenario_code": row.scenario_code,
                "scenario_name": row.scenario_name,
                "procedure_code": row.procedure_code,
                "procedure": row.procedure,
                "form": row.form or "",
                "pic": row.pic,
                "functions": row.functions if row.functions is not None else "all",
            }
        )
    missing = completeness.missing_items(plan, payload)
    # The level of each picked person, so Crisis teams can compare it with a role's minimum (D101).
    picked = {p.user_id for p in plan.people if p.user_id}
    rows = db.session.execute(db.select(User.id, User.org_level).where(User.id.in_(picked)))
    levels = {user_id: level for user_id, level in rows} if picked else {}
    return {
        "id": plan.id,
        "ref_no": plan.ref_no,
        "name": plan.name,
        "status": plan.status,
        "doc_version": plan.doc_version,
        "revision": plan.revision,
        "group": {
            "directorate": plan.directorate,
            "sub_directorate": plan.sub_directorate,
            "org_group": plan.org_group,
            "description": plan.group_description,
        },
        "bia": {
            "id": plan.bia_assessment_id,
            "ref_no": plan.bia_ref_no,
            "finalised_at": _iso(plan.bia_finalised_at),
            "version": bia_version(plan),
        },
        "config": {
            "version_id": cfg.version_id,
            "code": cfg.code,
            "latest_code": latest.code if latest else None,
            "latest_id": latest.id if latest else None,
            "can_move": plan.status == "draft"
            and latest is not None
            and plan.config_version_id != latest.id,
            "document": payload.get("document")
            or {"review_period_months": 12, "test_period_months": 12, "template_label": None},
        },
        "sync": sync.status(plan),
        "last_synced_at": _iso(
            max(
                (e.created_at for e in plan.events if e.action == "synced" and e.created_at),
                default=None,
            )
        ),
        "coordinator": _person(plan.coordinator_id),
        "alternate": _person(plan.alternate_id),
        "functions": [
            {
                "id": fn.id,
                "seq": fn.seq,
                "name": fn.name,
                "category": fn.category,
                "expected_mtd": fn.expected_mtd,
                "apps": fn.apps or [],
                "rto_over_mtd": copy.rto_over_mtd(fn),
                "critical": fn.in_bia and fn.category in critical,
                "in_bia": fn.in_bia,
                "fields": fn.fields or {},
                "staff_required": fn.staff_required,
                "recovery_priority": fn.recovery_priority,
                "recovery_order": fn.recovery_order,
                "recovery_unit": fn.recovery_unit or "",
                "min_staff": fn.min_staff,
                "skills": fn.skills or "",
                "staff_note": fn.staff_note or "",
            }
            for fn in plan.functions
        ],
        "conditions": [
            {
                "code": c["code"],
                "title": c["title"],
                # The screens' name (D102); `title` stays the template's, as the document prints it.
                "ui_title": ui_names.english(c["title"]),
                "intro": c["intro"],
                "columns": [
                    {**col, "required_for": col.get("required_for", "critical")}
                    for col in c["columns"]
                    if col["active"]
                ],
                "show_pandemic_levels": c.get("show_pandemic_levels", False),
                "priority_option": c.get("priority_option"),
                "priority_unit": bool(
                    ((plan.condition_options or {}).get(c["code"]) or {}).get("priority_unit")
                ),
                "rows": rows_by_condition.get(c["code"], []),
            }
            for c in conditions
        ],
        "pandemic_levels": payload["workaround"]["pandemic_levels"],
        "permissions": {"can_edit": can_edit(plan, user), "can_view": can_view(plan, user)},
        "steps": signers.steps(plan, payload),
        "missing": completeness.texts(missing),
        # The same, each with the input it is about, so the record marks it (14 Dec 2026).
        "missing_items": missing,
        "can_submit": can_edit(plan, user),
        "can_decide": approval.can_decide(plan, user),
        "can_board_act": approval.can_board_act(plan, user),
        "can_comment": approval.can_comment(plan, user),
        "comments": approval.comment_rows(plan),
        "thresholds": approval.thresholds(),
        "in_revision": plan.in_revision,
        "revision_state": revision_state(plan),
        "last_rejection": approval.last_rejection(plan),
        "signoffs": approval.signoff_rows(plan),
        "pending_step": plan.pending_step,
        "submitted_at": _iso(plan.submitted_at),
        "finalised_at": _iso(plan.finalised_at),
        "invalid_reason": plan.invalid_reason,
        "no_longer_required": no_longer_required(plan),
        # Renewal (7 Dec 2026): the final BCP this one renews, the renewal of a final one, and
        # whether this user may start one now (and if not, why).
        "renewal_of": renewal.ref(
            db.session.get(BcpPlan, plan.renewal_of_id) if plan.renewal_of_id else None
        ),
        "renewal": renewal.ref(renewal.renewal_of(plan)) if plan.status == "final" else None,
        "can_renew": renewal.can_renew(plan, user),
        "renewal_refusal": renewal.refusal(plan, user) if plan.status == "final" else None,
        "can_discard": plan.renewal_of_id is not None and can_edit(plan, user),
        "attachment": attachments.info(plan),
        # Template ver.23 tabs (Rencana 5).
        "images": images.info(plan),
        "locations": plan.locations,
        "escalation": plan.escalation or {"director": {}, "cct_head": {}},
        "proposal": plan.proposal or {"rational": "", "changes": []},
        "people": [
            {
                "id": p.id,
                "team": p.team,
                "crisis_role": p.crisis_role,
                "user_id": p.user_id,
                "name": p.name,
                "position": p.position or "",
                "phone_mobile": p.phone_mobile or "",
                "phone_office": p.phone_office or "",
                "org_level": levels.get(p.user_id) if p.user_id else None,
            }
            for p in plan.people
        ],
        "contacts": [
            {
                "id": c.id,
                "kind": c.kind,
                "name": c.name,
                "organization": c.organization or "",
                "service": c.service or "",
                "phone_mobile": c.phone_mobile or "",
                "phone_office": c.phone_office or "",
                "fax": c.fax or "",
                "email": c.email or "",
                "source": c.source,
            }
            for c in plan.contacts
        ],
        "readiness": [
            {
                "id": r.id,
                "kind": r.kind,
                "category": r.category,
                "item": r.item,
                "note": r.note or "",
                "quantity": r.quantity or "",
                "source": r.source,
            }
            for r in plan.readiness
        ],
        "history": [
            {
                "id": h.id,
                "version_label": h.version_label,
                "date": h.date.isoformat(),
                "changed_sections": h.changed_sections,
                "revised_by": h.revised_by,
            }
            for h in plan.history
        ],
        "needs_fill": template.needs_fill(plan),
        "crisis_roles": {
            team: [
                {**role, "ui_label": ui_names.english(role["label"])}
                for role in (payload.get("crisis_teams") or {}).get(team, [])
            ]
            for team in ("imt", "rtf")
        },
        "cmt": {
            "members": (payload.get("crisis_teams") or {}).get("cmt_members", []),
            "secretary": (payload.get("crisis_teams") or {}).get("cmt_secretary"),
        },
        "events": events(plan),
        "created_at": _iso(plan.created_at),
        "updated_at": _iso(plan.updated_at),
    }


# A final BCP stays in the list: it is in force, and its renewal starts from its row (7 Dec 2026).
MANAGE_STATUSES = ("draft", "in_approval", "final", "invalid")
NEXT_STEP = {
    "draft": "Fill in the BCP",
    "in_approval": "Waiting for approval",
    "final": "In force",
    "invalid": "Make a new BCP",
}
# A draft an approver sent back (Status Mapping BCM Modules: Draft > Need Revision / In Revision).
REVISION_NEXT_STEP = {
    "need_revision": "Revise as the approver asked",
    "in_revision": "Finish the revision and resubmit",
}


def revision_state(plan: BcpPlan) -> str | None:
    """`need_revision` (returned, unchanged since), `in_revision` (changed since) or None, worked
    out as BCP Monitoring does so both pages say the same."""
    from . import monitoring

    return monitoring.revision_state(plan)


def latest_final_for(plan: BcpPlan) -> BiancaAssessment | None:
    """The latest final BIA of the BCP's Group."""
    query = db.select(BiancaAssessment).where(BiancaAssessment.status == "final")
    for field, value in zip(PATH, path_of(plan), strict=True):
        query = query.where(_normalised(getattr(BiancaAssessment, field)) == value)
    return db.session.scalar(
        query.order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc()).limit(1)
    )


def bia_of(plan: BcpPlan) -> BiancaAssessment | None:
    """The BIA the BCP copied, when it still exists."""
    return (
        db.session.get(BiancaAssessment, plan.bia_assessment_id) if plan.bia_assessment_id else None
    )


def no_longer_required(plan: BcpPlan) -> dict | None:
    """The Group's latest final BIA, when it is a later one than the BCP's and no longer has a
    function in a category the scope requires (D39): the BCP stays, with a warning."""
    latest = latest_final_for(plan)
    if latest is None or latest.id == plan.bia_assessment_id:
        return None
    if critical_count(latest):
        return None
    return {"bia_ref_no": latest.ref_no, "finalised_at": _iso(latest.finalised_at)}


LIST_SORT = {
    "ref_no": BcpPlan.ref_no,
    "name": BcpPlan.name,
    "org_group": BcpPlan.org_group,
    "directorate": BcpPlan.directorate,
    "bia_ref_no": BcpPlan.bia_ref_no,
    "updated_at": BcpPlan.updated_at,
}


def drafts_query(
    user: User,
    q: str | None = None,
    directorate: str | None = None,
    sub_directorate: str | None = None,
    sort: str | None = None,
    direction: str = "desc",
):
    """Manage: the BCPs of the Groups the user coordinates that are a draft, in approval, final
    or invalid (D49: the submitted, final and invalid ones stay here, read-only; a final one is
    renewed from here).
    A holder of `bcp.manage_all` sees every Group's, since they may make and change any of them."""
    query = db.select(BcpPlan).where(BcpPlan.status.in_(MANAGE_STATUSES))
    if not manages_all(user):
        query = query.where((BcpPlan.coordinator_id == user.id) | (BcpPlan.alternate_id == user.id))
    if q:
        term = f"%{q}%"
        query = query.where(
            BcpPlan.ref_no.ilike(term) | BcpPlan.org_group.ilike(term) | BcpPlan.name.ilike(term)
        )
    if directorate:
        query = query.where(BcpPlan.directorate == directorate)
    if sub_directorate:
        query = query.where(BcpPlan.sub_directorate == sub_directorate)
    column = LIST_SORT.get(sort or "")
    if column is not None:
        ordered = column.desc() if direction == "desc" else column.asc()
        query = query.order_by(ordered, BcpPlan.id.desc())
    else:
        query = query.order_by(BcpPlan.updated_at.desc(), BcpPlan.id.desc())
    return query


def _with_sync(plans: list[BcpPlan]) -> list[BcpPlan]:
    """Work out each BCP's sync state once (D64), for the filter and the summary."""
    for plan in plans:
        plan._sync = sync.status(plan)
    return plans


def all_drafts(user: User, sync_state: str | None = None, **filters) -> list[BcpPlan]:
    """Every row of the Manage list (the Excel export)."""
    rows = _with_sync(list(db.session.scalars(drafts_query(user, **filters))))
    return [plan for plan in rows if plan._sync is not None] if sync_state == "needed" else rows


def list_drafts(
    user: User,
    page: int = 1,
    per_page: int = 20,
    sync_state: str | None = None,
    **filters,
):
    query = drafts_query(user, **filters)
    if sync_state == "needed":
        # Worked out per BCP (D64); the list holds only the BCPs of the user's own Groups.
        rows = all_drafts(user, sync_state, **filters)
        per_page = max(1, min(per_page, 100))
        page = max(1, page)
        start = (page - 1) * per_page
        return _Page(rows[start : start + per_page], len(rows), page, per_page)
    found = db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)
    _with_sync(found.items)
    return found


class _Page:
    """A page of a list filtered in Python, shaped as db.paginate's."""

    def __init__(self, items: list, total: int, page: int, per_page: int):
        self.items, self.total, self.page, self.per_page = items, total, page, per_page


def summary(plan: BcpPlan, user: User | None = None) -> dict:
    from . import renewal

    cfg = config.load(plan.config_version_id)
    critical = cfg.payload["scope"]["workaround_categories"]
    coordinator = _person(plan.coordinator_id)
    found = getattr(plan, "_sync", ...)
    needs_sync = (sync.status(plan) if found is ... else found) is not None
    next_step = NEXT_STEP.get(plan.status, "")
    submitted = next((e for e in reversed(plan.events) if e.action == "submitted"), None)
    submitter = (
        db.session.get(User, submitted.actor_id) if submitted and submitted.actor_id else None
    )
    revision = revision_state(plan)
    if revision:
        next_step = REVISION_NEXT_STEP[revision]
    # A BCP behind its BIA is synced first, even when it was returned: the sync is often why.
    if needs_sync and plan.status == "draft":
        next_step = "Review and sync"
    renewing = renewal.renewal_of(plan) if plan.status == "final" else None
    if renewing is not None:
        next_step = f"Being renewed in {renewing.ref_no}"
    renews = db.session.get(BcpPlan, plan.renewal_of_id) if plan.renewal_of_id else None
    return {
        "id": plan.id,
        "ref_no": plan.ref_no,
        "name": plan.name,
        "status": plan.status,
        "org_group": plan.org_group,
        "directorate": plan.directorate,
        "sub_directorate": plan.sub_directorate,
        "bia_ref_no": plan.bia_ref_no,
        "bia_version": bia_version(plan),
        "doc_version": plan.doc_version,
        # For the row actions (Start renewal, Discard renewal) that need the latest revision.
        "revision": plan.revision,
        "submitted_by": (submitter.display_name or submitter.email) if submitter else None,
        "submitted_at": _iso(plan.submitted_at),
        "critical": sum(1 for fn in plan.functions if fn.in_bia and fn.category in critical),
        "coordinator": coordinator["name"] if coordinator else None,
        "config_code": cfg.code,
        "next_step": next_step,
        "revision_state": revision,
        "needs_sync": needs_sync,
        "no_longer_required": no_longer_required(plan) is not None,
        "renewal_of": renewal.ref(renews),
        "renewal": renewal.ref(renewing),
        "can_renew": user is not None and renewing is None and renewal.can_renew(plan, user),
        "can_discard": user is not None and plan.renewal_of_id is not None and can_edit(plan, user),
        "updated_at": _iso(plan.updated_at),
    }
