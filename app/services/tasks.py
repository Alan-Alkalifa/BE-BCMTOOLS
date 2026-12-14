"""Task Management: what waits for someone, one tab per module, by role.

The modules a user sees (`tabs`): SCCA with `scca.access`, RA HO with `ra.access`, RA Branch with
`ra_branch.access`, BIA with `bianca.access`, BCP with `bcp.access`, and Sites (disasters and
incidents waiting for approval) for whoever approves them (`sites.approve` or a manage
permission). A building waiting for approval is in RA HO or RA Branch, by its type (buildings are
added with their RA), only for who opens Administration > Master building (`sites.master`), where
it is reviewed.

In each module the user sees, by role:
- **BCM of the module** (`overseen`): every SCCA in approval and its renewals (`scca.monitor` or
  `scca.approval.manage`), every RA HO / RA Branch in sign-off and its renewals (`ra.manage` /
  `ra_branch.manage`), every BIA in approval and its renewals for Administrator and BCM
  Administrator (`bianca.monitor` or `bianca.approval.manage`), every BCP in approval and its
  renewals for Administrator and BCM Administrator (`bcp.view_all` or `bcp.approval.manage`), and
  for whoever approves them every building, disaster and incident waiting for approval.
- **Everyone else**: what waits for them now (the SCCA, BIA and BCP approvals and RA sign-off steps
  whose waiting step is theirs: `mine`), every other record in approval that they are part of
  (`involved`: they sign one of its steps, later or already approved, or they created or
  submitted it; for an RA also its LIC and LICOM; for a BCP its coordinator and alternate), and
  the renewals of what they created (for RA, of what they are the LIC, LICOM or creator; for
  BCP, of what they coordinate, alternate or created). A skipped step doesn't count.

A sign-off whose waiting step has no user can't move: it is stuck (level escalated).

Every tab and the Home overview count the same cards: **Waiting for me** (`mine`) and **In
approval** (every sign-off the user sees; in Sites every disaster and incident waiting) for
everyone, and for the module's BCM the **Admin tasks**: stuck sign-offs (waiting past the
escalation; in Sites the approvals escalated), overdue renewals and, in RA HO and RA Branch,
the buildings waiting for approval (only for who opens Master building).

Each task says its module (scca, ra, ra_branch, bia, bcp, sites), its type (signoff, renewal,
building, disaster, incident), how urgent it is (`level`: ok, reminder, escalated for waiting steps,
overdue, due_30 and due_90 for renewals), where it is acted on (`url`) and whether it waits for
the user (`mine`).
Task Management sends no reminders: the reminder rules and the Approval BCM board do. The Home
overview counts each module at a glance (`summary`).
"""

from __future__ import annotations

from datetime import date, datetime

from ..extensions import db
from ..models import (
    BcpPlan,
    BcpSignoff,
    BiancaApprovalEvent,
    BiancaAssessment,
    BiancaSignoff,
    RaAssessment,
    SccaApprovalEvent,
    SccaAssessment,
    SccaSignoff,
    User,
)
from .admin import rbac
from .bcp import approval as bcp_approval
from .bcp import monitoring as bcp_monitoring
from .bianca import approval as bia_approval
from .bianca import monitoring as bia_monitoring
from .menus import sites_shown
from .ra import approvals as ra_approvals
from .ra import monitoring as ra_monitoring
from .ra import signoff as ra_signoff
from .ra.access import APPROVE, MASTER, is_manager
from .ra.texts import role_title as ra_role_title
from .scca import approvals as scca_approvals
from .scca import monitoring as scca_monitoring
from .scca.workdays import local_today, now_utc

MODULES = ("scca", "ra", "ra_branch", "bia", "bcp", "sites")
# The top-level Sites menu (Administration > Menus).
TYPES = ("signoff", "renewal", "building", "disaster", "incident")
# Waiting for approval: decided by whoever approves (sites.approve or a manage permission).
APPROVAL_TYPES = ("building", "disaster", "incident")
CRISIS_TYPES = ("disaster", "incident")
RA_MODULES = {"head_office": "ra", "branch": "ra_branch"}
RA_PATHS = {"head_office": "/ra", "branch": "/ra-branch"}
ACCESS = {"head_office": "ra.access", "branch": "ra_branch.access"}
MANAGE = {"head_office": "ra.manage", "branch": "ra_branch.manage"}
SCCA_ALL = ("scca.monitor", "scca.approval.manage")
BIA_ALL = ("bianca.monitor", "bianca.approval.manage")
BCP_ALL = ("bcp.view_all", "bcp.approval.manage")
# BIA and BCP admin tasks are for these roles only (BCM Management reads every BIA and BCP, but
# doesn't oversee their sign-offs and renewals).
BIA_ADMIN_ROLES = (rbac.ADMINISTRATOR, "bcm_admin")
TAB_ACCESS = (
    ("scca", "scca.access"),
    ("ra", "ra.access"),
    ("ra_branch", "ra_branch.access"),
    ("bia", "bianca.access"),
    ("bcp", "bcp.access"),
)
# Waiting for someone to sign or decide: Waiting for me and In approval count these.
WAITING_TYPES = ("signoff", "disaster", "incident")
# The page and the query that each Home card opens in Task Management (`view`).
VIEWS = ("mine", "approval")


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _name(user: User | None) -> str | None:
    return (user.display_name or user.email) if user else None


# --- who sees what ------------------------------------------------------------------------


def tabs(permissions) -> list[str]:
    """The modules whose tab the user sees in Task Management and at a glance on Home."""
    permissions = set(permissions or ())
    found = [module for module, code in TAB_ACCESS if code in permissions]
    if _approver(permissions) and sites_shown():
        found.append("sites")
    return found


def _approver(permissions) -> bool:
    """Decides buildings, disasters and incidents waiting for approval."""
    return APPROVE in permissions or is_manager(permissions)


def _is_bia_admin(user: User | None) -> bool:
    """Only Administrator and BCM Administrator oversee BIA and BCP admin tasks."""
    return user is not None and any(role.code in BIA_ADMIN_ROLES for role in user.roles)


def overseen(permissions, user: User | None = None) -> list[str]:
    """The modules whose every waiting item the user sees (BCM of the module)."""
    permissions = set(permissions or ())
    found = []
    if permissions & set(SCCA_ALL):
        found.append("scca")
    for kind, module in RA_MODULES.items():
        if MANAGE[kind] in permissions:
            found.append(module)
    if _is_bia_admin(user) and (permissions & set(BIA_ALL)):
        found.append("bia")
    if _is_bia_admin(user) and (permissions & set(BCP_ALL)):
        found.append("bcp")
    if _approver(permissions) and sites_shown():
        found.append("sites")
    return found


# --- one task, per module -----------------------------------------------------------------


def _task(**fields) -> dict:
    base = {
        "detail": None,
        "assignee": None,
        "requested_by": None,
        "since": None,
        "working_days_waiting": None,
        "hours_waiting": None,
        "due_date": None,
        "days_left": None,
        "reminders_sent": 0,
        "escalated": False,
        "level": "ok",
        "mine": False,
        "involved": False,
    }
    return {**base, **fields}


# Shown for the signer of a waiting step that has no user.
NOBODY = "No user picked"


def _unassigned(task: dict) -> dict:
    """A sign-off whose waiting step has no user: nobody can move it, so it is stuck."""
    return {**task, "assignee": NOBODY, "level": "escalated"}


def _scca_signoff(row: dict, user: User, mine: bool, involved: bool = False) -> dict:
    task = _task(
        key=f"scca_signoff-{row['id']}",
        module="scca",
        type="signoff",
        id=row["id"],
        title=row.get("application_name") or row.get("ref_no") or f"SCCA {row['id']}",
        ref=row.get("ref_no"),
        detail=row.get("step_title"),
        assignee=row.get("approver") if not mine else _name(user),
        requested_by=row.get("submitted_by"),
        since=row.get("waiting_since"),
        working_days_waiting=row.get("working_days_waiting"),
        reminders_sent=row.get("reminders_sent") or 0,
        escalated=row.get("level") == "escalated",
        level=row.get("level", "ok"),
        mine=mine,
        involved=involved,
        url=f"/scca/approval/{row['id']}" if mine else f"/scca/{row['id']}",
    )
    return _unassigned(task) if "approver_id" in row and row["approver_id"] is None else task


def _scca_renewal(row: dict, mine: bool) -> dict:
    final = row.get("last_final") or {}
    return _task(
        key=f"scca_renewal-{row['key']}",
        module="scca",
        type="renewal",
        id=final.get("id"),
        title=row.get("application_name"),
        ref=final.get("ref_no"),
        detail=f"Renewal {row.get('renewal_status', 'not_started').replace('_', ' ')}",
        assignee=row.get("assessor"),
        due_date=row.get("renewal_date"),
        days_left=row.get("days_left"),
        level=row.get("bucket"),
        mine=mine,
        url=f"/scca/{final['id']}" if final.get("id") else "/scca/monitoring?tab=renewals",
    )


def _ra_signoff(row: ra_monitoring.SignoffRow, user: User) -> dict:
    assessment = row.assessment
    kind = assessment.formula_version.kind
    mine = row.signer is not None and row.signer.id == user.id
    task = _task(
        key=f"ra_signoff-{assessment.id}",
        module=RA_MODULES[kind],
        type="signoff",
        id=assessment.id,
        title=assessment.location.name if assessment.location else assessment.ref_no,
        ref=assessment.ref_no,
        detail=ra_role_title(assessment.formula_version, row.role),
        assignee=_name(row.signer),
        requested_by=_name(assessment.submitted_by),
        since=_iso(row.waiting_since),
        working_days_waiting=row.working_days_waiting,
        reminders_sent=row.reminders_sent,
        escalated=row.level == "escalated",
        level=row.level,
        mine=mine,
        involved=_takes_part(assessment, user),
        url=f"{RA_PATHS[kind]}/manage/{assessment.id}?tab=signoff",
    )
    return _unassigned(task) if row.signer is None else task


def _ra_renewal(row: ra_monitoring.LocationRow, user: User) -> dict:
    approved = row.approved
    location = row.location
    return _task(
        key=f"ra_renewal-{location.id}",
        module=RA_MODULES[location.kind],
        type="renewal",
        id=location.id,
        title=location.name,
        ref=approved.ref_no if approved else location.code,
        detail=(
            f"Renewal {row.open.status.replace('_', ' ')}" if row.open else "Renewal not started"
        ),
        assignee=approved.lic_name if approved else None,
        due_date=_iso(row.renewal_date),
        days_left=row.days_left,
        level=row.bucket,
        mine=_responsible(approved, user),
        # Renewing it is a new RA of the building (its page is in Master building, for admins).
        url=f"{RA_PATHS[location.kind]}/manage/new?location_id={location.id}",
    )


def _bia_signoff(row: dict, mine: bool, involved: bool, unassigned: bool) -> dict:
    group = row.get("group") or {}
    signer = row.get("signer") or {}
    task = _task(
        key=f"bia_signoff-{row['id']}",
        module="bia",
        type="signoff",
        id=row["id"],
        title=group.get("name") or row.get("ref_no") or f"BIA {row['id']}",
        ref=row.get("ref_no"),
        detail=row.get("step_title"),
        assignee=signer.get("name"),
        requested_by=row.get("coordinator"),
        since=row.get("waiting_since"),
        working_days_waiting=row.get("working_days_waiting"),
        reminders_sent=row.get("reminders_sent") or 0,
        escalated=row.get("level") == "escalated",
        level=row.get("level", "ok"),
        mine=mine,
        involved=involved,
        url=f"/bianca/approval/{row['id']}" if mine else f"/bianca/monitoring/{row['id']}",
    )
    return _unassigned(task) if unassigned else task


def _bia_renewal(row: dict, mine: bool) -> dict:
    approved = row.get("approved") or {}
    group = row.get("group") or {}
    opened = row.get("open")
    return _task(
        key=f"bia_renewal-{group.get('id')}",
        module="bia",
        type="renewal",
        id=approved.get("id"),
        title=group.get("name"),
        ref=approved.get("ref_no"),
        detail="Renewal in progress" if opened else "Renewal not started",
        assignee=row.get("assessor"),
        due_date=row.get("renewal_date"),
        days_left=row.get("days_left"),
        level=row.get("bucket"),
        mine=mine,
        url=f"/bianca/monitoring/{approved['id']}"
        if approved.get("id")
        else ("/bianca/monitoring?tab=renewals"),
    )


def _bcp_signoff(row: dict, mine: bool, involved: bool, unassigned: bool) -> dict:
    """A BCP in approval (a BCP Monitoring row): its waiting step, signed on BCP Approval."""
    signer = row.get("signer") or {}
    # Escalated by the reminder run, or waiting past the escalation days.
    level = "escalated" if row.get("status_detail") == "escalated" else row.get("level") or "ok"
    task = _task(
        key=f"bcp_signoff-{row['id']}",
        module="bcp",
        type="signoff",
        id=row["id"],
        title=row.get("org_group") or row.get("name") or row.get("ref_no") or f"BCP {row['id']}",
        ref=row.get("ref_no"),
        detail=row.get("step_title"),
        assignee=signer.get("name"),
        requested_by=row.get("submitted_by"),
        since=row.get("waiting_since"),
        working_days_waiting=row.get("working_days_waiting"),
        reminders_sent=row.get("reminders_sent") or 0,
        escalated=level == "escalated",
        level=level,
        mine=mine,
        involved=involved,
        url=f"/bcp/approval/{row['id']}" if mine else f"/bcp/monitoring/{row['id']}",
    )
    return _unassigned(task) if unassigned else task


def _bcp_renewal(row: dict, mine: bool, renewing: bool) -> dict:
    """A final BCP due for review (it follows its BIA's renewal date). `renewing`: its Group has
    a newer BCP in draft or in approval."""
    return _task(
        key=f"bcp_renewal-{row['id']}",
        module="bcp",
        type="renewal",
        id=row["id"],
        title=row.get("org_group") or row.get("name"),
        ref=row.get("ref_no"),
        detail="Renewal in progress" if renewing else "Renewal not started",
        assignee=row.get("coordinator"),
        due_date=row.get("renewal_date"),
        days_left=row.get("days_left"),
        level=row.get("bucket"),
        mine=mine,
        url=f"/bcp/monitoring/{row['id']}",
    )


def _bcp_group(row: dict) -> tuple[str, str, str]:
    """The Group a BCP is for: one BCP per Group runs at a time."""
    return (row["directorate"] or "", row["sub_directorate"] or "", row["org_group"] or "")


def _bcp_owner(row: dict, user: User) -> bool:
    """The BCP's coordinator, alternate or maker: they submit it and renew it."""
    return user.id in (row["coordinator_id"], row["alternate_id"], row["created_by_id"])


def _bcp_unassigned() -> frozenset[int]:
    """The BCPs in approval whose waiting step has no user."""
    held = db.select(BcpSignoff.id).where(
        BcpSignoff.plan_id == BcpPlan.id,
        BcpSignoff.step_code == BcpPlan.pending_step,
        BcpSignoff.user_id.is_not(None),
    )
    return frozenset(
        db.session.scalars(
            db.select(BcpPlan.id).where(BcpPlan.status == "in_approval", ~held.exists())
        )
    )


def _responsible(assessment: RaAssessment | None, user: User) -> bool:
    """The LIC, the LICOM or the creator of the current RA: they get its renewal notices."""
    if assessment is None:
        return False
    return user.id in {
        assessment.lic_user_id,
        assessment.licom_user_id,
        assessment.created_by_id,
    }


def _takes_part(assessment: RaAssessment, user: User) -> bool:
    """An RA in sign-off is the user's to follow: they are its LIC, LICOM, creator or submitter,
    or they sign one of the steps it goes through (waiting, later or approved)."""
    if _responsible(assessment, user) or assessment.submitted_by_id == user.id:
        return True
    signing = set(ra_signoff.signing_order(assessment))
    return any(row.signer_id == user.id and row.role in signing for row in assessment.signoffs)


def _approval(task: ra_approvals.Task, user: User, permissions) -> dict:
    """A building (in RA HO or RA Branch, by its type), disaster or incident (in Sites) waiting
    for approval."""
    view = ra_approvals.view(task, user, permissions)
    record = task.record
    if task.type == "incident":
        detail = view["hazard"]
        module_kind = None
        module, type_ = "sites", view["crisis_type"]
    else:
        detail = {"register": "New", "deactivate": "Make inactive"}.get(task.action)
        module_kind = record.kind
        module, type_ = RA_MODULES[record.kind], "building"
    return _task(
        key=f"{task.type}-{record.id}",
        module=module,
        type=type_,
        id=record.id,
        title=view["title"],
        ref=view["ref"],
        detail=detail,
        kind=module_kind,
        action=task.action,
        assignee="Approvers",
        requested_by=view["requested_by"],
        since=view["requested_at"],
        working_days_waiting=task.working_days,
        hours_waiting=round(task.hours, 1),
        reminders_sent=task.reminders_sent,
        escalated=task.escalated_at is not None,
        level="escalated" if task.escalated_at is not None else "ok",
        mine=view["can_decide"],
        own=view["own"],
        url=view["url"],
    )


# --- collecting ---------------------------------------------------------------------------


def _bia_created(user: User) -> frozenset[int]:
    return frozenset(
        db.session.scalars(
            db.select(BiancaAssessment.id).where(BiancaAssessment.created_by_id == user.id)
        )
    )


def _scca_mine_scope(user: User) -> frozenset[int]:
    return frozenset(
        db.session.scalars(
            db.select(SccaAssessment.id).where(SccaAssessment.created_by_id == user.id)
        )
    )


def _scca_in_approval_of(user: User) -> frozenset[int]:
    """The SCCAs in approval the user is part of: they sign a step that isn't skipped (waiting,
    later or approved), or they created or submitted it."""
    signs = db.select(SccaSignoff.id).where(
        SccaSignoff.assessment_id == SccaAssessment.id,
        SccaSignoff.user_id == user.id,
        SccaSignoff.skipped.is_(False),
    )
    submitted = db.select(SccaApprovalEvent.id).where(
        SccaApprovalEvent.assessment_id == SccaAssessment.id,
        SccaApprovalEvent.actor_id == user.id,
        SccaApprovalEvent.action == "submitted",
    )
    return frozenset(
        db.session.scalars(
            db.select(SccaAssessment.id).where(
                SccaAssessment.status == "in_approval",
                db.or_(SccaAssessment.created_by_id == user.id, signs.exists(), submitted.exists()),
            )
        )
    )


def _bia_in_approval_of(user: User) -> frozenset[int]:
    """As `_scca_in_approval_of`, for the BIAs in approval."""
    signs = db.select(BiancaSignoff.id).where(
        BiancaSignoff.assessment_id == BiancaAssessment.id, BiancaSignoff.user_id == user.id
    )
    submitted = db.select(BiancaApprovalEvent.id).where(
        BiancaApprovalEvent.assessment_id == BiancaAssessment.id,
        BiancaApprovalEvent.actor_id == user.id,
        BiancaApprovalEvent.action == "submitted",
    )
    return frozenset(
        db.session.scalars(
            db.select(BiancaAssessment.id).where(
                BiancaAssessment.status == "in_approval",
                db.or_(
                    BiancaAssessment.created_by_id == user.id, signs.exists(), submitted.exists()
                ),
            )
        )
    )


def _bia_unassigned() -> frozenset[int]:
    """The BIAs in approval whose waiting step has no user."""
    held = db.select(BiancaSignoff.id).where(
        BiancaSignoff.assessment_id == BiancaAssessment.id,
        BiancaSignoff.role == BiancaAssessment.pending_role,
        BiancaSignoff.user_id.is_not(None),
    )
    return frozenset(
        db.session.scalars(
            db.select(BiancaAssessment.id).where(
                BiancaAssessment.status == "in_approval", ~held.exists()
            )
        )
    )


def collect(user: User, permissions, today: date | None = None) -> list:
    """Every task the user sees, unfiltered, most urgent first: what waits for them, and every
    task of the modules they oversee."""
    permissions = set(permissions or ())
    now = now_utc()
    today = today or local_today(now)
    modules = set(overseen(permissions, user))
    items: dict[str, dict] = {}

    approver = _approver(permissions)
    master = MASTER in permissions
    sites = sites_shown()

    def add(task: dict) -> None:
        if task["type"] == "building" and not master:
            return
        if task["module"] == "sites" and not sites:
            return
        if (
            task["mine"]
            or task["involved"]
            or task["module"] in modules
            or (approver and task["type"] in APPROVAL_TYPES)
        ):
            items.setdefault(task["key"], task)

    # SCCA: every approval I am part of (or every one), renewals of what I created (or every
    # one).
    if "scca.access" in permissions:
        mine_scope = _scca_mine_scope(user)
        part_of = _scca_in_approval_of(user)
        if "scca" in modules:
            rows = scca_monitoring.bottlenecks(scca_monitoring.Filters(), now)
        else:
            # What waits for me, then the others I am part of.
            rows = scca_approvals.inbox(user, now)
            if part_of:
                rows += scca_monitoring.bottlenecks(scca_monitoring.Filters(scope=part_of), now)
        for row in rows:
            mine = "approver_id" not in row or row["approver_id"] == user.id
            add(_scca_signoff(row, user, mine=mine, involved=row["id"] in part_of))
        filters = scca_monitoring.Filters(scope=None if "scca" in modules else mine_scope)
        if "scca" in modules or mine_scope:
            for row in scca_monitoring.renewals(filters, today=today):
                final_id = (row.get("last_final") or {}).get("id")
                add(_scca_renewal(row, mine=final_id in mine_scope))

    # RA HO and RA Branch: sign-off steps and renewals.
    for kind in RA_MODULES:
        if ACCESS[kind] not in permissions:
            continue
        for row in ra_monitoring.bottlenecks(kind, now=now):
            add(_ra_signoff(row, user))
        rows, _counts = ra_monitoring.renewals(ra_monitoring.Filters(kind=kind), today)
        for row in rows:
            add(_ra_renewal(row, user))

    # BIA: every approval I am part of (every one for its BCM), and renewals of what I created
    # (every one for its BCM).
    if "bianca.access" in permissions:
        filters = bia_monitoring.Filters(user=user, permissions=sorted(permissions))
        waiting_for_me = {row["id"] for row in bia_approval.inbox(user)}
        created = _bia_created(user)
        part_of = _bia_in_approval_of(user)
        unassigned = _bia_unassigned()
        for row in bia_monitoring.bottlenecks(filters, 1, 100_000)["items"]:
            add(
                _bia_signoff(
                    row,
                    mine=row["id"] in waiting_for_me,
                    involved=row["id"] in part_of,
                    unassigned=row["id"] in unassigned,
                )
            )
        for row in bia_monitoring.renewals(filters, 1, 100_000)["items"]:
            add(_bia_renewal(row, mine=(row.get("approved") or {}).get("id") in created))

    # BCP: every approval I sign, coordinate or made (every one for its BCM), and the renewals
    # of what I coordinate (every one for its BCM). Monitoring's scope decides what is loaded.
    if "bcp.access" in permissions:
        bcp_filters = bcp_monitoring.Filters(user=user, permissions=sorted(permissions))
        waiting_for_me = {row["id"] for row in bcp_approval.inbox(user, paginate=False)}
        unassigned = _bcp_unassigned()
        bcp_rows = [
            row for row in bcp_monitoring.load_rows(bcp_filters, now) if row["kind"] == "plan"
        ]
        running = {_bcp_group(row) for row in bcp_rows if row["status"] in ("draft", "in_approval")}
        for row in bcp_rows:
            owner = _bcp_owner(row, user)
            if row["status_group"] == "in_approval":
                add(
                    _bcp_signoff(
                        row,
                        mine=row["id"] in waiting_for_me,
                        involved=owner or user.id in row["signer_ids"],
                        unassigned=row["id"] in unassigned,
                    )
                )
            elif row["status_group"] == "in_renewal":
                add(_bcp_renewal(row, mine=owner, renewing=_bcp_group(row) in running))

    # Buildings, disasters and incidents waiting for approval.
    if approver:
        for task in ra_approvals.tasks(now=now):
            add(_approval(task, user, permissions))

    return sorted(items.values(), key=_urgency)


PRIORITY = {"escalated": 1, "overdue": 1, "reminder": 2, "ok": 3, "due_30": 4, "due_90": 5}


def _urgency(task: dict):
    first = 0 if task["type"] in CRISIS_TYPES else PRIORITY.get(task["level"], 6)
    waited = -(task["working_days_waiting"] or 0)
    left = task["days_left"] if task["days_left"] is not None else 0
    return (first, left, waited, task["title"] or "")


def waiting(task: dict) -> bool:
    """Waits for a signature or a decision (In approval)."""
    return task["type"] in WAITING_TYPES


def stuck(task: dict) -> bool:
    """Waiting past the escalation: a sign-off step, or a disaster or incident escalated."""
    return waiting(task) and task["level"] == "escalated"


def matches(task: dict, module=None, type_=None, level=None, q=None, view=None) -> bool:
    if module and task["module"] != module:
        return False
    if type_ and task["type"] != type_:
        return False
    if view == "mine" and not (waiting(task) and task["mine"]):
        return False
    if view == "approval" and not waiting(task):
        return False
    if level == "stuck" and not stuck(task):
        return False
    if level == "overdue" and task["level"] != "overdue":
        return False
    if level == "due" and task["level"] not in ("due_30", "due_90"):
        return False
    if q:
        text = " ".join(
            str(task.get(field) or "") for field in ("title", "ref", "detail", "assignee")
        ).lower()
        if q.lower() not in text:
            return False
    return True


def counts(tasks_: list[dict], module: str, oversees: bool, master: bool) -> dict:
    """The cards of a module, the same on Home and in Task Management: Waiting for me and In
    approval for everyone; for its BCM the admin tasks (stuck sign-offs, overdue and due
    renewals, and in RA HO and RA Branch the buildings waiting, for who opens Master
    building)."""
    own = [task for task in tasks_ if task["module"] == module]
    found = {
        "mine": sum(waiting(task) and task["mine"] for task in own),
        "in_approval": sum(waiting(task) for task in own),
    }
    if oversees:
        renewals = [task for task in own if task["type"] == "renewal"]
        found["stuck"] = sum(stuck(task) for task in own)
        if module != "sites":
            found["overdue_renewals"] = sum(task["level"] == "overdue" for task in renewals)
            found["due_renewals"] = sum(task["level"] in ("due_30", "due_90") for task in renewals)
        if module in RA_MODULES.values() and master:
            found["building"] = sum(task["type"] == "building" for task in own)
    return found


def summary(user: User, permissions) -> dict:
    """The Home overview: each module the user sees, with the same cards as its Task
    Management tab (`counts`): Waiting for me and In approval, and for its BCM (`oversees`) the
    admin tasks, shown apart as Overview Administrator."""
    rows = collect(user, permissions)
    watched = set(overseen(permissions, user))
    master = MASTER in set(permissions or ())
    return {
        "modules": [
            {
                "module": module,
                "oversees": module in watched,
                **counts(rows, module, module in watched, master),
            }
            for module in tabs(permissions)
        ]
    }
