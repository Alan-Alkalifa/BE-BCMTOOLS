"""RA Monitoring and the Approval lists, for RA (head office) and RA Branch alike.

Monitoring works per location: its latest **approved** RA (the current one), when that RA is
due for renewal, and the RA being worked on now (a draft or one in sign-off). Approval works
per assessment in sign-off: whose step it is and how long it has waited (working days, WIB).

As SCCA's: BCM and management (`ra.monitor`, `ra.manage`, or the RA Branch ones) see every RA
of the side; everyone else sees the locations of the RAs they make, are the LIC or LICOM of or
sign, and those their access scope opens for an Annual review (`Filters.locations`, set by the
API from services/ra/scope.py). Every tab uses that one scope, so the same filters give the
same numbers everywhere. The lists are read-only.

One source of truth for the counts:
- `final_rows` gives the locations with a final RA and each one's renewal window (`band`):
  the Overview's Final and In renewal cards, the Renewals tab's cards, its list and its Excel
  export all come from it (`renewals`).
- Each other Overview card is the number of rows the list it opens shows: the List tab with the
  card's status (`location_rows`), and the Approval tab lists the RAs in approval of those same
  locations (`bottlenecks`).
Windows, in days from today (WIB): overdue before today, due_30 0-30, due_31_60 31-60,
due_61_90 61-90, later after that (`renewal_band`).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import selectinload

from ...extensions import db
from ...models import RaAssessment, RaComment, RaLocation, RaSettings, RaSignoffEvent, User
from ...models.ra import LEVELS, REASONS
from ..common import add_months
from ..sanitize import append_safe
from ..scca.workdays import local_today, now_utc, working_days_between
from . import signoff, texts
from .formula import active_version
from .texts import role_title, team_name

ORG_FIELDS = ("directorate", "sub_directorate", "org_group", "division", "department")
ORG_LABELS = {
    "directorate": "Directorate",
    "sub_directorate": "Sub Directorate",
    "org_group": "Group",
    "division": "Division",
    "department": "Department",
}
RENEWAL_WINDOW_DAYS = 90
SOON_DAYS = 30
OPEN_STATUSES = ("draft", "in_signoff")


def is_returned(assessment: RaAssessment | None) -> bool:
    """A draft that a signer returned for revision: Need revision or In revision."""
    return (
        assessment is not None
        and assessment.status == "draft"
        and assessment.returned_at is not None
    )


REVISION_LABELS = {"need_revision": "Need revision", "in_revision": "In revision"}


def status_label(assessment: RaAssessment | None) -> str | None:
    """The status in words, as every list says it: Draft, Need revision (returned, not accepted
    by the assessor yet), In revision (accepted), In approval, Final."""
    if assessment is None:
        return None
    state = signoff.revision_state(assessment)
    return REVISION_LABELS[state] if state else STATUS_LABELS.get(assessment.status)


@dataclass(frozen=True)
class Filters:
    kind: str
    q: str | None = None
    region: str | None = None
    level: str | None = None  # highest residual of the current RA, or "none" (not rated)
    # approved | draft (every draft) | waiting_submission (a draft never returned) |
    # need_revision | in_revision | in_signoff | escalated (its waiting step is escalated) |
    # none (never approved)
    state: str | None = None
    date_from: date | None = None  # assessment date on or after
    date_to: date | None = None  # assessment date on or before
    reason: str | None = None  # of the current RA or the one being worked on
    ids: tuple[int, ...] | None = None  # only these buildings (the List tab's ticked rows)
    # The Renewals list and export narrowed to one window (a renewal card picked): overdue,
    # due_30, due_31_60, due_61_90, or due_90 (31-90, older links).
    window: str | None = None
    # The location's organization (the HR fields of the user master), as SCCA's org filters.
    directorate: str | None = None
    sub_directorate: str | None = None
    org_group: str | None = None
    division: str | None = None
    department: str | None = None
    # What this user may see; None means everything of the side (BCM and management).
    locations: frozenset[int] | None = None
    assessments: frozenset[int] | None = None

    def org(self) -> dict[str, str]:
        return {name: value for name in ORG_FIELDS if (value := getattr(self, name))}

    def describe(self) -> str:
        """The filters in words, for the top of an Excel export."""
        parts = []
        if self.date_from or self.date_to:
            parts.append(f"Assessment date {self.date_from or '…'} to {self.date_to or '…'}")
        if self.region:
            parts.append(f"Region {self.region}")
        for name, value in self.org().items():
            parts.append(f"{ORG_LABELS[name]} {value}")
        if self.level:
            parts.append(f"Level {self.level}")
        if self.state:
            parts.append(f"Status {self.state}")
        if self.reason:
            parts.append(f"Reason {REASONS.get(self.reason, self.reason)}")
        if self.q:
            parts.append(f'Search "{self.q}"')
        if self.ids:
            parts.append(f"{len(self.ids)} selected")
        if self.window in WINDOW_LABELS:
            parts.append(WINDOW_LABELS[self.window])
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

    @property
    def band(self) -> str | None:
        """The renewal cards' finer split, as BIA's: overdue | due_30 | due_31_60 | due_61_90 |
        later. `bucket` keeps due_90 for 31–90 days (access rules and Tasks read it)."""
        return None if self.days_left is None else renewal_band(self.days_left)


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
    # Coming up: the user's later step and how many steps sign before it (the waiting one
    # included), as SCCA's.
    my_step: str | None = None
    steps_before_mine: int | None = None


@dataclass
class RaStepAverage:
    step: str
    step_title: str | None
    # Its short name (who signs it, e.g. "LIC"), for the chart.
    step_short: str | None
    approvals: int
    average_working_days: float | None


def renewal_date(assessment: RaAssessment) -> date | None:
    if assessment.due_date:
        return assessment.due_date
    if assessment.assessment_date is None:
        return None
    months = assessment.formula_version.renewal_months or 12
    return add_months(assessment.assessment_date, months)


def _bucket(days_left: int) -> str:
    if days_left < 0:
        return "overdue"
    if days_left <= SOON_DAYS:
        return "due_30"
    if days_left <= RENEWAL_WINDOW_DAYS:
        return "due_90"
    return "later"


# The renewal cards, as BIA's: 0–30, 31–60 and 61–90 days.
BAND_60_DAYS = 60
BANDS = ("overdue", "due_30", "due_31_60", "due_61_90")
# The cards' words, the same on the Overview and the Renewals tab.
WINDOW_LABELS = {
    "overdue": "Past the renewal date",
    "due_30": "Renewal date within 30 days",
    "due_31_60": "Renewal date in 31 to 60 days",
    "due_61_90": "Renewal date in 61 to 90 days",
    "due_90": "Renewal date in 31 to 90 days",
}


def renewal_band(days_left: int) -> str:
    """Overdue, or due in 0–30, 31–60 or 61–90 days, or later."""
    if days_left < 0:
        return "overdue"
    if days_left <= SOON_DAYS:
        return "due_30"
    if days_left <= BAND_60_DAYS:
        return "due_31_60"
    if days_left <= RENEWAL_WINDOW_DAYS:
        return "due_61_90"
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
    if filters.state in (*OPEN_STATUSES, "escalated") and (
        row.open is None or row.open.status != OPEN_STATE.get(filters.state, filters.state)
    ):
        return False
    # Need revision / In revision: the open RA is a draft a signer returned, not accepted by its
    # assessor yet / accepted. "returned" (older links) is either. A Draft open was never
    # returned.
    if filters.state == "returned" and not is_returned(row.open):
        return False
    if filters.state in REVISION_LABELS and signoff.revision_state(row.open) != filters.state:
        return False
    # Draft is every draft, as SCCA's "Draft: All"; Waiting for submission one never returned.
    if filters.state == "waiting_submission" and (
        row.open is None or row.open.status != "draft" or is_returned(row.open)
    ):
        return False
    if filters.state == "escalated" and not _escalated(row.open):
        return False
    if filters.state == "none" and row.approved is not None:
        return False
    if filters.reason and filters.reason not in {
        row.approved.reason if row.approved else None,
        row.open.reason if row.open else None,
    }:
        return False
    # The period keeps a location when either of its RAs falls in it: the approved one (the
    # period it is registered for) or the one being worked on. A location without an RA
    # stays listed.
    if filters.date_from or filters.date_to:
        dated = [ra for ra in (row.approved, row.open) if ra is not None and ra.assessment_date]
        if dated and not any(_matches_period(assessment, filters) for assessment in dated):
            return False
    return True


# The open RA's status each state needs (Escalated: in approval).
OPEN_STATE = {"escalated": "in_signoff"}


def _escalated(assessment: RaAssessment | None) -> bool:
    """An RA in approval whose waiting step is past the escalation threshold."""
    if assessment is None or assessment.status != "in_signoff":
        return False
    return _signoff_row(assessment, now_utc()).level == "escalated"


def location_rows(filters: Filters, today: date | None = None) -> list[LocationRow]:
    """Every active location of the kind in the user's scope with its current RA and the RA
    being worked on, that matches every filter (the List tab)."""
    return [row for row in _scoped_rows(filters, today) if _matches(row, filters)]


def _scoped_rows(filters: Filters, today: date | None = None) -> list[LocationRow]:
    """The locations of the kind in the user's scope that match the location filters (search,
    region, organization, ticked rows), before the status, level, reason and date filters."""
    today = today or local_today()
    # Batch-load every location's RAs in one query instead of one lazy load per location.
    query = (
        db.select(RaLocation)
        .options(selectinload(RaLocation.assessments))
        .where(
            RaLocation.kind == filters.kind,
            RaLocation.is_active.is_(True),
            RaLocation.deleted_at.is_(None),
        )
    )
    if filters.q:
        term = f"%{filters.q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaLocation.region.ilike(term)
            | RaLocation.area.ilike(term)
            | RaLocation.address.ilike(term)
            # An RA's ref. no., as the Approval tab searched it.
            | RaLocation.assessments.any(RaAssessment.ref_no.ilike(term))
        )
    if filters.region:
        query = query.where(RaLocation.region == filters.region)
    for name, value in filters.org().items():
        query = query.where(getattr(RaLocation, name) == value)
    if filters.ids:
        query = query.where(RaLocation.id.in_(filters.ids))
    if filters.locations is not None:
        query = query.where(RaLocation.id.in_(filters.locations or [0]))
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
    return rows


def final_rows(filters: Filters, today: date | None = None) -> list[LocationRow]:
    """The one source of the renewal numbers: the locations with a final RA for these filters
    and scope, each with its renewal date and window (`band`). A location counts once, for its
    latest final RA, however many it has."""
    return [row for row in location_rows(filters, today) if row.approved is not None]


def overview(filters: Filters, today: date | None = None) -> dict:
    """The Overview's cards and charts. Each card is the number of rows the list it opens
    shows for the same filters: a Draft, In approval or Final card the List tab with the card's
    status, an In renewal card the Renewals tab's window (`renewals`)."""
    today = today or local_today()
    scoped = _scoped_rows(filters, today)
    rows = [row for row in scoped if _matches(row, filters)]
    ids = [row.location.id for row in rows]

    def listed(state: str) -> int:
        """The rows of the List tab with this status, the other filters kept."""
        with_state = replace(filters, state=state)
        return sum(1 for row in scoped if _matches(row, with_state))

    statuses = {state: listed(state) for state in (*STATE_CARDS, "approved")}
    _, windows = renewals(filters, today)
    by_level = {level: 0 for level in (*reversed(LEVELS), "none")}
    for row in rows:
        if row.approved is not None:
            by_level[row.approved.highest_residual_level or "none"] += 1
    return {
        "cards": {
            "locations": len(rows),
            "assessed": statuses["approved"],
            "not_assessed": sum(1 for row in rows if row.approved is None),
            # Drafts being worked on; those a signer returned are Need revision until their
            # assessor accepts the return, then In revision. "returned" is both. "drafts" (an
            # older name) is the drafts never returned, as Waiting for submission.
            "drafts": statuses["waiting_submission"],
            "need_revision": statuses["need_revision"],
            "in_revision": statuses["in_revision"],
            "returned": statuses["need_revision"] + statuses["in_revision"],
            "in_signoff": statuses["in_signoff"],
            "overdue_renewals": windows["overdue"],
            "due_in_90_days": windows["due_30"] + windows["due_90"],
            "high_residual": by_level["High"],
            "stuck_approvals": statuses["escalated"],
            # The overview's groups, as SCCA's: Draft (Need revision, In revision, Waiting for
            # submission: the drafts never returned), In approval (Escalated), In renewal.
            "waiting_submission": statuses["waiting_submission"],
            "escalated": statuses["escalated"],
            **{key: windows[key] for key in (*BANDS, "due_90")},
        },
        "by_level": [{"level": level, "locations": count} for level, count in by_level.items()],
        "approved_per_month": _approved_per_month(ids, today),
    }


# The Overview's status cards (each opens the List tab with that status).
STATE_CARDS = (
    "waiting_submission",
    "need_revision",
    "in_revision",
    "in_signoff",
    "escalated",
)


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
    """The Renewals tab (and the Overview's In renewal cards): the locations with a final RA
    that is overdue or due within 90 days, soonest first, from `final_rows`. The counts are each
    window's rows; the rows are those of `filters.window` when one is picked (its card's count).
    """
    rows = [row for row in final_rows(filters, today) if row.band in BANDS]
    rows.sort(key=lambda row: (row.renewal_date, row.location.name))
    counts = {band: sum(1 for row in rows if row.band == band) for band in BANDS}
    # Older clients: due_90 is 31-90 days (the two bands together).
    counts["due_90"] = counts["due_31_60"] + counts["due_61_90"]
    if filters.window in BANDS:
        rows = [row for row in rows if row.band == filters.window]
    elif filters.window == "due_90":
        rows = [row for row in rows if row.band in ("due_31_60", "due_61_90")]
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
    # Still to sign after the waiting step: every step with a signer that hasn't approved yet.
    approved = {row.role for row in assessment.signoffs if row.approved_at is not None}
    later = [
        code for code in signoff.signing_order(assessment) if code != role and code not in approved
    ]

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


def waiting_step(assessment: RaAssessment, now: datetime | None = None) -> SignoffRow:
    """The step an RA in sign-off waits on: its signer and for how long (Manage's Next step)."""
    return _signoff_row(assessment, now or now_utc())


def _in_signoff(
    kind: str,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    filters: Filters | None = None,
    listed: bool = False,
):
    """The RAs in approval. `listed` (Monitoring's Approval tab and its export): those of the
    List tab's In approval rows (or Escalated ones, with that status) for the same `filters`
    and scope, so the Approval tab and the Overview's In approval cards count the same RAs."""
    query = (
        db.select(RaAssessment)
        .join(RaAssessment.location)
        .where(RaLocation.kind == kind, RaAssessment.status == "in_signoff")
    )
    if listed and filters is not None:
        state = filters.state if filters.state in ("in_signoff", "escalated") else "in_signoff"
        ids = [
            row.open.id
            for row in location_rows(replace(filters, state=state))
            if row.open is not None
        ]
        return list(db.session.scalars(query.where(RaAssessment.id.in_(ids or [0]))))
    if filters is not None:
        for name, value in filters.org().items():
            query = query.where(getattr(RaLocation, name) == value)
        if filters.region:
            query = query.where(RaLocation.region == filters.region)
        if filters.assessments is not None:
            query = query.where(RaAssessment.id.in_(filters.assessments or [0]))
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
    filters: Filters | None = None,
    wait: str | None = None,
    level: str | None = None,
    approver_id: int | None = None,
    reason: str | None = None,
    listed: bool = False,
) -> list[SignoffRow]:
    """Every RA in sign-off (with an assessment date in the period, if one is given), the
    longest-waiting step first. `filters` adds the org filters and the user's scope. The BCM
    board also filters by `wait` (on time, reminder sent, escalated), `level` (the RA's highest
    residual), `approver_id` (who signs the waiting step) and `reason` (the RA's reason for
    assessment), as SCCA's."""
    now = now or now_utc()
    in_signoff = _in_signoff(kind, q, date_from, date_to, filters, listed)
    rows = [_signoff_row(assessment, now) for assessment in in_signoff]
    if role:
        rows = [row for row in rows if row.role == role]
    if wait:
        rows = [row for row in rows if row.level == wait]
    if level:
        rows = [row for row in rows if (row.assessment.highest_residual_level or "none") == level]
    if approver_id:
        rows = [row for row in rows if row.signer is not None and row.signer.id == approver_id]
    if reason:
        rows = [row for row in rows if row.assessment.reason == reason]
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

    version = active_version(filters.kind)
    # The steps of the active version, then any other step that was approved in the period.
    # The building approver (building_pending) only when it approved something in the period.
    order = (
        [step.code for step in texts.steps(version) if step.condition == "always"]
        if version
        else []
    )
    order += [role for role in durations if role not in order]
    return [
        RaStepAverage(
            step=role,
            step_title=role_title(version, role) if version else role,
            step_short=(texts.role_label(version, role)[1] or None) if version else None,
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
    """RAs in sign-off where the user signs a later step, as SCCA's Coming up: each with the
    user's first later step and how many steps sign before it (the waiting one included),
    nearest first."""
    rows = []
    for row in bottlenecks(kind):
        mine = {
            item.role
            for item in row.assessment.signoffs
            if item.signer_id == user.id and item.role in row.later_roles
        }
        if mine:
            first = next(code for code in row.later_roles if code in mine)
            row.my_step = first
            row.steps_before_mine = row.later_roles.index(first) + 1
            rows.append(row)
    rows.sort(key=lambda row: (row.steps_before_mine or 0, -row.working_days_waiting))
    return rows


# My history filters: the user's own actions, plus approvals given on their behalf and steps
# taken from them (signer changed). `action` keeps the older filter's words.
HISTORY_ACTIONS = ("approved", "returned", "submitted", "reassigned", "on_behalf")
# The Decision filter and column, in SCCA's words (the user's view of each event).
HISTORY_KINDS = {
    "approved": "Approved",
    "rejected": "Rejected",
    "approved_on_behalf": "Approved on my behalf",
    "reassigned": "Reassigned away from me",
    "submitted": "Submitted",
    "signer_changed": "Signer changed",
    "accepted": "Accepted the revision",
    "reopened": "Reopened",
    "comment": "Comment",
}
# "comment" is the filter's My comments: the review comments the user wrote.
DECISIONS = (
    "approved",
    "rejected",
    "reopened",
    "approved_on_behalf",
    "reassigned",
    "submitted",
    "comment",
)


def history_kind(event: RaSignoffEvent, user: User | None) -> str:
    """The event as My history names it for `user`: an approval given for them is Approved on
    my behalf, a step taken from them Reassigned away from me, a return Rejected (Reopened for
    a final RA BCM sent back), a review comment Comment."""
    mine = user is not None and event.user_id == user.id
    for_me = user is not None and event.for_user_id == user.id
    if event.action == "approved":
        return "approved_on_behalf" if for_me and not mine else "approved"
    if event.action == "returned":
        return "reopened" if texts.is_reopen(event) else "rejected"
    if event.action == "reassigned":
        return "reassigned" if for_me and not mine else "signer_changed"
    return event.action


@dataclass
class CommentEntry:
    """A review comment the user wrote, as one My history row (the attributes of a sign-off
    event the rows and the export read): Decision Comment, the step it was written as, the
    comment as the note."""

    comment_row: RaComment
    action: str = "comment"
    on_behalf: bool = False
    for_user = None
    for_user_id = None
    to_user = None
    attachment = None

    @property
    def id(self) -> int:
        return self.comment_row.id

    @property
    def role(self) -> str | None:
        return self.comment_row.author_role

    @property
    def tab(self) -> str:
        return self.comment_row.tab

    @property
    def user(self):
        return self.comment_row.author

    @property
    def user_id(self) -> int | None:
        return self.comment_row.author_id

    @property
    def comment(self) -> str:
        return self.comment_row.body

    @property
    def created_at(self) -> datetime:
        return self.comment_row.created_at

    @property
    def assessment(self) -> RaAssessment:
        return self.comment_row.assessment


def history_by(event: RaSignoffEvent, user: User | None) -> str | None:
    """Who acted, when it wasn't the user (BCM approving or reassigning for them)."""
    if event.user is None or (user is not None and event.user_id == user.id):
        return None
    return event.user.display_name


def history(
    kind: str,
    user: User,
    action: str | None = None,
    q: str | None = None,
    *,
    decision: str | None = None,
    step: str | None = None,
    level: str | None = None,
    reason: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list:
    """The user's own sign-off actions and those taken for them by BCM (an approval on their
    behalf, their step given to someone else), newest first. Filters, as SCCA's: `decision` (one
    of DECISIONS, see history_kind), the step, the RA's highest residual (`level`, "none" when
    not rated) and reason, and the day it happened (WIB). `action`, the older filter: one of
    HISTORY_ACTIONS; "on_behalf" is an approval given for the user."""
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
    if step:
        query = query.where(RaSignoffEvent.role == step)
    if level == "none":
        query = query.where(RaAssessment.highest_residual_level.is_(None))
    elif level:
        query = query.where(RaAssessment.highest_residual_level == level)
    if reason:
        query = query.where(RaAssessment.reason == reason)
    events: list = list(db.session.scalars(query))
    # My comments: the review comments the user wrote, with the same filters (not with the
    # older `action` filter, which names sign-off actions only).
    if not action and decision in (None, "comment"):
        events += _my_comments(kind, user, q=q, step=step, level=level, reason=reason)
        events.sort(key=lambda event: (event.created_at, event.id), reverse=True)
    if decision:
        events = [event for event in events if history_kind(event, user) == decision]
    if date_from or date_to:
        events = [event for event in events if _on_day(event, date_from, date_to)]
    return events


def _my_comments(
    kind: str,
    user: User,
    *,
    q: str | None,
    step: str | None,
    level: str | None,
    reason: str | None,
) -> list[CommentEntry]:
    query = (
        db.select(RaComment)
        .join(RaAssessment, RaAssessment.id == RaComment.assessment_id)
        .join(RaLocation, RaLocation.id == RaAssessment.location_id)
        .where(RaLocation.kind == kind, RaComment.author_id == user.id)
    )
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaAssessment.ref_no.ilike(term)
        )
    if step:
        query = query.where(RaComment.author_role == step)
    if level == "none":
        query = query.where(RaAssessment.highest_residual_level.is_(None))
    elif level:
        query = query.where(RaAssessment.highest_residual_level == level)
    if reason:
        query = query.where(RaAssessment.reason == reason)
    return [CommentEntry(row) for row in db.session.scalars(query)]


def _on_day(event: RaSignoffEvent, date_from: date | None, date_to: date | None) -> bool:
    """The event happened (WIB) between the two days, either end open."""
    day = _wib_date(event.created_at)
    if day is None:
        return False
    return (date_from is None or day >= date_from) and (date_to is None or day <= date_to)


def org_values(filters: Filters) -> dict[str, list[str]]:
    """The organization values of the locations in scope, for the filters (as SCCA's)."""
    from dataclasses import replace

    unfiltered = replace(filters, **dict.fromkeys(ORG_FIELDS), ids=None)
    rows = location_rows(unfiltered)

    def values(name: str) -> list[str]:
        return sorted({value for row in rows if (value := getattr(row.location, name))})

    return {
        "directorates": values("directorate"),
        "sub_directorates": values("sub_directorate"),
        "groups": values("org_group"),
        "divisions": values("division"),
        "departments": values("department"),
    }


def location_history(filters: Filters, location_id: int) -> list[RaAssessment]:
    """List > RA(s): every RA of one location, newest first, within the user's scope (as SCCA's
    Register > SCCA(s)). The latest final is *current*; the final RAs before it *replaced*."""
    location = db.session.get(RaLocation, location_id)
    if location is None or location.kind != filters.kind or location.deleted_at is not None:
        return []
    if filters.locations is not None and location.id not in filters.locations:
        return []
    return _newest_first(location.assessments)


def history_mark(assessment: RaAssessment, rows: list[RaAssessment]) -> str | None:
    current = next((row for row in rows if row.status == "approved"), None)
    if current is not None and assessment.id == current.id:
        return "current"
    return "replaced" if assessment.status == "approved" else None


def licom(assessment: RaAssessment | None) -> str | None:
    if assessment is None:
        return None
    if assessment.licom_user is not None:
        return assessment.licom_user.display_name
    return assessment.licom_name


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

# As SCCA says them; the RA's own page and every list use the same words.
STATUS_LABELS = {"draft": "Draft", "in_signoff": "In approval", "approved": "Final"}
BUCKET_LABELS = {"overdue": "Overdue", "due_30": "Due in 30 days", "due_90": "Due in 90 days",
                 "later": "Later"}  # fmt: skip
WAIT_LABELS = {"ok": "On time", "reminder": "Reminder sent", "escalated": "Escalated"}
MODULE_TITLES = {"head_office": "RA HO", "branch": "RA Branch"}
DATE_FORMAT = "d mmm yyyy"
WIB = timedelta(hours=7)


def _wib_date(value: datetime | None) -> date | None:
    """A UTC timestamp as its date in WIB, for an Excel date cell."""
    return (value + WIB).date() if value else None


def assessor(assessment: RaAssessment | None) -> str | None:
    """Who made the RA (its creator), as SCCA's Assessor."""
    if assessment is None or assessment.created_by is None:
        return None
    return assessment.created_by.display_name


def assessor_id(assessment: RaAssessment | None) -> int | None:
    """The assessor's user id, for pickers that leave them out (the LICOM is never the assessor)."""
    return assessment.created_by_id if assessment is not None else None


def _register_rows(rows: list[LocationRow]) -> list[dict]:
    """The List export: one row per RA of each building, newest first (every RA of a building
    with several), and one row for a building without any."""
    out = []
    for row in rows:
        assessments = _newest_first(row.location.assessments) or [None]
        for assessment in assessments:
            out.append({"location": row.location, "assessment": assessment})
    return out


def _step(assessment: RaAssessment | None) -> str | None:
    if assessment is None or assessment.status != "in_signoff":
        return None
    role = assessment.current_signoff_role
    return role_title(assessment.formula_version, role) if role else None


def _register_columns(kind: str) -> list[tuple[str, object, bool]]:
    """(header, value of a row, is a date)."""

    def ra(field):
        return lambda r: getattr(r["assessment"], field) if r["assessment"] else None

    columns = [
        ("Building ID", lambda r: r["location"].code, False),
        ("Building", lambda r: r["location"].name, False),
        ("Region", lambda r: r["location"].region, False),
    ]
    if kind == "branch":
        columns.append(("Area", lambda r: r["location"].area, False))
    columns += _org_columns(lambda r: r["location"])
    columns += [
        ("RA", ra("ref_no"), False),
        ("Period", ra("period_year"), False),
        ("Reason", lambda r: REASONS.get(r["assessment"].reason) if r["assessment"] else None,
         False),
        ("Assessment date", ra("assessment_date"), True),
        ("Status", lambda r: status_label(r["assessment"]), False),
        ("Waiting for", lambda r: _step(r["assessment"]), False),
        ("Highest residual", ra("highest_residual_level"), False),
        ("Final on", lambda r: _wib_date(r["assessment"].approved_at)
         if r["assessment"] else None, True),
        ("Renewal date", lambda r: renewal_date(r["assessment"]) if r["assessment"] else None,
         True),
        ("Assessor", lambda r: assessor(r["assessment"]), False),
        (team_name(kind, "licom"), lambda r: licom(r["assessment"]), False),
    ]  # fmt: skip
    return columns


def _org_columns(location_of) -> list[tuple[str, object, bool]]:
    return [
        (ORG_LABELS[name], lambda r, name=name: getattr(location_of(r), name), False)
        for name in ORG_FIELDS
    ]


def _renewal_columns(kind: str) -> list[tuple[str, object, bool]]:
    return [
        ("Building ID", lambda r: r.location.code, False),
        ("Building", lambda r: r.location.name, False),
        ("Region", lambda r: r.location.region, False),
        *_org_columns(lambda r: r.location),
        ("Last final RA", lambda r: r.approved.ref_no, False),
        ("Period", lambda r: r.approved.period_year, False),
        ("Assessment date", lambda r: r.approved.assessment_date, True),
        ("Renewal date", lambda r: r.renewal_date, True),
        ("Days left", lambda r: r.days_left, False),
        # The renewal window, in the cards' words.
        ("Due", lambda r: WINDOW_LABELS.get(r.band or "", r.band), False),
        ("Highest residual", lambda r: r.approved.highest_residual_level, False),
        ("Open RA", lambda r: r.open.ref_no if r.open else None, False),
        ("Open status", lambda r: status_label(r.open), False),
        ("Assessor", lambda r: assessor(r.approved), False),
        (team_name(kind, "licom"), lambda r: licom(r.approved), False),
    ]


def _history_columns(kind: str) -> list[tuple[str, object, bool]]:
    return [
        ("RA", lambda r: r["assessment"].ref_no, False),
        ("Period", lambda r: r["assessment"].period_year, False),
        ("Reason", lambda r: REASONS.get(r["assessment"].reason), False),
        ("Assessment date", lambda r: r["assessment"].assessment_date, True),
        ("Status", lambda r: status_label(r["assessment"]), False),
        ("Highest residual", lambda r: r["assessment"].highest_residual_level, False),
        ("Final on", lambda r: _wib_date(r["assessment"].approved_at), True),
        ("Assessor", lambda r: assessor(r["assessment"]), False),
        (team_name(kind, "licom"), lambda r: licom(r["assessment"]), False),
        ("Current", lambda r: {"current": "Current", "replaced": "Replaced"}.get(r["mark"]), False),
    ]


def _approval_columns(kind: str) -> list[tuple[str, object, bool]]:
    return [
        ("RA", lambda r: r.assessment.ref_no, False),
        ("Building ID", lambda r: r.assessment.location.code, False),
        ("Building", lambda r: r.assessment.location.name, False),
        ("Region", lambda r: r.assessment.location.region, False),
        ("Waiting for", lambda r: role_title(r.assessment.formula_version, r.role), False),
        ("Signer", lambda r: r.signer.display_name if r.signer else None, False),
        ("Waiting since", lambda r: _wib_date(r.waiting_since), True),
        ("Working days waiting", lambda r: r.working_days_waiting, False),
        ("Working days in approval", lambda r: r.working_days_in_signoff, False),
        ("Reminders sent", lambda r: r.reminders_sent, False),
        ("Escalated on", lambda r: _wib_date(r.escalated_at), True),
        ("Level", lambda r: WAIT_LABELS.get(r.level, r.level), False),
    ]


EXPORT_TITLES = {
    "register": "List",
    "renewals": "Renewals due",
    "bottlenecks": "Approval",
    "location_ras": "RA history",
}


def export(view: str, filters: Filters, location_id: int | None = None) -> tuple[bytes, int]:
    """One sheet: a title, the filters, then a table whose dates are Excel dates."""
    if view == "location_ras":
        history = location_history(filters, location_id or 0)
        rows = [{"assessment": row, "mark": history_mark(row, history)} for row in history]
        columns = _history_columns(filters.kind)
    elif view == "register":
        rows = _register_rows(location_rows(filters))
        columns = _register_columns(filters.kind)
    elif view == "renewals":
        rows, _ = renewals(filters)
        columns = _renewal_columns(filters.kind)
    elif view == "bottlenecks":
        rows = bottlenecks(filters.kind, filters=filters, listed=True)
        columns = _approval_columns(filters.kind)
    else:
        raise ValueError(f"Unknown export view: {view}")
    return write_workbook(filters.kind, EXPORT_TITLES[view], filters.describe(), columns, rows)


def write_workbook(
    kind: str, title: str, filter_text: str, columns: list[tuple[str, object, bool]], rows: list
) -> tuple[bytes, int]:
    """One sheet: a title, the filters in words, then a table whose dates are Excel dates.
    `columns` are (header, value of a row, is a date). Every Excel export of the module."""
    book = Workbook()
    sheet = book.active
    sheet.title = title[:31]
    sheet.append([f"{MODULE_TITLES.get(kind, 'RA')} {title}"])
    sheet["A1"].font = Font(bold=True, size=13)
    sheet.append([f"Filters: {filter_text}"])
    sheet.append([f"Exported {local_today().strftime('%d %b %Y')} · {len(rows)} rows"])
    sheet.append([])
    sheet.append([name for name, _, _ in columns])
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        # Text that starts like a formula stays text (formula injection).
        append_safe(sheet, [value(row) for _, value, _ in columns])
        for index, (_, _, is_date) in enumerate(columns, start=1):
            if is_date:
                sheet.cell(sheet.max_row, index).number_format = DATE_FORMAT
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    last = sheet.cell(header, len(columns)).column_letter
    sheet.auto_filter.ref = f"A{header}:{last}{sheet.max_row}"
    for index, (name, _, is_date) in enumerate(columns, start=1):
        width = (
            12
            if is_date
            else max(
                [len(name)]
                + [
                    len(str(sheet.cell(r, index).value or ""))
                    for r in range(header, sheet.max_row + 1)
                ]
            )
        )
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = min(
            max(width, len(name)) + 2, 48
        )
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue(), len(rows)


# --- Approval and Manage exports (as SCCA's "Export to Excel" on those pages) ---------------


def _iso_date(value: str | None) -> date | None:
    """A date the API gives as text (2026-11-27 or a timestamp), as an Excel date."""
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


def signoff_columns(kind: str, board: bool = False) -> list[tuple[str, object, bool]]:
    """My inbox (`board` False) and the BCM board, as the tables show them."""
    columns = [
        ("RA ref. no.", lambda r: r.assessment.ref_no, False),
        ("Building ID", lambda r: r.assessment.location.code, False),
        ("Building", lambda r: r.assessment.location.name, False),
        ("Highest residual", lambda r: r.assessment.highest_residual_level, False),
        (
            "Current approval step" if board else "My step",
            lambda r: role_title(r.assessment.formula_version, r.role),
            False,
        ),
    ]
    if board:
        columns.append(("Approver", lambda r: r.signer.display_name if r.signer else None, False))
    else:
        columns += [
            ("Submitted date", lambda r: _wib_date(r.assessment.submitted_at), True),
            (
                "Submitted by",
                lambda r: (
                    r.assessment.submitted_by.display_name if r.assessment.submitted_by else None
                ),
                False,
            ),
        ]
    columns.append(("Status", lambda r: WAIT_LABELS.get(r.level, r.level), False))
    if board:
        columns.append(("Assess since", lambda r: _wib_date(r.waiting_since), True))
    columns += [
        ("Assess days", lambda r: r.working_days_waiting, False),
        ("Reminders sent", lambda r: r.reminders_sent, False),
    ]
    if board:
        columns.append(("Escalated on", lambda r: _wib_date(r.escalated_at), True))
    return columns


def history_columns(kind: str, user: User | None = None) -> list[tuple[str, object, bool]]:
    """My history, one row a sign-off event, in SCCA's words for `user`."""
    return [
        (
            "Decided on",
            lambda e: (e.created_at + WIB).strftime("%Y-%m-%d %H:%M") if e.created_at else None,
            False,
        ),
        ("Building", lambda e: e.assessment.location.name, False),
        ("RA ref. no.", lambda e: e.assessment.ref_no, False),
        ("Highest residual", lambda e: e.assessment.highest_residual_level, False),
        ("Reason", lambda e: REASONS.get(e.assessment.reason, e.assessment.reason), False),
        (
            "Approval step",
            lambda e: role_title(e.assessment.formula_version, e.role) if e.role else None,
            False,
        ),
        ("Decision", lambda e: HISTORY_KINDS.get(history_kind(e, user), e.action), False),
        ("By", lambda e: e.user.display_name if e.user else None, False),
        ("For", lambda e: e.for_user.display_name if e.for_user else None, False),
        ("Comment", lambda e: e.comment, False),
        ("Status now", lambda e: status_label(e.assessment), False),
    ]


def manage_columns(kind: str) -> list[tuple[str, object, bool]]:
    """Manage, in the table's order. A row is the Manage row (a dict, as the list returns it)
    with the assessment as "a", for the status in words."""
    return [
        ("RA ref. no.", lambda r: r["ref_no"], False),
        ("Building", lambda r: r["location"]["name"], False),
        ("Building ID", lambda r: r["location"]["code"], False),
        ("Status", lambda r: status_label(r["a"]), False),
        ("Reason", lambda r: REASONS.get(r["reason"], r["reason"]), False),
        ("Period", lambda r: r["period_year"], False),
        ("Renews", lambda r: r["renewal_of"]["ref_no"] if r.get("renewal_of") else None, False),
        ("My role", lambda r: r.get("my_role"), False),
        ("Assessor", lambda r: r.get("created_by"), False),
        ("Rated hazards", lambda r: f"{r['rated_count']} of {r['hazard_count']}", False),
        ("Highest residual", lambda r: r["highest_residual_level"], False),
        ("Due date", lambda r: _iso_date(r.get("due_date") or r.get("renewal_date")), True),
        ("Next step", lambda r: r.get("next_step"), False),
        ("Updated", lambda r: _iso_date(r.get("updated_at")), True),
    ]


def describe_board(args: dict) -> str:
    """The BCM board's filters in words, for the top of its Excel export."""
    parts = [f"{label} {args[key]}" for key, label in BOARD_LABELS.items() if args.get(key)]
    return "; ".join(parts) or "No filters"


BOARD_LABELS = {
    "step": "Step",
    "reason": "Reason",
    "wait": "Waiting time",
    "level": "Highest residual",
    "approver": "Approver",
    "date_from": "Assessment date from",
    "date_to": "Assessment date to",
    "q": "Search",
}
