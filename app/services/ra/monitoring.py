"""RA Monitoring and the Approval lists, for RA (head office) and RA Branch alike.

Monitoring works per location: its latest **approved** RA (the one in force), when that RA is
due for renewal, and the RA being worked on now (a draft or one in sign-off). Approval works
per assessment in sign-off: whose step it is and how long it has waited (working days, WIB).

Everyone with `ra.access` sees every RA, as on the rest of the module; the lists are read-only.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ...extensions import db
from ...models import RaAssessment, RaLocation, RaSettings, RaSignoffEvent, User
from ...models.ra import KIND_SIGNOFF_ROLES, LEVELS, REASONS
from ..common import add_years
from ..scca.workdays import local_today, now_utc, working_days_between
from .formula import active_version
from .texts import role_title

RENEWAL_WINDOW_DAYS = 90
SOON_DAYS = 30
OPEN_STATUSES = ("draft", "in_signoff")


@dataclass(frozen=True)
class Filters:
    kind: str
    q: str | None = None
    region: str | None = None
    level: str | None = None  # highest residual of the RA in force, or "none" (not rated)
    state: str | None = None  # approved | draft | in_signoff | none (never approved)
    date_from: date | None = None  # assessment date on or after
    date_to: date | None = None  # assessment date on or before
    reason: str | None = None  # of the RA in force or the one being worked on

    def describe(self) -> str:
        """The filters in words, for the top of an Excel export."""
        parts = []
        if self.date_from or self.date_to:
            parts.append(f"Assessment date {self.date_from or '…'} to {self.date_to or '…'}")
        if self.region:
            parts.append(f"Region {self.region}")
        if self.level:
            parts.append(f"Level {self.level}")
        if self.state:
            parts.append(f"Status {self.state}")
        if self.reason:
            parts.append(f"Reason {REASONS.get(self.reason, self.reason)}")
        if self.q:
            parts.append(f'Search "{self.q}"')
        return "; ".join(parts) or "No filters"


@dataclass
class LocationRow:
    location: RaLocation
    approved: RaAssessment | None
    open: RaAssessment | None
    count: int
    renewal_date: date | None = None
    days_left: int | None = None
    bucket: str | None = None  # overdue | due_30 | due_90 | later


@dataclass
class SignoffRow:
    assessment: RaAssessment
    role: str
    signer: User | None
    waiting_since: datetime | None
    working_days_waiting: int
    working_days_in_signoff: int
    later_roles: list[str] = field(default_factory=list)
    # Escalation tracking
    reminders_sent: int = 0
    escalated_at: datetime | None = None
    level: str = "ok"  # ok | reminder | escalated


@dataclass
class RaStepAverage:
    step: str
    step_title: str | None
    approvals: int
    average_working_days: float | None


def renewal_date(assessment: RaAssessment) -> date | None:
    if assessment.due_date:
        return assessment.due_date
    return add_years(assessment.assessment_date, 1) if assessment.assessment_date else None


def _bucket(days_left: int) -> str:
    if days_left < 0:
        return "overdue"
    if days_left <= SOON_DAYS:
        return "due_30"
    if days_left <= RENEWAL_WINDOW_DAYS:
        return "due_90"
    return "later"


def _newest_first(rows):
    return sorted(rows, key=lambda row: (row.period_year, row.id), reverse=True)


def _matches_period(assessment: RaAssessment | None, filters: Filters) -> bool:
    """Check if an assessment matches the period filters (date_from, date_to)."""
    if assessment is None:
        return True
    assessment_date = assessment.assessment_date
    if assessment_date is None:
        return True
    if filters.date_from and assessment_date < filters.date_from:
        return False
    if filters.date_to and assessment_date > filters.date_to:
        return False
    return True


def _matches(row: LocationRow, filters: Filters) -> bool:
    if filters.level:
        level = row.approved.highest_residual_level if row.approved else None
        if filters.level == "none" and level is not None:
            return False
        if filters.level in LEVELS and level != filters.level:
            return False
    if filters.state == "approved" and row.approved is None:
        return False
    if filters.state in OPEN_STATUSES and (row.open is None or row.open.status != filters.state):
        return False
    if filters.state == "none" and row.approved is not None:
        return False
    if filters.reason and filters.reason not in {
        row.approved.reason if row.approved else None,
        row.open.reason if row.open else None,
    }:
        return False
    # Period matching: check both approved and open assessments
    if not _matches_period(row.approved, filters):
        return False
    if not _matches_period(row.open, filters):
        return False
    return True


def location_rows(filters: Filters, today: date | None = None) -> list[LocationRow]:
    """Every active location of the kind with its RA in force and the RA being worked on."""
    today = today or local_today()
    query = db.select(RaLocation).where(
        RaLocation.kind == filters.kind,
        RaLocation.is_active.is_(True),
        RaLocation.deleted_at.is_(None),
    )
    if filters.q:
        term = f"%{filters.q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaLocation.region.ilike(term)
            | RaLocation.address.ilike(term)
        )
    if filters.region:
        query = query.where(RaLocation.region == filters.region)
    rows = []
    for location in db.session.scalars(query.order_by(RaLocation.name)):
        assessments = _newest_first(location.assessments)
        approved = next((row for row in assessments if row.status == "approved"), None)
        open_ = next((row for row in assessments if row.status in OPEN_STATUSES), None)
        row = LocationRow(location, approved, open_, len(assessments))
        if approved is not None:
            row.renewal_date = renewal_date(approved)
            if row.renewal_date is not None:
                row.days_left = (row.renewal_date - today).days
                row.bucket = _bucket(row.days_left)
        rows.append(row)
    return [row for row in rows if _matches(row, filters)]


def overview(filters: Filters, today: date | None = None) -> dict:
    today = today or local_today()
    rows = location_rows(filters, today)
    ids = [row.location.id for row in rows]
    statuses = dict.fromkeys(OPEN_STATUSES, 0)
    if ids:
        counts = db.session.execute(
            db.select(RaAssessment.status, db.func.count())
            .where(RaAssessment.location_id.in_(ids), RaAssessment.status.in_(OPEN_STATUSES))
            .group_by(RaAssessment.status)
        )
        statuses.update(dict(counts.all()))
    by_level = {level: 0 for level in (*reversed(LEVELS), "none")}
    for row in rows:
        if row.approved is not None:
            by_level[row.approved.highest_residual_level or "none"] += 1
    stuck = bottlenecks(
        filters.kind, filters.q, date_from=filters.date_from, date_to=filters.date_to
    )
    return {
        "cards": {
            "locations": len(rows),
            "assessed": sum(1 for row in rows if row.approved is not None),
            "not_assessed": sum(1 for row in rows if row.approved is None),
            "drafts": statuses["draft"],
            "in_signoff": statuses["in_signoff"],
            "overdue_renewals": sum(1 for row in rows if row.bucket == "overdue"),
            "due_in_90_days": sum(1 for row in rows if row.bucket in ("due_30", "due_90")),
            "high_residual": by_level["High"],
            "stuck_approvals": sum(1 for row in stuck if row.level == "escalated"),
        },
        "by_level": [{"level": level, "locations": count} for level, count in by_level.items()],
        "approved_per_month": _approved_per_month(ids, today),
    }


def _approved_per_month(location_ids: list[int], today: date) -> list[dict]:
    """The last 12 months, oldest first, with the RAs approved in each."""
    months = []
    year, month = today.year, today.month
    for _ in range(12):
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    months.reverse()
    counts = dict.fromkeys(months, 0)
    if location_ids:
        start = datetime(int(months[0][:4]), int(months[0][5:]), 1) - timedelta(hours=7)
        for (approved_at,) in db.session.execute(
            db.select(RaAssessment.approved_at).where(
                RaAssessment.location_id.in_(location_ids),
                RaAssessment.status == "approved",
                RaAssessment.approved_at >= start,
            )
        ):
            key = (approved_at + timedelta(hours=7)).strftime("%Y-%m")
            if key in counts:
                counts[key] += 1
    return [{"month": key, "assessments": value} for key, value in counts.items()]


def renewals(filters: Filters, today: date | None = None) -> tuple[list[LocationRow], dict]:
    """Locations whose RA in force is overdue or due within 90 days, soonest first."""
    today = today or local_today()
    rows = [
        row
        for row in location_rows(filters, today)
        if row.bucket in ("overdue", "due_30", "due_90")
    ]
    rows.sort(key=lambda row: (row.renewal_date, row.location.name))
    counts = {bucket: sum(1 for row in rows if row.bucket == bucket) for bucket in
              ("overdue", "due_30", "due_90")}  # fmt: skip
    return rows, counts


def _signoff_row(assessment: RaAssessment, now: datetime) -> SignoffRow:
    role = assessment.current_signoff_role
    current = next((row for row in assessment.signoffs if row.role == role), None)
    # The step waits since the last approval, or since its signer was changed.
    starts = [
        event.created_at
        for event in assessment.signoff_events
        if event.action in ("approved", "reassigned") and assessment.submitted_at
        and event.created_at >= assessment.submitted_at
    ]  # fmt: skip
    since = max(starts) if starts else assessment.submitted_at
    order = KIND_SIGNOFF_ROLES[assessment.formula_version.kind]
    later = list(order[order.index(role) + 1 :]) if role in order else []

    working_days_waiting = working_days_between(since, now)
    working_days_in_signoff = working_days_between(assessment.submitted_at, now)

    # Determine escalation level
    settings = db.session.scalars(db.select(RaSettings)).first()
    remind_after = settings.reminder_after_days if settings else 3
    escalate_after = settings.escalate_after_days if settings else 7
    reminders_sent = current.reminders_sent if current else 0
    escalated_at = current.escalated_at if current else None

    if working_days_waiting >= escalate_after:
        level = "escalated"
    elif working_days_waiting >= remind_after:
        level = "reminder"
    else:
        level = "ok"

    return SignoffRow(
        assessment=assessment,
        role=role,
        signer=current.signer if current else None,
        waiting_since=since,
        working_days_waiting=working_days_waiting,
        working_days_in_signoff=working_days_in_signoff,
        later_roles=later,
        reminders_sent=reminders_sent,
        escalated_at=escalated_at,
        level=level,
    )


def _in_signoff(
    kind: str, q: str | None = None, date_from: date | None = None, date_to: date | None = None
):
    query = (
        db.select(RaAssessment)
        .join(RaAssessment.location)
        .where(RaLocation.kind == kind, RaAssessment.status == "in_signoff")
    )
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaAssessment.ref_no.ilike(term)
        )
    if date_from:
        query = query.where(RaAssessment.assessment_date >= date_from)
    if date_to:
        query = query.where(RaAssessment.assessment_date <= date_to)
    return list(db.session.scalars(query))


def bottlenecks(
    kind: str,
    q: str | None = None,
    role: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    now: datetime | None = None,
) -> list[SignoffRow]:
    """Every RA in sign-off (with an assessment date in the period, if one is given), the
    longest-waiting step first."""
    now = now or now_utc()
    in_signoff = _in_signoff(kind, q, date_from, date_to)
    rows = [_signoff_row(assessment, now) for assessment in in_signoff]
    if role:
        rows = [row for row in rows if row.role == role]
    rows.sort(key=lambda row: (-row.working_days_waiting, row.assessment.id))
    return rows


def step_averages(filters: Filters, now: datetime | None = None) -> list[RaStepAverage]:
    """Average working days each sign-off step took, over the approvals in the period."""
    now = now or now_utc()
    start = (
        datetime.combine(filters.date_from, datetime.min.time())
        if filters.date_from
        else now - timedelta(days=365)
    )
    end = datetime.combine(filters.date_to, datetime.max.time()) if filters.date_to else now

    # Get allowed assessment IDs based on other filters
    location_ids = [row.location.id for row in location_rows(filters, local_today(now))]
    allowed = set()
    if location_ids:
        query = db.select(RaAssessment.id).where(RaAssessment.location_id.in_(location_ids))
        if filters.date_from:
            query = query.where(RaAssessment.assessment_date >= filters.date_from)
        if filters.date_to:
            query = query.where(RaAssessment.assessment_date <= filters.date_to)
        allowed = {row for (row,) in db.session.execute(query)}

    events = db.session.execute(
        db.select(
            RaSignoffEvent.assessment_id,
            RaSignoffEvent.action,
            RaSignoffEvent.role,
            RaSignoffEvent.created_at,
        ).order_by(RaSignoffEvent.assessment_id, RaSignoffEvent.id)
    ).all()

    durations: dict[str, list[int]] = defaultdict(list)
    started: dict[int, datetime] = {}
    for assessment_id, action, role, at in events:
        if action in {"submitted", "reassigned"}:
            started[assessment_id] = at
        elif action in {"approved", "approved_on_behalf"} and assessment_id in started:
            if assessment_id in allowed and start <= at <= end and role:
                durations[role].append(working_days_between(started[assessment_id], at))
            started[assessment_id] = at
        elif action in {"returned", "recalled"}:
            started.pop(assessment_id, None)

    order = KIND_SIGNOFF_ROLES[filters.kind]
    version = active_version(filters.kind)
    return [
        RaStepAverage(
            step=role,
            step_title=role_title(version, role) if version else role,
            approvals=len(durations[role]),
            average_working_days=(
                round(sum(durations[role]) / len(durations[role]), 1) if durations[role] else None
            ),
        )
        for role in order
    ]


def inbox(kind: str, user: User) -> list[SignoffRow]:
    """RAs whose current step is the user's, the longest-waiting first."""
    return [row for row in bottlenecks(kind) if row.signer is not None and row.signer.id == user.id]


def upcoming(kind: str, user: User) -> list[SignoffRow]:
    """RAs in sign-off where the user signs a later step."""
    rows = []
    for row in bottlenecks(kind):
        mine = {
            item.role
            for item in row.assessment.signoffs
            if item.signer_id == user.id and item.role in row.later_roles
        }
        if mine:
            rows.append(row)
    return rows


# My history filters: the user's own actions, plus approvals given on their behalf and steps
# taken from them (signer changed).
HISTORY_ACTIONS = ("approved", "returned", "submitted", "reassigned", "on_behalf")


def history(
    kind: str, user: User, action: str | None = None, q: str | None = None
) -> list[RaSignoffEvent]:
    """The user's own sign-off actions and those taken for them by BCM (an approval on their
    behalf, their step given to someone else), newest first. `action`: one of HISTORY_ACTIONS;
    "on_behalf" is an approval given for the user."""
    mine = RaSignoffEvent.user_id == user.id
    for_me = RaSignoffEvent.for_user_id == user.id
    query = (
        db.select(RaSignoffEvent)
        .join(RaAssessment, RaAssessment.id == RaSignoffEvent.assessment_id)
        .join(RaLocation, RaLocation.id == RaAssessment.location_id)
        .where(RaLocation.kind == kind, db.or_(mine, for_me))
        .order_by(RaSignoffEvent.created_at.desc(), RaSignoffEvent.id.desc())
    )
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaAssessment.ref_no.ilike(term)
        )
    if action == "on_behalf":
        query = query.where(RaSignoffEvent.action == "approved", for_me)
    elif action == "approved":
        query = query.where(RaSignoffEvent.action == "approved", mine)
    elif action in HISTORY_ACTIONS:
        query = query.where(RaSignoffEvent.action == action)
    return list(db.session.scalars(query))


def regions(kind: str) -> list[str]:
    return list(
        db.session.scalars(
            db.select(RaLocation.region)
            .where(
                RaLocation.kind == kind,
                RaLocation.region.is_not(None),
                RaLocation.deleted_at.is_(None),
            )
            .distinct()
            .order_by(RaLocation.region)
        )
    )


# The newest RAs of a building in the List tab's RAs popover (SCCA's REGISTER_HISTORY).
REGISTER_HISTORY = 10


# --- Excel Export -----------------------------------------------------------------------

EXPORTS = {
    "register": (
        "List",
        [
            ("Building ID", lambda r: r["location"]["code"]),
            ("Building", lambda r: r["location"]["name"]),
            ("Region", lambda r: r["location"]["region"]),
            (
                "Highest residual",
                lambda r: (r["approved"] or {}).get("highest_residual_level"),
            ),
            ("Last final RA", lambda r: (r["approved"] or {}).get("ref_no")),
            ("Final on", lambda r: ((r["approved"] or {}).get("approved_at") or "")[:10] or None),
            ("Renewal date", lambda r: r["renewal_date"]),
            ("Open RA", lambda r: (r["open"] or {}).get("ref_no")),
            ("Open status", lambda r: (r["open"] or {}).get("status")),
            ("LIC", lambda r: r["lic_name"]),
            ("RAs", lambda r: r["assessment_count"]),
        ],
    ),
    "renewals": (
        "Renewals due",
        [
            ("Building ID", lambda r: r["location"]["code"]),
            ("Building", lambda r: r["location"]["name"]),
            ("Region", lambda r: r["location"]["region"]),
            ("Period Year", lambda r: r["approved"]["period_year"]),
            ("Assessment Date", lambda r: r["approved"]["assessment_date"]),
            ("Renewal Date", lambda r: r["renewal_date"]),
            ("Days Left", lambda r: r["days_left"]),
            ("Bucket", lambda r: r["bucket"]),
            ("Highest Residual", lambda r: r["approved"]["highest_residual_level"]),
            ("LIC", lambda r: r["lic_name"]),
        ],
    ),
    "bottlenecks": (
        "Approval",
        [
            ("Ref. no.", lambda r: r["ref_no"]),
            ("Building ID", lambda r: r["location"]["code"]),
            ("Building", lambda r: r["location"]["name"]),
            ("Region", lambda r: r["location"]["region"]),
            ("Current step", lambda r: r.get("step_title") or r["step"]),
            ("Signer", lambda r: r["signer"]["display_name"] if r.get("signer") else None),
            (
                "Waiting since",
                lambda r: (r["waiting_since"] or "")[:10] if r.get("waiting_since") else None,
            ),
            ("Working days waiting", lambda r: r["working_days_waiting"]),
            ("Working days in sign-off", lambda r: r["working_days_in_signoff"]),
            ("Reminders sent", lambda r: r["reminders_sent"]),
            (
                "Escalated on",
                lambda r: (r["escalated_at"] or "")[:10] if r.get("escalated_at") else None,
            ),
            ("Level", lambda r: r["level"]),
        ],
    ),
}


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    return value.isoformat()


def _assessment_ref(assessment: RaAssessment | None) -> dict | None:
    """An assessment as the List tab shows it (like SCCA's _sca_ref): the last final RA, the
    open one with its step, and each RA in the RAs popover."""
    if assessment is None:
        return None
    role = assessment.current_signoff_role
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "period_year": assessment.period_year,
        "status": assessment.status,
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
        "current_signoff_role": role,
        "current_step_title": role_title(assessment.formula_version, role) if role else None,
        "assessment_date": _iso(assessment.assessment_date),
        "highest_residual_level": assessment.highest_residual_level,
        "approved_at": _iso(assessment.approved_at),
    }


def _location_serialized(row: LocationRow) -> dict:
    # The newest 10 assessments of the building, for the RAs popover (SCCA's REGISTER_HISTORY).
    history = [_assessment_ref(a) for a in row.location.assessments[:REGISTER_HISTORY]]
    return {
        "location": {
            "id": row.location.id,
            "code": row.location.code,
            "kind": row.location.kind,
            "name": row.location.name,
            "region": row.location.region,
        },
        "approved": _assessment_ref(row.approved),
        "open": _assessment_ref(row.open),
        "assessment_count": row.count,
        "renewal_date": _iso(row.renewal_date),
        "days_left": row.days_left,
        "bucket": row.bucket,
        "lic_name": (row.approved or row.open).lic_name if (row.approved or row.open) else None,
        "history": history,
    }


def _signoff_serialized(row: SignoffRow) -> dict:
    assessment = row.assessment
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "period_year": assessment.period_year,
        "assessment_date": _iso(assessment.assessment_date),
        "status": assessment.status,
        "current_signoff_role": assessment.current_signoff_role,
        "highest_residual_level": assessment.highest_residual_level,
        "approved_at": _iso(assessment.approved_at),
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
        "location": {
            "id": assessment.location.id,
            "code": assessment.location.code,
            "kind": assessment.location.kind,
            "name": assessment.location.name,
            "region": assessment.location.region,
        },
        "step": row.role,
        "step_title": role_title(assessment.formula_version, row.role),
        "signer": {
            "id": row.signer.id,
            "display_name": row.signer.display_name,
            "email": row.signer.email,
        }
        if row.signer
        else None,
        "waiting_since": _iso(row.waiting_since),
        "working_days_waiting": row.working_days_waiting,
        "working_days_in_signoff": row.working_days_in_signoff,
        "submitted_at": _iso(assessment.submitted_at),
        "submitted_by": assessment.submitted_by.display_name if assessment.submitted_by else None,
        "reminders_sent": row.reminders_sent,
        "escalated_at": _iso(row.escalated_at),
        "level": row.level,
    }


def export(view: str, filters: Filters) -> tuple[bytes, int]:
    title, columns = EXPORTS[view]
    if view == "register":
        rows = [_location_serialized(row) for row in location_rows(filters)]
    elif view == "renewals":
        rows, _ = renewals(filters)
        rows = [_location_serialized(row) for row in rows]
    elif view == "bottlenecks":
        stuck = bottlenecks(
            filters.kind, filters.q, date_from=filters.date_from, date_to=filters.date_to
        )
        rows = [_signoff_serialized(row) for row in stuck]
    else:
        raise ValueError(f"Unknown export view: {view}")

    book = Workbook()
    sheet = book.active
    sheet.title = title[:31]
    sheet.append([f"RA {title}"])
    sheet["A1"].font = Font(bold=True, size=13)
    sheet.append([f"Filters: {filters.describe()}"])
    sheet.append([f"Exported {local_today().isoformat()} · {len(rows)} rows"])
    sheet.append([])
    sheet.append([name for name, _ in columns])
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        sheet.append([value(row) for _, value in columns])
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
