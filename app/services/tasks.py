"""Task Management: what waits for someone, one tab per module, by role.

The modules a user sees (`tabs`): SCCA with `scca.access`, RA HO with `ra.access`, RA Branch with
`ra_branch.access`, BIA with `bianca.access`, and Sites (disasters and incidents waiting for
approval) for whoever approves them (`sites.approve` or a manage permission). A building
waiting for approval is in RA HO or RA Branch, by its type (buildings are added with their
RA), only for who opens Administration > Master building (`sites.master`), where it is
reviewed.

In each module the user sees, by role:
- **BCM of the module** (`overseen`): every SCCA in approval and its renewals (`scca.monitor` or
  `scca.approval.manage`), every RA HO / RA Branch in sign-off and its renewals (`ra.manage` /
  `ra_branch.manage`), every BIA in approval and its renewals for Administrator and BCM
  Administrator (`bianca.monitor` or `bianca.approval.manage`), and for whoever approves them every
  building, disaster and incident waiting for approval.
- **Everyone else**: what waits for them (the SCCA and BIA approvals and RA sign-off steps they
  sign: `mine`), what they started that is in approval (`involved`: an SCCA or BIA they created,
  an RA where they are the LIC, the LICOM or its creator), and the renewals of those records.

Every tab and the Home overview count the same cards: **Waiting for me** (`mine`) and **In
approval** (every sign-off the user sees; in Sites every disaster and incident waiting) for
everyone, and for the module's BCM the **Admin tasks**: stuck sign-offs (waiting past the
escalation; in Sites the approvals escalated), overdue renewals and, in RA HO and RA Branch,
the buildings waiting for approval (only for who opens Master building).

Each task says its module (scca, ra, ra_branch, sites), its type (signoff, renewal, building,
disaster, incident), how urgent it is (`level`: ok, reminder, escalated for waiting steps,
overdue, due_30 and due_90 for renewals), where it is acted on (`url`) and whether it waits for
the user (`mine`).
Task Management sends no reminders: the reminder rules and the Approval BCM board do. The Home
overview counts each module at a glance (`summary`).
"""

from __future__ import annotations

from datetime import date, datetime

from ..extensions import db
from ..models import BiancaAssessment, Menu, RaAssessment, SccaAssessment, User
from .admin import rbac
from .bianca import approval as bia_approval
from .bianca import monitoring as bia_monitoring
from .ra import approvals as ra_approvals
from .ra import monitoring as ra_monitoring
from .ra.access import APPROVE, MASTER, is_manager
from .ra.texts import role_title as ra_role_title
from .scca import approvals as scca_approvals
from .scca import monitoring as scca_monitoring
from .scca.workdays import local_today, now_utc

MODULES = ("scca", "ra", "ra_branch", "bia", "sites")
# The top-level Sites menu (Administration > Menus).
SITES_MENU = "locations"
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
BIA_ADMIN_ROLES = (rbac.ADMINISTRATOR, "bcm_admin")
TAB_ACCESS = (
    ("scca", "scca.access"),
    ("ra", "ra.access"),
    ("ra_branch", "ra_branch.access"),
    ("bia", "bianca.access"),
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


def sites_shown() -> bool:
    """Whether the Sites menu is shown (Administration > Menus). Hidden, Sites is out of the Home
    overview and Task Management too; the buildings waiting for approval stay with RA."""
    active = db.session.scalar(db.select(Menu.is_active).where(Menu.code == SITES_MENU))
    return active is not False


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
    """Only Administrator and BCM Administrator oversee BIA admin tasks."""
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


def _scca_signoff(row: dict, user: User, mine: bool, involved: bool = False) -> dict:
    return _task(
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
    return _task(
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
        involved=_responsible(assessment, user),
        url=f"{RA_PATHS[kind]}/manage/{assessment.id}?tab=signoff",
    )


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


def _bia_signoff(row: dict, mine: bool, involved: bool) -> dict:
    group = row.get("group") or {}
    signer = row.get("signer") or {}
    return _task(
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


def _responsible(assessment: RaAssessment | None, user: User) -> bool:
    """The LIC, the LICOM or the creator of the current RA: they get its renewal notices."""
    if assessment is None:
        return False
    return user.id in {
        assessment.lic_user_id,
        assessment.licom_user_id,
        assessment.created_by_id,
    }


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

    # SCCA: approvals waiting for me (or every one), renewals of what I created (or every one).
    if "scca.access" in permissions:
        mine_scope = _scca_mine_scope(user)
        if "scca" in modules:
            rows = scca_monitoring.bottlenecks(scca_monitoring.Filters(), now)
        else:
            # What waits for me, then what I created that waits for someone else.
            rows = scca_approvals.inbox(user, now)
            if mine_scope:
                rows += scca_monitoring.bottlenecks(scca_monitoring.Filters(scope=mine_scope), now)
        for row in rows:
            mine = "approver_id" not in row or row["approver_id"] == user.id
            add(_scca_signoff(row, user, mine=mine, involved=row["id"] in mine_scope))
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

    # BIA: approvals waiting for me, what I created in approval (every one for its BCM), and
    # renewals of what I created (every one for its BCM).
    if "bianca.access" in permissions:
        filters = bia_monitoring.Filters(user=user, permissions=sorted(permissions))
        waiting_for_me = {row["id"] for row in bia_approval.inbox(user)}
        created = _bia_created(user)
        for row in bia_monitoring.bottlenecks(filters, 1, 100_000)["items"]:
            add(_bia_signoff(row, mine=row["id"] in waiting_for_me, involved=row["id"] in created))
        for row in bia_monitoring.renewals(filters, 1, 100_000)["items"]:
            add(_bia_renewal(row, mine=(row.get("approved") or {}).get("id") in created))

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
