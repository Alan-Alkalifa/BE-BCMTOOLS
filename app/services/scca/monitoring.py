"""SCCA Monitoring: KPIs, renewals, the application register and approval bottlenecks.

Monitoring counts applications, each by its latest SCCA (by assessment date, then id); the
status filter is the application's state: it has a final SCCA, or an open draft or approval. Two
SCCAs belong to the same application when their application code matches, or, without a
code, their name. Every view takes the same filters; a card on the overview is the row count
of the view it opens, so the numbers always agree.

The data is read once as plain columns (no ORM objects) and grouped in Python: a few
thousand SCCAs take milliseconds, and it works the same on MySQL and SQLite.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import aliased

from ...extensions import db
from ...models import Application as AppRow
from ...models import (
    AuditEvent,
    SccaApprovalEvent,
    SccaAssessment,
    SccaSettings,
    SccaSignoff,
    User,
)
from ...models.scca import CATEGORIES
from ..sanitize import append_safe
from . import config as scca_config
from .roles import role_title
from .workdays import local_today, now_utc, working_days_between, working_time

RENEWAL_HORIZON_DAYS = 90
BUCKET_LABELS = {"overdue": "Overdue", "due_30": "Due in 30 days", "due_90": "Due in 31–90 days"}
WAIT_LEVEL_LABELS = {"ok": "On time", "reminder": "Reminder due", "escalated": "Escalated"}


def _status_text(ref: dict | None) -> str | None:
    """An SCCA's status in words for the Excel exports: In revision for a rejected draft."""
    if not ref:
        return None
    return "in revision" if ref.get("in_revision") else ref["status"].replace("_", " ")


REGISTER_HISTORY = 10


@dataclass
class Filters:
    date_from: date | None = None
    date_to: date | None = None
    categories: tuple[str, ...] = ()
    status: str | None = None
    department: str | None = None
    q: str | None = None
    reason: str | None = None
    # The application owner's organization (users HR fields).
    directorate: str | None = None
    sub_directorate: str | None = None
    division: str | None = None
    # The assessments this user may see; None means every SCCA (scca.monitor or view-all).
    scope: frozenset[int] | None = None

    def describe(self) -> str:
        parts = []
        if self.date_from or self.date_to:
            parts.append(f"Assessment date {self.date_from or '…'} to {self.date_to or '…'}")
        if self.categories:
            parts.append("Category " + ", ".join(self.categories))
        if self.status:
            parts.append(f"Status {self.status}")
        for label, value in (
            ("Directorate", self.directorate),
            ("Sub directorate", self.sub_directorate),
            ("Division", self.division),
            ("Department", self.department),
        ):
            if value:
                parts.append(f"{label} {value}")
        if self.reason:
            parts.append(f"Reason {self.reason}")
        if self.q:
            parts.append(f'Search "{self.q}"')
        return "; ".join(parts) or "No filters"


@dataclass
class Sca:
    """One SCCA, as the views need it."""

    id: int
    ref_no: str | None
    code: str | None
    name: str
    status: str
    category: str | None
    assessment_date: date | None
    due_date: date | None
    submitted_at: datetime | None
    finalised_at: datetime | None
    created_at: datetime | None
    assessor: str | None
    owner: str | None
    department: str | None
    it_support: str | None
    pending_role: str | None
    reason: str | None = None
    application_id: int | None = None
    contributor: str | None = None
    owner_directorate: str | None = None
    owner_sub_directorate: str | None = None
    owner_division: str | None = None
    app_directorate: str | None = None
    renewal_of_id: int | None = None
    contributor_id: int | None = None
    in_revision: bool = False
    migrated: bool = False
    need_revision: bool = False

    @property
    def directorate(self) -> str | None:
        return self.app_directorate or self.owner_directorate

    @property
    def key(self) -> str:
        code = (self.code or "").strip().upper()
        return code or "name:" + self.name.strip().lower()

    @property
    def sort_key(self):
        return (self.assessment_date or date.min, self.id)


@dataclass
class Application:
    key: str
    sccas: list[Sca] = field(default_factory=list)  # newest first

    @property
    def latest(self) -> Sca:
        return self.sccas[0]

    @property
    def latest_final(self) -> Sca | None:
        return next((row for row in self.sccas if row.status == "final"), None)

    @property
    def open(self) -> Sca | None:
        """A draft or in-approval SCCA newer than the latest final one."""
        final = self.latest_final
        return next(
            (
                row
                for row in self.sccas
                if row.status != "final" and (final is None or row.sort_key > final.sort_key)
            ),
            None,
        )


def _load(filters: Filters | None = None) -> list[Sca]:
    """Every SCCA in the user's scope (all of them for BCM and management)."""
    owner = aliased(User)
    assessor = aliased(User)
    contributor = aliased(User)
    query = (
        db.select(
            SccaAssessment.id,
            SccaAssessment.ref_no,
            SccaAssessment.application_code,
            SccaAssessment.application_name,
            SccaAssessment.status,
            db.func.coalesce(SccaAssessment.final_category, SccaAssessment.computed_category),
            SccaAssessment.assessment_date,
            SccaAssessment.due_date,
            SccaAssessment.submitted_at,
            SccaAssessment.finalised_at,
            SccaAssessment.created_at,
            assessor.display_name,
            SccaAssessment.application_owner,
            owner.department,
            SccaAssessment.it_support,
            SccaAssessment.pending_role,
            SccaAssessment.assessment_reason,
            SccaAssessment.application_id,
            contributor.display_name,
            owner.directorate,
            owner.sub_directorate,
            owner.division,
            AppRow.directorate,
            SccaAssessment.renewal_of_id,
            SccaAssessment.contributor_id,
            db.and_(
                SccaAssessment.status == "draft",
                db.select(SccaSignoff.id)
                .where(
                    SccaSignoff.assessment_id == SccaAssessment.id,
                    SccaSignoff.status == "rejected",
                )
                .exists(),
            ),
            SccaAssessment.migrated_at.is_not(None),
        )
        .outerjoin(owner, owner.id == SccaAssessment.application_owner_user_id)
        .outerjoin(assessor, assessor.id == SccaAssessment.created_by_id)
        .outerjoin(contributor, contributor.id == SccaAssessment.contributor_id)
        .outerjoin(AppRow, AppRow.id == SccaAssessment.application_id)
    )
    scope = filters.scope if filters else None
    if scope is not None:
        if not scope:
            return []
        query = query.where(SccaAssessment.id.in_(scope))
    rows = [Sca(*row) for row in db.session.execute(query)]
    _mark_need_revision(rows)
    return rows


_EDIT_EVENTS = ("scca.updated", "scca.ratings_saved", "scca.interdependencies_saved")


def _mark_need_revision(rows: list[Sca]) -> None:
    """An in-revision SCCA needs revision when no edit was saved after the latest rejection."""
    by_id = {row.id: row for row in rows if row.in_revision}
    if not by_id:
        return
    ids = list(by_id)
    events = db.session.execute(
        db.select(AuditEvent.target_id, AuditEvent.id, AuditEvent.event, AuditEvent.created_at)
        .where(
            AuditEvent.target_type == "scca_assessment",
            AuditEvent.target_id.in_(ids),
            AuditEvent.event.in_(("scca.rejected", *_EDIT_EVENTS)),
        )
        .order_by(AuditEvent.id)
    ).all()
    reject_id: dict[int, int] = {}
    edit_after: dict[int, bool] = {}
    latest_edit_at: dict[int, datetime] = {}
    for target_id, event_id, event, created_at in events:
        if event == "scca.rejected":
            reject_id[target_id] = event_id
            edit_after[target_id] = False
        else:
            if target_id in reject_id:
                edit_after[target_id] = True
            latest_edit_at[target_id] = created_at
    missing = [aid for aid in ids if aid not in reject_id]
    rejected_at: dict[int, datetime] = {}
    if missing:
        for aid, decided_at in db.session.execute(
            db.select(SccaSignoff.assessment_id, db.func.max(SccaSignoff.decided_at))
            .where(SccaSignoff.assessment_id.in_(missing), SccaSignoff.status == "rejected")
            .group_by(SccaSignoff.assessment_id)
        ):
            if decided_at:
                rejected_at[aid] = decided_at
    for aid, row in by_id.items():
        if aid in reject_id:
            row.need_revision = not edit_after.get(aid, False)
        elif aid in rejected_at and aid in latest_edit_at:
            row.need_revision = latest_edit_at[aid] <= rejected_at[aid]
        else:
            row.need_revision = True


def _applications(rows: list[Sca]) -> list[Application]:
    grouped: dict[str, list[Sca]] = defaultdict(list)
    for row in rows:
        grouped[row.key].append(row)
    apps = [
        Application(key, sorted(items, key=lambda r: r.sort_key, reverse=True))
        for key, items in grouped.items()
    ]
    return sorted(apps, key=lambda app: app.latest.name.lower())


def _matches(row: Sca, filters: Filters, *, status: bool = True, period: bool = True) -> bool:
    if period and filters.date_from and (row.assessment_date or date.min) < filters.date_from:
        return False
    if period and filters.date_to and (row.assessment_date or date.max) > filters.date_to:
        return False
    if filters.categories and row.category not in filters.categories:
        return False
    if status and filters.status and row.status != filters.status:
        return False
    if filters.department and (row.department or "") != filters.department:
        return False
    if filters.directorate and (row.directorate or "") != filters.directorate:
        return False
    if filters.sub_directorate and (row.owner_sub_directorate or "") != filters.sub_directorate:
        return False
    if filters.division and (row.owner_division or "") != filters.division:
        return False
    if filters.reason and row.reason != filters.reason:
        return False
    if filters.q:
        term = filters.q.lower()
        haystack = " ".join(filter(None, [row.name, row.code, row.ref_no])).lower()
        if term not in haystack:
            return False
    return True


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _sca_ref(row: Sca | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "ref_no": row.ref_no,
        "status": row.status,
        "in_revision": bool(row.in_revision),
        "need_revision": bool(row.need_revision),
        "migrated": bool(row.migrated),
        "category": row.category,
        "assessment_date": _iso(row.assessment_date),
        "finalised_at": _iso(row.finalised_at),
        "due_date": _iso(row.due_date),
        "pending_role": row.pending_role,
        "pending_step": role_title(row.pending_role) or None,
    }


def departments(filters: Filters | None = None) -> list[str]:
    return org_values(filters)["departments"]


def org_values(filters: Filters | None = None) -> dict[str, list[str]]:
    """The organization values of the application owners in scope, for the filters."""
    rows = _load(filters)

    def values(get):
        return sorted({value for row in rows if (value := get(row))})

    return {
        "directorates": values(lambda row: row.directorate),
        "sub_directorates": values(lambda row: row.owner_sub_directorate),
        "divisions": values(lambda row: row.owner_division),
        "departments": values(lambda row: row.department),
    }


# --- views --------------------------------------------------------------------------------


def register(filters: Filters, rows: list[Sca] | None = None) -> list[dict]:
    """One row per application, judged by its latest SCCA."""
    items = []
    for app in _applications(rows if rows is not None else _load(filters)):
        latest, final = app.latest, app.latest_final
        judged = Sca(**{**latest.__dict__, "category": final.category if final else None})
        if not _matches(judged, filters, status=False):
            continue
        # Status = the application's state: final SCCA, or open draft / approval / revision.
        if filters.status == "final" and final is None:
            continue
        if filters.status in {"draft", "in_approval"} and (
            app.open is None or app.open.status != filters.status
        ):
            continue
        if filters.status == "in_revision" and (
            app.open is None or not app.open.in_revision
        ):
            continue
        if filters.status == "need_revision" and (
            app.open is None or not app.open.need_revision
        ):
            continue
        items.append(
            {
                "key": app.key,
                "application_name": latest.name,
                "application_code": latest.code,
                "application_id": latest.application_id,
                "department": latest.department,
                "directorate": latest.directorate,
                "sub_directorate": latest.owner_sub_directorate,
                "category": final.category if final else None,
                "latest_final": _sca_ref(final),
                "renewal_date": _iso(final.due_date) if final else None,
                "open": _sca_ref(app.open),
                "latest_status": latest.status,
                "assessor": latest.assessor,
                "contributor": latest.contributor,
                "owner": latest.owner,
                "it_support": latest.it_support,
                "scca_count": len(app.sccas),
                "history": [_sca_ref(row) for row in app.sccas[:REGISTER_HISTORY]],
            }
        )
    return items


def renewals(filters: Filters, rows: list[Sca] | None = None, today: date | None = None):
    """Applications whose latest final SCCA is due within 90 days or overdue."""
    today = today or local_today()
    horizon = today + timedelta(days=RENEWAL_HORIZON_DAYS)
    items = []
    for app in _applications(rows if rows is not None else _load(filters)):
        final = app.latest_final
        if final is None or final.due_date is None or final.due_date > horizon:
            continue
        if not _matches(final, filters, status=False, period=False):
            continue
        days_left = (final.due_date - today).days
        bucket = "overdue" if days_left < 0 else "due_30" if days_left <= 30 else "due_90"
        renewal = app.open
        items.append(
            {
                "key": app.key,
                "application_name": final.name,
                "application_code": final.code,
                "application_id": final.application_id,
                "department": final.department,
                "directorate": final.directorate,
                "sub_directorate": final.owner_sub_directorate,
                "category": final.category,
                "last_final": _sca_ref(final),
                "renewal_date": _iso(final.due_date),
                "days_left": days_left,
                "bucket": bucket,
                "assessor": final.assessor,
                "contributor": final.contributor,
                "contributor_id": final.contributor_id,
                "owner": final.owner,
                "renewal": _sca_ref(renewal),
                "renewal_status": (
                    ("in_revision" if renewal.in_revision else renewal.status)
                    if renewal
                    else "not_started"
                ),
            }
        )
    order = {"overdue": 0, "due_30": 1, "due_90": 2}
    return sorted(items, key=lambda row: (order[row["bucket"]], row["days_left"]))


def bottlenecks(filters: Filters, now: datetime | None = None) -> list[dict]:
    """Every SCCA in approval, longest-waiting step first."""
    now = now or now_utc()
    rows = {row.id: row for row in _load(filters) if row.status == "in_approval"}
    if not rows:
        return []
    approver = aliased(User)
    steps = db.session.execute(
        db.select(SccaSignoff, approver.display_name, approver.email)
        .join(SccaAssessment, SccaAssessment.id == SccaSignoff.assessment_id)
        .outerjoin(approver, approver.id == SccaSignoff.user_id)
        .where(
            SccaAssessment.status == "in_approval",
            SccaSignoff.role == SccaAssessment.pending_role,
        )
    ).all()
    settings = db.session.scalars(db.select(SccaSettings)).first()
    escalate = settings.escalate_after_days if settings else 7
    remind = settings.reminder_after_days if settings else 3
    items = []
    for step, name, email in steps:
        row = rows.get(step.assessment_id)
        if row is None or not _matches(row, filters, status=False):
            continue
        waiting = working_days_between(step.pending_since or row.submitted_at, now)
        items.append(
            {
                "id": row.id,
                "ref_no": row.ref_no,
                "application_name": row.name,
                "application_code": row.code,
                "department": row.department,
                "category": row.category,
                "reason": row.reason,
                "step": step.role,
                "step_title": role_title(step.role),
                "approver": name or step.name,
                "approver_email": email,
                "approver_id": step.user_id,
                "waiting_since": _iso(step.pending_since or row.submitted_at),
                "working_days_waiting": waiting,
                "level": "escalated"
                if waiting >= escalate
                else "reminder"
                if waiting >= remind
                else "ok",
                "reminders_sent": step.reminders_sent or 0,
                "escalated_at": _iso(step.escalated_at),
                "submitted_at": _iso(row.submitted_at),
                "working_days_in_approval": working_days_between(row.submitted_at, now),
            }
        )
    return sorted(items, key=lambda row: -row["working_days_waiting"])


def step_averages(filters: Filters, now: datetime | None = None) -> list[dict]:
    """Average working days each sign-off step took, over the steps approved in the period.

    A step's clock starts when it becomes current: at submit for the first step, when the
    step before it is approved, or when BCM hands it to someone else. Time is counted to the
    second on working days (workdays.working_time), so a step approved the same day counts
    as a fraction of a day instead of zero.
    """
    now = now or now_utc()
    start = (
        datetime.combine(filters.date_from, datetime.min.time())
        if filters.date_from
        else now - timedelta(days=365)
    )
    end = datetime.combine(filters.date_to, datetime.max.time()) if filters.date_to else now
    allowed = {
        row.id for row in _load(filters) if _matches(row, filters, status=False, period=False)
    }
    events = db.session.execute(
        db.select(
            SccaApprovalEvent.assessment_id,
            SccaApprovalEvent.action,
            SccaApprovalEvent.role,
            SccaApprovalEvent.created_at,
        )
        .where(SccaApprovalEvent.assessment_id.in_(allowed or {0}))
        .order_by(SccaApprovalEvent.assessment_id, SccaApprovalEvent.id)
    ).all()
    durations: dict[str, list[float]] = defaultdict(list)
    started: dict[int, datetime] = {}
    for assessment_id, action, role, at in events:
        if action in {"submitted", "reassigned"}:
            started[assessment_id] = at
        elif action in {"approved", "approved_on_behalf"}:
            begun = started.get(assessment_id)
            if begun is not None and role and start <= at <= end:
                durations[role].append(working_time(begun, at))
            started[assessment_id] = at
        elif action in {"rejected", "recalled", "finalised"}:
            started.pop(assessment_id, None)
    codes = scca_config.known_step_codes()
    codes += [role for role in durations if role not in codes]
    return [
        {
            "step": role,
            "step_title": role_title(role),
            "approvals": len(durations[role]),
            "average_working_days": (
                round(sum(durations[role]) / len(durations[role]), 2) if durations[role] else None
            ),
        }
        for role in codes
    ]


def overview(filters: Filters, now: datetime | None = None) -> dict:
    now = now or now_utc()
    rows = _load(filters)
    apps = register(filters, rows)
    renewal_rows = renewals(filters, rows, local_today(now))
    stuck = bottlenecks(filters, now)
    finals = [app for app in apps if app["latest_final"]]
    by_category = {category: 0 for category in CATEGORIES}
    for app in finals:
        if app["category"] in by_category:
            by_category[app["category"]] += 1
    months = _months(filters, now)
    finalised = {month: 0 for month in months}
    for row in rows:
        if (
            row.status == "final"
            and row.finalised_at
            and _matches(row, filters, status=False, period=False)
        ):
            month = row.finalised_at.strftime("%Y-%m")
            if month in finalised:
                finalised[month] += 1
    return {
        "cards": {
            "applications_assessed": len(finals),
            "in_approval": len(stuck),
            "drafts": sum(1 for app in apps if (app["open"] or {}).get("status") == "draft"),
            "need_revision": sum(1 for app in apps if (app["open"] or {}).get("need_revision")),
            "in_revision": sum(1 for app in apps if (app["open"] or {}).get("in_revision")),
            "overdue_renewals": sum(1 for row in renewal_rows if row["bucket"] == "overdue"),
            "due_in_90_days": sum(1 for row in renewal_rows if row["bucket"] != "overdue"),
            "stuck_approvals": sum(1 for row in stuck if row["level"] == "escalated"),
        },
        "by_category": [
            {"category": key, "applications": value} for key, value in by_category.items()
        ],
        "finalised_per_month": [{"month": key, "sccas": value} for key, value in finalised.items()],
    }


def _months(filters: Filters, now: datetime) -> list[str]:
    end = filters.date_to or local_today(now)
    start = filters.date_from or (end.replace(day=1) - timedelta(days=334)).replace(day=1)
    months, cursor = [], start.replace(day=1)
    while cursor <= end and len(months) < 60:
        months.append(cursor.strftime("%Y-%m"))
        cursor = (cursor + timedelta(days=32)).replace(day=1)
    return months


def application_sccas(filters: Filters, key: str) -> list[dict]:
    """Every SCCA of one application (Register > SCCA(s)), newest first, within the user's
    scope. The latest final is *Current*; the final SCCAs before it are *Replaced*."""
    rows = [row for row in _load(filters) if row.key == key]
    rows.sort(key=lambda row: row.sort_key, reverse=True)
    by_id = {row.id: row for row in rows}
    finals = [row for row in rows if row.status == "final"]
    current = finals[0].id if finals else None
    items = []
    for row in rows:
        renews = by_id.get(row.renewal_of_id) if row.renewal_of_id else None
        items.append(
            {
                **_sca_ref(row),
                "application_name": row.name,
                "application_code": row.code,
                "reason": row.reason,
                "assessor": row.assessor,
                "contributor": row.contributor,
                "renews": _sca_ref(renews) if renews else None,
                "mark": (
                    "current"
                    if row.id == current
                    else "replaced"
                    if row.status == "final"
                    else None
                ),
            }
        )
    return items


# --- Excel ----------------------------------------------------------------------------------

def _mark_label(mark: str | None) -> str | None:
    if mark == "current":
        return "Active"
    if mark == "replaced":
        return "Inactive"
    return None


EXPORTS = {
    "register": (
        "Application register",
        [
            ("Application name", lambda r: r["application_name"]),
            ("Application code", lambda r: r["application_code"]),
            ("Directorate owner", lambda r: r["directorate"]),
            ("Owner sub-directorate", lambda r: r["sub_directorate"]),
            ("Owner department", lambda r: r["department"]),
            ("Category", lambda r: r["category"]),
            ("Latest final SCCA ref. no.", lambda r: (r["latest_final"] or {}).get("ref_no")),
            (
                "Latest final SCCA date",
                lambda r: ((r["latest_final"] or {}).get("finalised_at") or "")[:10] or None,
            ),
            ("Renewal date", lambda r: r["renewal_date"]),
            ("Status", lambda r: _status_text(r["open"])),
            ("Current approval step", lambda r: (r["open"] or {}).get("pending_step")),
            ("Assessor", lambda r: r["assessor"]),
            ("Contributor", lambda r: r["contributor"]),
            ("SCCAs", lambda r: r["scca_count"]),
        ],
    ),
    "renewals": (
        "Renewals due",
        [
            ("Application name", lambda r: r["application_name"]),
            ("Application code", lambda r: r["application_code"]),
            ("Directorate owner", lambda r: r["directorate"]),
            ("Owner sub-directorate", lambda r: r["sub_directorate"]),
            ("Owner department", lambda r: r["department"]),
            ("Category", lambda r: r["category"]),
            ("Latest final SCCA ref. no.", lambda r: r["last_final"]["ref_no"]),
            (
                "Latest final SCCA date",
                lambda r: (r["last_final"]["finalised_at"] or "")[:10] or None,
            ),
            ("Renewal date", lambda r: r["renewal_date"]),
            ("Due", lambda r: BUCKET_LABELS.get(r["bucket"], r["bucket"])),
            ("Days left", lambda r: r["days_left"]),
            ("Assessor", lambda r: r["assessor"]),
            ("Contributor", lambda r: r["contributor"]),
            ("Renewal status", lambda r: r["renewal_status"].replace("_", " ")),
            ("Renewal SCCA ref. no.", lambda r: (r["renewal"] or {}).get("ref_no")),
            ("Current renewal step", lambda r: (r["renewal"] or {}).get("pending_step")),
        ],
    ),
    "bottlenecks": (
        "Approval bottlenecks",
        [
            ("Application name", lambda r: r["application_name"]),
            ("SCCA ref. no.", lambda r: r["ref_no"]),
            ("Current approval step", lambda r: r["step_title"]),
            ("Approver", lambda r: r["approver"]),
            ("Status", lambda r: WAIT_LEVEL_LABELS.get(r["level"], r["level"])),
            ("Assess since", lambda r: (r["waiting_since"] or "")[:10] or None),
            ("Assess days", lambda r: r["working_days_waiting"]),
            ("Reminders sent", lambda r: r["reminders_sent"]),
            ("Escalated on", lambda r: (r["escalated_at"] or "")[:10] or None),
            ("Working days in approval", lambda r: r["working_days_in_approval"]),
        ],
    ),
}


APPLICATION_SCCAS = (
    "SCCA history",
    [
        ("SCCA ref. no.", lambda r: r["ref_no"]),
        ("Active", lambda r: _mark_label(r.get("mark"))),
        ("Reason", lambda r: r["reason"]),
        ("Status", lambda r: _status_text(r)),
        ("Assessment date", lambda r: r["assessment_date"]),
        ("Final date", lambda r: (r["finalised_at"] or "")[:10] or None),
        ("Category", lambda r: r["category"]),
        ("Renewal date", lambda r: r["due_date"]),
        ("Assessor", lambda r: r["assessor"]),
        ("Contributor", lambda r: r["contributor"]),
        ("Renews from", lambda r: (r["renews"] or {}).get("ref_no")),
    ],
)


def write_workbook(
    title: str, filter_text: str, columns: list, rows: list[dict]
) -> tuple[bytes, int]:
    book = Workbook()
    sheet = book.active
    sheet.title = title[:31]
    sheet.append([f"SCCA {title}"])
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
        # Text that starts like a formula stays text (formula injection).
        append_safe(sheet, [value(row) for _, value in columns])
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    for index, (name, _) in enumerate(columns, start=1):
        width = max(
            [len(name)]
            + [len(str(sheet.cell(r, index).value or "")) for r in range(header, sheet.max_row + 1)]
        )
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = min(width + 2, 48)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue(), len(rows)


def export(view: str, filters: Filters, rows: list[dict] | None = None) -> tuple[bytes, int]:
    title, columns = APPLICATION_SCCAS if view == "application_sccas" else EXPORTS[view]
    if rows is None:
        rows = {"register": register, "renewals": renewals, "bottlenecks": bottlenecks}[view](
            filters
        )
    return write_workbook(title, filters.describe(), columns, rows)
