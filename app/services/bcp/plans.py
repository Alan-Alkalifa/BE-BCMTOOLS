"""BCP > Manage: which Groups need a BCP, making one from the Group's final BIA, and who may
open or change it.

A Group needs a BCP when its latest final BIA has a business function in a category the BCP
configuration's scope requires (Business Critical by default). Only that BIA's BCM coordinator
or alternate makes and edits the BCP (D27, D39); a Group has one running BCP at most.
"""

from __future__ import annotations

from datetime import date

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...extensions import db
from ...models import BcpEvent, BcpPlan, BiancaAssessment, User
from ...models.bcp.plan import ENDED
from ..admin import audit, rbac
from ..scca.workdays import local_today
from . import attachments, completeness, config, copy, signers

PATH = ("directorate", "sub_directorate", "org_group")


def path_of(row) -> tuple[str, str, str]:
    return tuple((getattr(row, field) or "").strip() for field in PATH)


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


def active_plan_for(path: tuple[str, str, str]) -> BcpPlan | None:
    query = db.select(BcpPlan).where(BcpPlan.status.not_in(ENDED))
    for field, value in zip(PATH, path, strict=True):
        query = query.where(_normalised(getattr(BcpPlan, field)) == value)
    return db.session.scalar(query.limit(1))


def _coordinates(bia: BiancaAssessment, user: User) -> bool:
    return user.id in (bia.bcm_coordinator_id, bia.bcm_alternate_id)


def eligible(user: User) -> list[dict]:
    categories = required_categories()
    items = []
    for bia in latest_final_bias():
        critical = critical_count(bia, categories)
        if not critical or not _coordinates(bia, user) or active_plan_for(path_of(bia)):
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


def next_ref_no(on: date) -> str:
    prefix = f"BCP-{on.year}-"
    latest = db.session.scalar(
        db.select(BcpPlan.ref_no)
        .where(BcpPlan.ref_no.like(f"{prefix}%"))
        .order_by(BcpPlan.ref_no.desc())
        .limit(1)
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


def create(bia_id: int, actor: User) -> BcpPlan:
    bia = db.session.scalar(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.id == bia_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if bia is None:
        raise NotFound()
    if not _coordinates(bia, actor) or "bcp.create" not in rbac.permission_codes(actor):
        raise Forbidden("Only the Group's BCM coordinator can create its BCP.")
    latest = next((row for row in latest_final_bias() if path_of(row) == path_of(bia)), None)
    if bia.status != "final" or latest is None or latest.id != bia.id:
        raise Conflict("This BIA is not the Group's latest final BIA.")
    if not critical_count(bia):
        raise Conflict("This Group has no business critical function in its final BIA.")
    if active_plan_for(path_of(bia)):
        raise Conflict("This Group already has a BCP.")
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
    plan.events.append(BcpEvent(action="created", actor_id=actor.id, detail={"bia": bia.ref_no}))
    db.session.add(plan)
    db.session.flush()
    audit.record("bcp.created", actor, target=plan, detail={"ref_no": plan.ref_no})
    db.session.commit()
    return plan


def can_view(plan: BcpPlan, user: User) -> bool:
    return user.id in (
        plan.coordinator_id,
        plan.alternate_id,
        plan.created_by_id,
    ) or "bcp.view_all" in rbac.permission_codes(user)


def can_edit(plan: BcpPlan, user: User) -> bool:
    return plan.status == "draft" and user.id in (plan.coordinator_id, plan.alternate_id)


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
    if user.id not in (plan.coordinator_id, plan.alternate_id):
        return "Only the Group's BCM coordinator or alternate can change this BCP."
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
    """Earlier final BIAs of the Group, as the production BIANCA's "BIA Version" counts them."""
    if plan.bia_finalised_at is None:
        return None
    query = db.select(db.func.count(BiancaAssessment.id)).where(
        BiancaAssessment.status == "final",
        BiancaAssessment.finalised_at < plan.bia_finalised_at,
    )
    for field, value in zip(PATH, path_of(plan), strict=True):
        query = query.where(_normalised(getattr(BiancaAssessment, field)) == value)
    return db.session.scalar(query)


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
        },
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
                "critical": fn.category in critical,
                "in_bia": fn.in_bia,
                "fields": fn.fields or {},
            }
            for fn in plan.functions
        ],
        "conditions": [
            {
                "code": c["code"],
                "title": c["title"],
                "intro": c["intro"],
                "columns": [col for col in c["columns"] if col["active"]],
                "show_pandemic_levels": c.get("show_pandemic_levels", False),
                "rows": rows_by_condition.get(c["code"], []),
            }
            for c in conditions
        ],
        "pandemic_levels": payload["workaround"]["pandemic_levels"],
        "permissions": {"can_edit": can_edit(plan, user), "can_view": can_view(plan, user)},
        "steps": signers.steps(plan, payload),
        "missing": completeness.missing(plan, payload),
        "can_submit": can_edit(plan, user),
        "signoffs": [
            {
                "code": row.step_code,
                "title": row.title,
                "signer_mode": row.signer_mode,
                "user_id": row.user_id,
                "name": row.name,
                "position": row.position,
                "required": row.required,
                "status": row.status,
                "pending_since": _iso(row.pending_since),
                "decided_at": _iso(row.decided_at),
            }
            for row in plan.signoffs
        ],
        "pending_step": plan.pending_step,
        "submitted_at": _iso(plan.submitted_at),
        "invalid_reason": plan.invalid_reason,
        "no_longer_required": no_longer_required(plan),
        "attachment": attachments.info(plan),
        "events": events(plan),
        "created_at": _iso(plan.created_at),
        "updated_at": _iso(plan.updated_at),
    }


MANAGE_STATUSES = ("draft", "in_approval", "invalid")
NEXT_STEP = {
    "draft": "Fill in the BCP",
    "in_approval": "Waiting for approval",
    "invalid": "Make a new BCP",
}


def no_longer_required(plan: BcpPlan) -> dict | None:
    """The Group's latest final BIA, when it is a later one than the BCP's and no longer has a
    function in a category the scope requires (D39): the BCP stays, with a warning."""
    query = db.select(BiancaAssessment).where(BiancaAssessment.status == "final")
    for field, value in zip(PATH, path_of(plan), strict=True):
        query = query.where(_normalised(getattr(BiancaAssessment, field)) == value)
    latest = db.session.scalar(
        query.order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc()).limit(1)
    )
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


def list_drafts(
    user: User,
    q: str | None = None,
    directorate: str | None = None,
    sub_directorate: str | None = None,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "desc",
):
    """Manage: the BCPs of the Groups the user coordinates that are a draft, in approval or
    invalid (D49: until BCP Monitor exists, the submitted and invalid ones stay here, read-only)."""
    query = db.select(BcpPlan).where(
        BcpPlan.status.in_(MANAGE_STATUSES),
        (BcpPlan.coordinator_id == user.id) | (BcpPlan.alternate_id == user.id),
    )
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
    return db.paginate(query, page=page, per_page=per_page, max_per_page=100, error_out=False)


def summary(plan: BcpPlan) -> dict:
    cfg = config.load(plan.config_version_id)
    critical = cfg.payload["scope"]["workaround_categories"]
    coordinator = _person(plan.coordinator_id)
    return {
        "id": plan.id,
        "ref_no": plan.ref_no,
        "name": plan.name,
        "status": plan.status,
        "org_group": plan.org_group,
        "directorate": plan.directorate,
        "sub_directorate": plan.sub_directorate,
        "bia_ref_no": plan.bia_ref_no,
        "critical": sum(1 for fn in plan.functions if fn.category in critical),
        "coordinator": coordinator["name"] if coordinator else None,
        "config_code": cfg.code,
        "next_step": NEXT_STEP.get(plan.status, ""),
        "no_longer_required": no_longer_required(plan) is not None,
        "updated_at": _iso(plan.updated_at),
    }
