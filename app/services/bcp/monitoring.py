"""BCP > Monitoring: every Group's BCP in the same four status groups as BIA Monitoring.

A Group needs a BCP when its latest final BIA has a business critical function (plans.eligible);
the BCP itself is made in Manage (Emir). Monitoring only reads `bcp_plans`, `bcp_signoffs` and
`bcp_events`, plus the final BIAs, and shows them as BIA Monitoring does:

- Draft: Waiting for Submission Task (a Group with no BCP yet, or a draft never rejected),
  Need Revision (rejected, not changed since), In Revision (rejected, changed since).
- In Approval: Waiting for Approval by <step>, Escalated (>= ESCALATION_DAYS working days on
  the current step).
- Final: Full Approved, Expired (superseded by a newer final), Cancelled, Invalid (the
  organization changed).
- In Renewal: a final BCP within RENEWAL_HORIZON_DAYS of its review date. The BCP follows its
  BIA: it is due when its source BIA is due for renewal (the BIA configuration's review period);
  without that BIA, REVIEW_MONTHS after the BCP became final.

A final BCP whose Group has a newer final BIA (with a business critical function) is flagged
`bia_renewed` (and Needs sync): its BCP must be brought up to the new BIA.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy.orm import selectinload

from ...extensions import db
from ...models import BcpPlan, OrganizationUnit, User
from ..bianca import renewal as bia_renewal
from ..bianca.renewal import add_months
from ..sanitize import append_safe
from ..scca.workdays import local, local_today, now_utc, working_days_between
from . import config, plans, sync
from . import settings as bcp_settings

REVIEW_MONTHS = 12
RENEWAL_HORIZON_DAYS = 90
REMINDER_DAYS = 3
ESCALATION_DAYS = 7

# What counts as working on a draft after it was rejected (Need Revision -> In Revision).
EDIT_ACTIONS = {
    "saved",
    "synced",
    "template_filled",
    "attachment_added",
    "attachment_removed",
    "image_added",
    "image_removed",
    "function_removed",
    "moved_version",
}

GROUP_LABELS = {
    "draft": "Draft",
    "in_approval": "In Approval",
    "final": "Final",
    "in_renewal": "In Renewal",
}

# The status filter: a status group, or one status detail.
STATE_GROUPS = {
    "draft_group": {"waiting_submission", "need_revision", "in_revision"},
    "in_signoff": {"waiting_approval", "escalated"},
    "in_renewal": {"due_90", "due_60", "due_30", "overdue"},
    "final_group": {"full_approved", "expired", "cancelled", "invalid"},
}
DETAILS = {
    "waiting_submission",
    "need_revision",
    "in_revision",
    "waiting_approval",
    "escalated",
    "full_approved",
    "expired",
    "cancelled",
    "invalid",
    "due_90",
    "due_60",
    "due_30",
    "overdue",
}


@dataclass
class Filters:
    q: str | None = None
    state: str | None = None
    directorate: str | None = None
    sub_directorate: str | None = None
    org_group: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    bucket: str | None = None
    sync: str | None = None
    user: User | None = None
    permissions: list[str] | None = None

    def describe(self) -> str:
        shown = {
            "search": self.q,
            "status": self.state,
            "directorate": self.directorate,
            "sub directorate": self.sub_directorate,
            "group": self.org_group,
            "bucket": self.bucket,
            "sync": "needs sync" if self.sync == "needed" else None,
        }
        parts = [f"{key}: {value}" for key, value in shown.items() if value]
        if self.date_from or self.date_to:
            parts.append(
                f"date: {self.date_from.isoformat() if self.date_from else '…'}"
                f" – {self.date_to.isoformat() if self.date_to else '…'}"
            )
        return ", ".join(parts) if parts else "All visible BCPs"


def can_monitor_all(permissions: list[str] | None) -> bool:
    """Every BCP: bcp.view_all (BCM admin and management), as BIA Monitoring's bianca.view_all."""
    if permissions is None:
        return True
    return "bcp.view_all" in permissions


def can_monitor_directorate(permissions: list[str] | None) -> bool:
    """The BCPs of one's own directorate: bcp.monitor without bcp.view_all."""
    return (
        permissions is not None
        and "bcp.monitor" in permissions
        and "bcp.view_all" not in permissions
    )


# --- One BCP's status -------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _local_date(value: datetime | None) -> date | None:
    return local(value).date() if value else None


def revision_state(plan: BcpPlan) -> str | None:
    """Need Revision (rejected, nothing changed since) or In Revision (changed since), for a
    draft an approver sent back; None for any other BCP."""
    if plan.status != "draft":
        return None
    rejected = [s.decided_at for s in plan.signoffs if s.status == "rejected" and s.decided_at]
    rejected += [e.created_at for e in plan.events if e.action == "rejected" and e.created_at]
    if not rejected:
        return None
    last = max(rejected)
    worked = any(
        e.action in EDIT_ACTIONS and e.created_at is not None and e.created_at > last
        for e in plan.events
    )
    return "in_revision" if worked else "need_revision"


def pending_signoff(plan: BcpPlan):
    if plan.status != "in_approval":
        return None
    found = next((s for s in plan.signoffs if s.step_code == plan.pending_step), None)
    return found or next((s for s in plan.signoffs if s.status == "pending"), None)


def due_date(plan: BcpPlan) -> date | None:
    """When a final BCP is due for review: when its source BIA is due for renewal (the BCP
    follows its BIA); without that BIA, REVIEW_MONTHS after the day the BCP became final."""
    if plan.status != "final":
        return None
    bia = plans.bia_of(plan)
    due = bia_renewal.due_date(bia) if bia is not None else None
    if due is not None:
        return due
    made = _local_date(plan.finalised_at or plan.updated_at)
    return add_months(made, REVIEW_MONTHS) if made else None


def renewal_bucket(days_left: int | None) -> str | None:
    if days_left is None:
        return None
    if days_left < 0:
        return "overdue"
    if days_left <= 30:
        return "due_30"
    if days_left <= 60:
        return "due_60"
    if days_left <= RENEWAL_HORIZON_DAYS:
        return "due_90"
    return "later"


def escalated_at(plan: BcpPlan, step_code: str | None, since: datetime | None):
    """When the automatic run escalated this step (an "escalated" event since it became
    pending), or None."""
    found = [
        e.created_at
        for e in plan.events
        if e.action == "escalated"
        and (e.detail or {}).get("step") == step_code
        and e.created_at is not None
        and (since is None or e.created_at >= since)
    ]
    return max(found) if found else None


def wait_level(days: int, rules: dict | None = None) -> str:
    """ok / reminder / escalated, by the reminder rules (Administration > BCP configuration >
    Reminders and escalation). The approval board reads it too."""
    rules = rules or bcp_settings.get()
    if days >= int(rules.get("escalate_after_days", ESCALATION_DAYS)):
        return "escalated"
    if days >= int(rules.get("reminder_after_days", REMINDER_DAYS)):
        return "reminder"
    return "ok"


def std_status(plan: BcpPlan, *, now: datetime | None = None) -> tuple[str, str]:
    """`(status_group, status_detail)` of a BCP, as BIA Monitoring's `_std_status`."""
    now = now or now_utc()
    if plan.status == "draft":
        return "draft", revision_state(plan) or "waiting_submission"
    if plan.status == "in_approval":
        signoff = pending_signoff(plan)
        since = (signoff.pending_since if signoff else None) or plan.submitted_at
        step_code = signoff.step_code if signoff else None
        if (
            escalated_at(plan, step_code, since)
            or wait_level(working_days_between(since, now)) == "escalated"
        ):
            return "in_approval", "escalated"
        return "in_approval", "waiting_approval"
    if plan.status == "superseded":
        return "final", "expired"
    if plan.status in ("cancelled", "invalid"):
        return "final", plan.status
    due = due_date(plan)
    days_left = (due - local_today(now)).days if due else None
    bucket = renewal_bucket(days_left)
    if bucket and bucket != "later":
        return "in_renewal", bucket
    return "final", "full_approved"


def detail_label(detail: str, step_title: str | None = None) -> str:
    if detail == "waiting_approval":
        return f"Waiting for Approval by {step_title}" if step_title else "Waiting for Approval"
    return {
        "waiting_submission": "Waiting for Submission Task",
        "need_revision": "Need Revision",
        "in_revision": "In Revision",
        "escalated": "Escalated",
        "full_approved": "Full Approved",
        "expired": "Expired",
        "cancelled": "Cancelled",
        "invalid": "Invalid",
        "due_90": "Due in 90 days",
        "due_60": "Due in 60 days",
        "due_30": "Due in 30 days",
        "overdue": "Overdue",
    }.get(detail, detail)


# --- Loading what a user can see --------------------------------------------------------------


class _Names:
    """User names, loaded once per request."""

    def __init__(self):
        self._cache: dict[int, str | None] = {}

    def __call__(self, user_id: int | None) -> str | None:
        if not user_id:
            return None
        if user_id not in self._cache:
            user = db.session.get(User, user_id)
            self._cache[user_id] = (user.display_name or user.email) if user else None
        return self._cache[user_id]


def _org_codes() -> dict[str, str]:
    """Group name -> its code in Master data > Organization (the Group ID BIA Monitoring shows)."""
    rows = db.session.execute(
        db.select(OrganizationUnit.org_group, OrganizationUnit.code).where(
            OrganizationUnit.org_group != "",
            OrganizationUnit.code.is_not(None),
            OrganizationUnit.code != "",
        )
    )
    return {g.strip(): c.strip() for g, c in rows if g and c and c.strip()}


def _critical_categories(config_version_id: int | None, cache: dict) -> list[str]:
    if config_version_id not in cache:
        cache[config_version_id] = config.load(config_version_id).payload["scope"][
            "workaround_categories"
        ]
    return cache[config_version_id]


def _plan_row(plan: BcpPlan, names: _Names, categories: dict, now: datetime, newer=None) -> dict:
    """One BCP as a Monitoring row. `newer`: its Group's latest final BIA when that is a later
    one than the BCP's and still needs a BCP (a final BCP then needs an update)."""
    group, detail = std_status(plan, now=now)
    signoff = pending_signoff(plan)
    waiting_since = (signoff.pending_since if signoff else None) or plan.submitted_at
    due = due_date(plan)
    days_left = (due - local_today(now)).days if due else None
    critical = _critical_categories(plan.config_version_id, categories)
    bia_renewed = plan.status == "final" and newer is not None
    needs_sync = bia_renewed or (
        plan.status in ("draft", "in_approval") and sync.status(plan) is not None
    )
    last_change = plan.finalised_at or plan.submitted_at or plan.created_at
    submitted = next((e for e in reversed(plan.events) if e.action == "submitted"), None)
    step_code = signoff.step_code if signoff else None
    nudges = [
        e
        for e in plan.events
        if e.action == "reminded"
        and (e.detail or {}).get("step") == step_code
        and (e.detail or {}).get("sent", True)
    ]
    notices = [e for e in plan.events if e.action == "renewal_notice"]
    return {
        "kind": "plan",
        "id": plan.id,
        "ref_no": plan.ref_no,
        "name": plan.name,
        "status": plan.status,
        "status_group": group,
        "status_group_label": GROUP_LABELS[group],
        "status_detail": detail,
        "status_detail_label": detail_label(detail, signoff.title if signoff else None),
        "directorate": plan.directorate,
        "sub_directorate": plan.sub_directorate,
        "org_group": plan.org_group,
        "bia_id": plan.bia_assessment_id,
        "bia_ref_no": plan.bia_ref_no,
        "doc_version": plan.doc_version,
        "critical": sum(1 for fn in plan.functions if fn.in_bia and fn.category in critical),
        "coordinator": names(plan.coordinator_id),
        "alternate": names(plan.alternate_id),
        "coordinator_id": plan.coordinator_id,
        "alternate_id": plan.alternate_id,
        "created_by_id": plan.created_by_id,
        "signer_ids": [uid for s in plan.signoffs for uid in (s.user_id, s.on_behalf_by_id) if uid],
        "submitted_by": names(submitted.actor_id) if submitted else None,
        "submitted_at": _iso(plan.submitted_at),
        "finalised_at": _iso(plan.finalised_at),
        "renewal_date": due.isoformat() if due else None,
        "days_left": days_left,
        "bucket": renewal_bucket(days_left),
        "step_code": signoff.step_code if signoff else None,
        "step_title": signoff.title if signoff else None,
        "signer": {"name": signoff.name, "position": signoff.position} if signoff else None,
        "waiting_since": _iso(waiting_since) if signoff or plan.status == "in_approval" else None,
        "working_days_waiting": working_days_between(waiting_since, now)
        if plan.status == "in_approval"
        else None,
        "working_days_in_signoff": working_days_between(plan.submitted_at, now)
        if plan.status == "in_approval"
        else None,
        "level": wait_level(working_days_between(waiting_since, now))
        if plan.status == "in_approval"
        else None,
        "reminders_sent": len(nudges) if signoff else 0,
        "last_reminded_at": _iso(max((e.created_at for e in nudges), default=None)),
        "renewal_notices": len(notices),
        "last_renewal_notice_at": _iso(max((e.created_at for e in notices), default=None)),
        "needs_sync": needs_sync,
        "bia_renewed": bia_renewed,
        "latest_bia_id": newer.id if bia_renewed else None,
        "latest_bia_ref_no": newer.ref_no if bia_renewed else None,
        "no_longer_required": plan.status not in ("invalid", "cancelled", "superseded")
        and plans.no_longer_required(plan) is not None,
        "date": day.isoformat() if (day := _local_date(last_change)) else None,
        "updated_at": _iso(plan.updated_at),
    }


def _waiting_row(bia, critical: int, names: _Names) -> dict:
    """A Group whose latest final BIA needs a BCP that nobody made yet."""
    day = _local_date(bia.finalised_at)
    return {
        "kind": "not_started",
        "id": None,
        "ref_no": None,
        "name": None,
        "status": None,
        "status_group": "draft",
        "status_group_label": GROUP_LABELS["draft"],
        "status_detail": "waiting_submission",
        "status_detail_label": "Waiting for Submission Task",
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "bia_id": bia.id,
        "bia_ref_no": bia.ref_no,
        "doc_version": None,
        "critical": critical,
        "coordinator": names(bia.bcm_coordinator_id),
        "alternate": names(bia.bcm_alternate_id),
        "coordinator_id": bia.bcm_coordinator_id,
        "alternate_id": bia.bcm_alternate_id,
        "created_by_id": None,
        "signer_ids": [],
        "submitted_by": None,
        "submitted_at": None,
        "finalised_at": None,
        "renewal_date": None,
        "days_left": None,
        "bucket": None,
        "step_code": None,
        "step_title": None,
        "signer": None,
        "waiting_since": None,
        "working_days_waiting": None,
        "working_days_in_signoff": None,
        "level": None,
        "reminders_sent": 0,
        "last_reminded_at": None,
        "renewal_notices": 0,
        "last_renewal_notice_at": None,
        "needs_sync": False,
        "bia_renewed": False,
        "latest_bia_id": None,
        "latest_bia_ref_no": None,
        "no_longer_required": False,
        "date": day.isoformat() if day else None,
        "updated_at": _iso(bia.finalised_at),
    }


def _visible(row: dict, filters: Filters) -> bool:
    """As BIA Monitoring: every BCP with bcp.view_all; one's own directorate with bcp.monitor;
    otherwise the BCPs one takes part in (coordinator, alternate, maker or signer), and the
    Groups waiting for a BCP one coordinates."""
    if can_monitor_all(filters.permissions):
        return True
    user = filters.user
    if user is None:
        return False
    if user.id in (row["coordinator_id"], row["alternate_id"], row["created_by_id"]):
        return True
    if user.id in row["signer_ids"]:
        return True
    mine = (user.directorate or "").strip()
    return (
        can_monitor_directorate(filters.permissions)
        and bool(mine)
        and (row["directorate"] or "").strip() == mine
    )


def load_rows(filters: Filters, now: datetime | None = None) -> list[dict]:
    """Every BCP the user can see, and every Group still waiting for its first BCP."""
    now = now or now_utc()
    names = _Names()
    categories: dict = {}
    found = db.session.scalars(
        db.select(BcpPlan).options(
            selectinload(BcpPlan.signoffs),
            selectinload(BcpPlan.events),
            selectinload(BcpPlan.functions),
        )
    ).all()
    required = plans.required_categories()
    latest = {plans.path_of(bia): bia for bia in plans.latest_final_bias()}

    def newer_bia(plan: BcpPlan):
        bia = latest.get(plans.path_of(plan))
        if bia is None or bia.id == plan.bia_assessment_id:
            return None
        return bia if plans.critical_count(bia, required) else None

    rows = [_plan_row(plan, names, categories, now, newer_bia(plan)) for plan in found]
    running = {plans.path_of(p) for p in found if p.status in ("draft", "in_approval", "final")}
    for bia in latest.values():
        if plans.path_of(bia) in running:
            continue
        critical = plans.critical_count(bia, required)
        if critical:
            rows.append(_waiting_row(bia, critical, names))
    codes = _org_codes()
    for row in rows:
        row["group_code"] = codes.get((row["org_group"] or "").strip())
    return [row for row in rows if _visible(row, filters)]


# --- Filters ----------------------------------------------------------------------------------


def _org_matches(row: dict, filters: Filters) -> bool:
    if filters.directorate and (row["directorate"] or "") != filters.directorate:
        return False
    if filters.sub_directorate and (row["sub_directorate"] or "") != filters.sub_directorate:
        return False
    if filters.org_group and (row["org_group"] or "") != filters.org_group:
        return False
    return True


def _date_matches(row: dict, filters: Filters) -> bool:
    if not (filters.date_from or filters.date_to):
        return True
    if not row["date"]:
        return False
    day = date.fromisoformat(row["date"])
    if filters.date_from and day < filters.date_from:
        return False
    if filters.date_to and day > filters.date_to:
        return False
    return True


def _text_matches(row: dict, q: str | None) -> bool:
    if not q:
        return True
    term = q.lower()
    fields = (
        row["ref_no"],
        row["name"],
        row["org_group"],
        row["directorate"],
        row["sub_directorate"],
        row["bia_ref_no"],
        row["coordinator"],
        row["alternate"],
    )
    return any(term in (value or "").lower() for value in fields)


def state_matches(row: dict, state: str | None) -> bool:
    if not state:
        return True
    if state == "not_started":
        return row["kind"] == "not_started"
    if state == "needs_sync":
        return bool(row["needs_sync"])
    if state in STATE_GROUPS:
        return row["status_detail"] in STATE_GROUPS[state]
    return row["status_detail"] == state


def matches(row: dict, filters: Filters, *, state: bool = True) -> bool:
    return (
        _org_matches(row, filters)
        and _date_matches(row, filters)
        and _text_matches(row, filters.q)
        and (not state or state_matches(row, filters.state))
        and (filters.sync != "needed" or row["needs_sync"])
    )


def _paginate(items: list, page: int, per_page: int) -> dict:
    per_page = max(1, min(per_page, 100))
    page = max(1, page)
    start = (page - 1) * per_page
    return {
        "items": items[start : start + per_page],
        "total": len(items),
        "page": page,
        "per_page": per_page,
    }


def _clean(row: dict) -> dict:
    """What the page reads (the ids used for visibility stay on the server)."""
    return {
        k: v
        for k, v in row.items()
        if k not in ("coordinator_id", "alternate_id", "created_by_id", "signer_ids")
    }


# --- What the page reads ----------------------------------------------------------------------


def org_values(filters: Filters) -> dict:
    rows = load_rows(filters)
    directorates = sorted({r["directorate"] for r in rows if r["directorate"]})
    subs = sorted(
        {
            r["sub_directorate"]
            for r in rows
            if r["sub_directorate"]
            and (not filters.directorate or r["directorate"] == filters.directorate)
        }
    )
    groups = sorted(
        {
            r["org_group"]
            for r in rows
            if r["org_group"]
            and (not filters.directorate or r["directorate"] == filters.directorate)
            and (not filters.sub_directorate or r["sub_directorate"] == filters.sub_directorate)
        }
    )
    return {"directorates": directorates, "sub_directorates": subs, "groups": groups}


def _months(date_from: date | None, date_to: date | None, today: date) -> list[str]:
    end = date_to or today
    start = date_from or add_months(end.replace(day=1), -11)
    start, end = start.replace(day=1), end.replace(day=1)
    if (end.year - start.year) * 12 + end.month - start.month > 59:
        start = add_months(end, -59)
    months = []
    cursor = start
    while cursor <= end:
        months.append(f"{cursor.year}-{cursor.month:02d}")
        cursor = add_months(cursor, 1)
    return months


def overview(filters: Filters) -> dict:
    now = now_utc()
    all_rows = load_rows(filters, now)
    rows = [r for r in all_rows if matches(r, filters)]
    details = Counter(r["status_detail"] for r in rows)
    groups = Counter(r["status_group"] for r in rows)
    cards = {key: details.get(key, 0) for key in DETAILS}
    cards.update(
        {
            "not_started": sum(1 for r in rows if r["kind"] == "not_started"),
            "in_signoff": groups.get("in_approval", 0),
            "in_renewal": groups.get("in_renewal", 0),
            "needs_sync": sum(1 for r in rows if r["needs_sync"]),
            "no_longer_required": sum(1 for r in rows if r["no_longer_required"]),
            "total": len(rows),
        }
    )
    by_directorate = Counter(r["directorate"] or "Unassigned" for r in rows)
    months = _months(filters.date_from, filters.date_to, local_today(now))
    finalised = Counter(
        r["finalised_at"][:7]
        for r in rows
        if r["kind"] == "plan" and r["finalised_at"] and r["finalised_at"][:7] in months
    )
    years = sorted(
        {int(r["date"][:4]) for r in all_rows if r["date"]},
        reverse=True,
    )
    return {
        "cards": cards,
        "by_status_group": [
            {"group": key, "label": label, "count": groups.get(key, 0)}
            for key, label in GROUP_LABELS.items()
        ],
        "by_directorate": [
            {"directorate": name, "count": count} for name, count in by_directorate.most_common()
        ],
        "finalised_per_month": [{"month": m, "plans": finalised.get(m, 0)} for m in months],
        "available_years": years,
        "as_of": local_today(now).isoformat(),
    }


def renewals(filters: Filters, page: int = 1, per_page: int = 20) -> dict:
    rows = [
        r
        for r in load_rows(filters)
        if r["status_group"] == "in_renewal" and matches(r, filters, state=False)
    ]
    counts = Counter(r["bucket"] for r in rows)
    if filters.bucket:
        rows = [r for r in rows if r["bucket"] == filters.bucket]
    rows.sort(key=lambda r: (r["days_left"], r["org_group"] or ""))
    result = _paginate([_clean(r) for r in rows], page, per_page)
    result["counts"] = {
        key: counts.get(key, 0) for key in ("overdue", "due_30", "due_60", "due_90")
    }
    return result


STATUS_ORDER = {
    "need_revision": 0,
    "overdue": 1,
    "escalated": 2,
    "in_revision": 3,
    "due_30": 4,
    "waiting_approval": 5,
    "waiting_submission": 6,
    "due_60": 7,
    "due_90": 8,
    "full_approved": 9,
    "invalid": 10,
    "expired": 11,
    "cancelled": 12,
}


def _sort(rows: list[dict], sort: str | None, direction: str) -> list[dict]:
    reverse = direction == "desc"
    if sort in ("ref_no", "name", "org_group", "directorate", "sub_directorate", "bia_ref_no"):
        return sorted(rows, key=lambda r: (r[sort] or "").lower(), reverse=reverse)
    if sort in ("updated_at", "finalised_at", "submitted_at", "renewal_date", "waiting_since"):
        filled = sorted((r for r in rows if r[sort]), key=lambda r: r[sort], reverse=reverse)
        return filled + [r for r in rows if not r[sort]]
    if sort in ("critical", "working_days_waiting", "working_days_in_signoff", "days_left"):
        filled = sorted(
            (r for r in rows if r[sort] is not None), key=lambda r: r[sort], reverse=reverse
        )
        return filled + [r for r in rows if r[sort] is None]
    if sort == "status":
        return sorted(rows, key=lambda r: STATUS_ORDER.get(r["status_detail"], 99), reverse=reverse)
    # Default: what needs attention first, then the Group.
    return sorted(
        rows,
        key=lambda r: (STATUS_ORDER.get(r["status_detail"], 99), (r["org_group"] or "").lower()),
    )


def register(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "asc",
) -> dict:
    rows = [r for r in load_rows(filters) if matches(r, filters)]
    return _paginate([_clean(r) for r in _sort(rows, sort, direction)], page, per_page)


def _bottleneck_rows(filters: Filters) -> list[dict]:
    return [
        r
        for r in load_rows(filters)
        if r["status_group"] == "in_approval" and matches(r, filters, state=False)
    ]


def bottlenecks(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "desc",
) -> dict:
    rows = _bottleneck_rows(filters)
    if not sort:
        rows.sort(key=lambda r: r["working_days_waiting"] or 0, reverse=True)
    else:
        rows = _sort(rows, sort, direction)
    return _paginate([_clean(r) for r in rows], page, per_page)


def step_averages(filters: Filters) -> dict:
    """Average working days per sign-off step: the steps decided so far, and the waits of the
    BCPs still in approval."""
    visible = {r["id"] for r in load_rows(filters) if r["kind"] == "plan" and matches(r, filters)}
    waits: dict[str, list[int]] = defaultdict(list)
    titles: dict[str, str] = {}
    found = (
        db.session.scalars(
            db.select(BcpPlan)
            .options(selectinload(BcpPlan.signoffs))
            .where(BcpPlan.id.in_(visible))
        ).all()
        if visible
        else []
    )
    now = now_utc()
    for plan in found:
        for s in plan.signoffs:
            titles.setdefault(s.step_code, s.title)
            if s.status in ("approved", "rejected") and s.pending_since and s.decided_at:
                waits[s.step_code].append(working_days_between(s.pending_since, s.decided_at))
            elif s.status == "pending" and s.pending_since and plan.status == "in_approval":
                waits[s.step_code].append(working_days_between(s.pending_since, now))
    items = [
        {
            "step": code,
            "step_title": titles.get(code, code),
            "approvals": len(values),
            "average_working_days": round(sum(values) / len(values), 1) if values else None,
        }
        for code, values in waits.items()
    ]
    return {"items": items}


# --- Export to Excel --------------------------------------------------------------------------


def _day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


COLUMNS = {
    "register": [
        ("BCP ref. no.", "text", lambda r: r["ref_no"] or "—"),
        ("BCP name", "text", lambda r: r["name"]),
        ("Group", "text", lambda r: r["org_group"]),
        ("Group ID", "text", lambda r: r["group_code"]),
        ("Directorate", "text", lambda r: r["directorate"]),
        ("Sub directorate", "text", lambda r: r["sub_directorate"]),
        ("Status group", "text", lambda r: r["status_group_label"]),
        ("Status", "text", lambda r: r["status_detail_label"]),
        ("Needs sync", "text", lambda r: "Yes" if r["needs_sync"] else ""),
        ("Source BIA ref. no.", "text", lambda r: r["bia_ref_no"]),
        ("BCP version", "int", lambda r: r["doc_version"]),
        ("Critical functions", "int", lambda r: r["critical"]),
        ("BCM Coordinator", "text", lambda r: r["coordinator"]),
        ("Alternate", "text", lambda r: r["alternate"]),
        ("Submitted at", "date", lambda r: _day(r["submitted_at"])),
        ("Final on", "date", lambda r: _day(r["finalised_at"])),
        ("Review date", "date", lambda r: _day(r["renewal_date"])),
    ],
    "renewals": [
        ("Group", "text", lambda r: r["org_group"]),
        ("Group ID", "text", lambda r: r["group_code"]),
        ("Directorate", "text", lambda r: r["directorate"]),
        ("Due", "text", lambda r: r["status_detail_label"]),
        ("Days left", "int", lambda r: r["days_left"]),
        ("Review date", "date", lambda r: _day(r["renewal_date"])),
        ("Last final BCP", "text", lambda r: r["ref_no"]),
        ("Last final BCP date", "date", lambda r: _day(r["finalised_at"])),
        ("BIA renewed", "text", lambda r: r["latest_bia_ref_no"] or ""),
        ("BCM Coordinator", "text", lambda r: r["coordinator"]),
        ("Alternate", "text", lambda r: r["alternate"]),
        ("Reminders sent", "int", lambda r: r["renewal_notices"]),
    ],
    "bottlenecks": [
        ("Group", "text", lambda r: r["org_group"]),
        ("BCP ref. no.", "text", lambda r: r["ref_no"]),
        ("Current approval step", "text", lambda r: r["step_title"]),
        ("Approver", "text", lambda r: (r["signer"] or {}).get("name")),
        ("Status", "text", lambda r: r["status_detail_label"]),
        ("Waiting since", "date", lambda r: _day(r["waiting_since"])),
        ("Working days waiting", "int", lambda r: r["working_days_waiting"]),
        ("Working days in approval", "int", lambda r: r["working_days_in_signoff"]),
        ("Reminders sent", "int", lambda r: r["reminders_sent"]),
    ],
}
TITLES = {
    "register": "BCP Monitoring – List",
    "renewals": "BCP Monitoring – Renewals",
    "bottlenecks": "BCP Monitoring – Approval",
}


def export_xlsx(filters: Filters, view: str) -> tuple[bytes, int]:
    if view == "renewals":
        rows = renewals(filters, per_page=100_000)["items"]
    elif view == "bottlenecks":
        rows = bottlenecks(filters, per_page=100_000)["items"]
    else:
        view = "register"
        rows = register(filters, per_page=100_000)["items"]
    columns = COLUMNS[view]

    book = Workbook()
    sheet = book.active
    sheet.title = TITLES[view].split("–")[-1].strip()[:31]
    sheet.append([TITLES[view]])
    sheet["A1"].font = Font(bold=True, size=13, color="790008")
    sheet.append([f"Filters: {filters.describe()}"])
    sheet["A2"].font = Font(size=10, color="475569")
    sheet.append([f"Exported {local_today().strftime('%d %b %Y')} · {len(rows)} rows"])
    sheet["A3"].font = Font(size=10, color="475569")
    sheet.append([])
    append_safe(sheet, [name for name, _, _ in columns])
    header = sheet.max_row
    side = Side(style="thin", color="E2E8F0")
    border = Border(left=side, right=side, top=side, bottom=side)
    for cell in sheet[header]:
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        append_safe(sheet, [read(row) for _, _, read in columns])
        for index, (_, kind, _) in enumerate(columns, 1):
            cell = sheet.cell(sheet.max_row, index)
            cell.border = border
            if kind == "date" and cell.value is not None:
                cell.number_format = "d mmm yyyy"
            elif kind == "int":
                cell.alignment = Alignment(horizontal="right")
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    last = sheet.cell(header, len(columns)).column_letter
    sheet.auto_filter.ref = f"A{header}:{last}{sheet.max_row}"
    for index, (name, kind, _) in enumerate(columns, 1):
        letter = sheet.cell(header, index).column_letter
        sheet.column_dimensions[letter].width = 16 if kind != "text" else max(len(name) + 4, 18)
    out = BytesIO()
    book.save(out)
    return out.getvalue(), len(rows)
