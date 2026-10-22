"""RA Monitoring and the Approval lists, for RA (head office) and RA Branch alike.

Monitoring works per location: its latest **approved** RA (the one in force), when that RA is
due for renewal, and the RA being worked on now (a draft or one in sign-off). Approval works
per assessment in sign-off: whose step it is and how long it has waited (working days, WIB).

Everyone with `ra.access` sees every RA, as on the rest of the module; the lists are read-only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ...extensions import db
from ...models import RaAssessment, RaLocation, RaSignoffEvent, User
from ...models.ra import KIND_SIGNOFF_ROLES, LEVELS
from ..common import add_years
from ..scca.workdays import local_today, now_utc, working_days_between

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


def location_rows(filters: Filters, today: date | None = None) -> list[LocationRow]:
    """Every active location of the kind with its RA in force and the RA being worked on."""
    today = today or local_today()
    query = db.select(RaLocation).where(
        RaLocation.kind == filters.kind, RaLocation.is_active.is_(True)
    )
    if filters.q:
        term = f"%{filters.q}%"
        query = query.where(
            RaLocation.name.ilike(term)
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
    return not (filters.state == "none" and row.approved is not None)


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
    approvals = [
        event.created_at
        for event in assessment.signoff_events
        if event.action == "approved" and assessment.submitted_at
        and event.created_at >= assessment.submitted_at
    ]  # fmt: skip
    since = max(approvals) if approvals else assessment.submitted_at
    order = KIND_SIGNOFF_ROLES[assessment.formula_version.kind]
    later = list(order[order.index(role) + 1 :]) if role in order else []
    return SignoffRow(
        assessment=assessment,
        role=role,
        signer=current.signer if current else None,
        waiting_since=since,
        working_days_waiting=working_days_between(since, now),
        working_days_in_signoff=working_days_between(assessment.submitted_at, now),
        later_roles=later,
    )


def _in_signoff(kind: str, q: str | None = None):
    query = (
        db.select(RaAssessment)
        .join(RaAssessment.location)
        .where(RaLocation.kind == kind, RaAssessment.status == "in_signoff")
    )
    if q:
        term = f"%{q}%"
        query = query.where(RaLocation.name.ilike(term) | RaAssessment.ref_no.ilike(term))
    return list(db.session.scalars(query))


def bottlenecks(kind: str, q: str | None = None, role: str | None = None) -> list[SignoffRow]:
    """Every RA in sign-off, the longest-waiting step first."""
    now = now_utc()
    rows = [_signoff_row(assessment, now) for assessment in _in_signoff(kind, q)]
    if role:
        rows = [row for row in rows if row.role == role]
    rows.sort(key=lambda row: (-row.working_days_waiting, row.assessment.id))
    return rows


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


HISTORY_ACTIONS = ("approved", "returned", "submitted")


def history(kind: str, user: User, action: str | None = None) -> list[RaSignoffEvent]:
    """The user's own sign-off actions, newest first."""
    query = (
        db.select(RaSignoffEvent)
        .join(RaAssessment, RaAssessment.id == RaSignoffEvent.assessment_id)
        .join(RaLocation, RaLocation.id == RaAssessment.location_id)
        .where(RaLocation.kind == kind, RaSignoffEvent.user_id == user.id)
        .order_by(RaSignoffEvent.created_at.desc(), RaSignoffEvent.id.desc())
    )
    if action in HISTORY_ACTIONS:
        query = query.where(RaSignoffEvent.action == action)
    return list(db.session.scalars(query))


def regions(kind: str) -> list[str]:
    return list(
        db.session.scalars(
            db.select(RaLocation.region)
            .where(RaLocation.kind == kind, RaLocation.region.is_not(None))
            .distinct()
            .order_by(RaLocation.region)
        )
    )
