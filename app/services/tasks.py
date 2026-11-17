"""Task Management: what waits for someone, one tab per module, by role.

The modules a user sees (`tabs`): SCCA with `scca.access`, RA HO with `ra.access`, RA Branch with
`ra_branch.access`, and Sites (disasters and incidents waiting for approval) for whoever approves
them (`ra.location.approve` or a manage permission). A building waiting for approval is in RA HO
or RA Branch, by its type (buildings are added with their RA), only for who opens Administration
> Master building (`location.master`), where it is reviewed.

In each module the user sees, by role:
- **BCM of the module** (`overseen`): every SCCA in approval and its renewals (`scca.monitor` or
  `scca.approval.manage`), every RA HO / RA Branch in sign-off and its renewals (`ra.manage` /
  `ra_branch.manage`), and for whoever approves them every building, disaster and incident
  waiting for approval.
- **Everyone else**: what waits for them: the SCCA approvals and RA sign-off steps they sign,
  and the renewals of the records they are responsible for (an SCCA they created; an RA where
  they are the LIC, the LICOM or its creator).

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
from ..models import RaAssessment, SccaAssessment, User
from .ra import approvals as ra_approvals
from .ra import monitoring as ra_monitoring
from .ra.access import APPROVE, MASTER, is_manager
from .ra.texts import role_title as ra_role_title
from .scca import approvals as scca_approvals
from .scca import monitoring as scca_monitoring
from .scca.workdays import local_today, now_utc

MODULES = ("scca", "ra", "ra_branch", "sites")
TYPES = ("signoff", "renewal", "building", "disaster", "incident")
# Waiting for approval: decided by whoever approves (ra.location.approve or a manage permission).
APPROVAL_TYPES = ("building", "disaster", "incident")
CRISIS_TYPES = ("disaster", "incident")
RA_MODULES = {"head_office": "ra", "branch": "ra_branch"}
RA_PATHS = {"head_office": "/ra", "branch": "/ra-branch"}
ACCESS = {"head_office": "ra.access", "branch": "ra_branch.access"}
MANAGE = {"head_office": "ra.manage", "branch": "ra_branch.manage"}
SCCA_ALL = ("scca.monitor", "scca.approval.manage")
TAB_ACCESS = (("scca", "scca.access"), ("ra", "ra.access"), ("ra_branch", "ra_branch.access"))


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
    if _approver(permissions):
        found.append("sites")
    return found


def _approver(permissions) -> bool:
    """Decides buildings, disasters and incidents waiting for approval."""
    return APPROVE in permissions or is_manager(permissions)


def overseen(permissions) -> list[str]:
    """The modules whose every waiting item the user sees (BCM of the module)."""
    permissions = set(permissions or ())
    found = []
    if permissions & set(SCCA_ALL):
        found.append("scca")
    for kind, module in RA_MODULES.items():
        if MANAGE[kind] in permissions:
            found.append(module)
    if _approver(permissions):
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
    }
    return {**base, **fields}


def _scca_signoff(row: dict, user: User, mine: bool) -> dict:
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


def _responsible(assessment: RaAssessment | None, user: User) -> bool:
    """The LIC, the LICOM or the creator of the RA in force: they get its renewal notices."""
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
    modules = set(overseen(permissions))
    items: dict[str, dict] = {}

    approver = _approver(permissions)
    master = MASTER in permissions

    def add(task: dict) -> None:
        if task["type"] == "building" and not master:
            return
        if (
            task["mine"]
            or task["module"] in modules
            or (approver and task["type"] in APPROVAL_TYPES)
        ):
            items.setdefault(task["key"], task)

    # SCCA: approvals waiting for me (or every one), renewals of what I created (or every one).
    if "scca.access" in permissions:
        rows = (
            scca_monitoring.bottlenecks(scca_monitoring.Filters(), now)
            if "scca" in modules
            else scca_approvals.inbox(user, now)
        )
        for row in rows:
            mine = "approver_id" not in row or row["approver_id"] == user.id
            add(_scca_signoff(row, user, mine=mine))
        mine_scope = _scca_mine_scope(user)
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


def matches(task: dict, module=None, type_=None, level=None, q=None) -> bool:
    if module and task["module"] != module:
        return False
    if type_ and task["type"] != type_:
        return False
    if level == "stuck" and not (task["type"] == "signoff" and task["level"] == "escalated"):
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


def summary(user: User, permissions) -> dict:
    """The Home overview: each module the user sees, at a glance. A sign-off module counts what
    waits for the user and, for its BCM, every sign-off, the stuck ones and the renewals; the
    others count their own renewals. RA HO and RA Branch also count their buildings waiting for
    approval (`building`, only for who opens Master building); Sites counts the disasters and
    incidents waiting."""
    rows = collect(user, permissions)
    watched = set(overseen(permissions))
    master = MASTER in set(permissions or ())
    modules = []
    for module in tabs(permissions):
        own = [task for task in rows if task["module"] == module]
        if module == "sites":
            modules.append(
                {
                    "module": module,
                    "oversees": True,
                    **{type_: sum(task["type"] == type_ for task in own) for type_ in CRISIS_TYPES},
                }
            )
            continue
        signoffs = [task for task in own if task["type"] == "signoff"]
        renewals = [task for task in own if task["type"] == "renewal"]
        modules.append(
            {
                "module": module,
                "oversees": module in watched,
                "mine": sum(task["mine"] for task in signoffs),
                "in_approval": len(signoffs),
                "stuck": sum(task["level"] == "escalated" for task in signoffs),
                "overdue_renewals": sum(task["level"] == "overdue" for task in renewals),
                "due_renewals": sum(task["level"] in ("due_30", "due_90") for task in renewals),
                **({"building": sum(task["type"] == "building" for task in own)} if master else {}),
            }
        )
    return {"modules": modules}
