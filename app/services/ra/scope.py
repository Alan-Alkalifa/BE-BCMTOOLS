"""Directorate scope for RA, as SCCA's (services/scca/scope.py): which locations a user may pick
for an Annual review or a Structural change, which renewals they see, and who may generate an
annual review.

- **BCM** of a side (`ra.monitor` / `ra.manage`, or the RA Branch ones) works on every location
  of that side.
- **Access scope** (RA configuration > Access scope, `ra_access_rules`): everyone else only
  picks, sees renewals of and generates for the locations an active rule opens to them. The
  default rule opens their own directorate's locations to D-1 and D-2.
- New building picks a location without an RA, so it is not scoped.
- A generated annual review's assessor (and so its LIC) is the user who generates it. Its LICOM
  (SCCA's contributor) is a user of a rule's contributor levels (D-2 by default), from any
  directorate.
- **Who opens an RA**, as SCCA's (services/scca/access.py): BCM of its side, its assessor (the
  creator, who is its LIC), its LICOM and its signers. Users a rule covers also see a generated
  annual review of a location the rule opens, read-only. Only the assessor and the LICOM edit a
  draft.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import or_

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAccessRule, RaAssessment, RaLocation, RaSignoff, User
from ...models.ra import SCOPED_REASONS
from ..scca.scope import STATUS_LABELS, renewal_status
from ..scca.workdays import local_today
from . import access
from .texts import team_name

__all__ = ["STATUS_LABELS", "SCOPED_REASONS"]

OPEN_STATUSES = ("draft", "in_signoff")
REASON_LABELS = {"annual_review": "Annual review", "structural_change": "Structural change"}
OUT_OF_SCOPE = "{name} is outside your access scope (RA configuration > Access scope)."


def is_bcm(permissions, kind: str) -> bool:
    """Every location of the side: ra.monitor or ra.manage (RA Branch: the ra_branch ones)."""
    return access.can(permissions, kind, "monitor") or access.can(permissions, kind, "manage")


@dataclass(frozen=True)
class LocationState:
    """What the scope rules need to know about a location."""

    location: RaLocation
    final: RaAssessment | None
    open: RaAssessment | None

    @property
    def due_date(self) -> date | None:
        from .monitoring import renewal_date

        return renewal_date(self.final) if self.final else None

    @property
    def status(self) -> str | None:
        return renewal_status(self.due_date)


def location_states(
    location_ids: list[int] | None = None, kind: str | None = None
) -> dict[int, LocationState]:
    """Each location's latest final (approved) RA and its open RA."""
    query = db.select(RaLocation).where(RaLocation.deleted_at.is_(None))
    if kind:
        query = query.where(RaLocation.kind == kind)
    if location_ids is not None:
        if not location_ids:
            return {}
        query = query.where(RaLocation.id.in_(location_ids))
    states = {}
    for location in db.session.scalars(query):
        newest = sorted(
            location.assessments, key=lambda row: (row.period_year, row.id), reverse=True
        )
        states[location.id] = LocationState(
            location=location,
            final=next((row for row in newest if row.status == "approved"), None),
            open=next((row for row in newest if row.status in OPEN_STATUSES), None),
        )
    return states


# --- access scope rules ---------------------------------------------------------------------


def active_rules(today: date | None = None) -> list[RaAccessRule]:
    today = today or local_today()
    rules = db.session.scalars(
        db.select(RaAccessRule)
        .where(RaAccessRule.is_active.is_(True))
        .order_by(RaAccessRule.sort_order, RaAccessRule.id)
    ).all()
    return [
        rule
        for rule in rules
        if (rule.valid_from is None or rule.valid_from <= today)
        and (rule.valid_until is None or rule.valid_until >= today)
    ]


def applies_to(rule: RaAccessRule, user: User | None) -> bool:
    """A rule names its users, or covers organization levels."""
    if user is None or not user.is_active:
        return False
    if rule.user_ids:
        return user.id in rule.user_ids
    return bool(user.org_level) and user.org_level in (rule.levels or [])


def _directorate_ok(rule: RaAccessRule, user: User, location: RaLocation) -> bool:
    if not location.directorate:
        return False
    if rule.directorates:
        return location.directorate in rule.directorates
    return bool(user.directorate) and location.directorate == user.directorate


def opens(
    rule: RaAccessRule, user: User, state: LocationState, reason: str, generate: bool = False
) -> bool:
    """Whether the rule opens this location to this user for the reason code."""
    if reason not in (rule.reasons or []):
        return False
    if generate and not rule.can_generate:
        return False
    if rule.kinds and state.location.kind not in rule.kinds:
        return False
    if not _directorate_ok(rule, user, state.location):
        return False
    if rule.risk_levels and (
        state.final is None or state.final.highest_residual_level not in rule.risk_levels
    ):
        return False
    if reason == "annual_review" and rule.renewal_statuses:
        return state.status in rule.renewal_statuses
    return True


def allowed(
    user: User | None,
    permissions,
    state: LocationState,
    reason: str,
    generate: bool = False,
    rules: list[RaAccessRule] | None = None,
) -> bool:
    if is_bcm(permissions, state.location.kind):
        return True
    if user is None:
        return False
    rules = active_rules() if rules is None else rules
    return any(
        applies_to(rule, user) and opens(rule, user, state, reason, generate) for rule in rules
    )


def scoped_location_ids(
    user: User | None, permissions, kind: str, reason: str = "annual_review"
) -> set[int] | None:
    """The locations of the side this user may work on for the reason; None means all (BCM)."""
    if is_bcm(permissions, kind):
        return None
    if user is None:
        return set()
    rules = [rule for rule in active_rules() if applies_to(rule, user)]
    if not rules:
        return set()
    return {
        location_id
        for location_id, state in location_states(kind=kind).items()
        if any(opens(rule, user, state, reason) for rule in rules)
    }


def reason_problem(
    reason: str | None,
    state: LocationState,
    own_id: int | None = None,
    overdue_ok: bool = False,
) -> str | None:
    """Why the location can't be picked for the reason, or None (as SCCA's reason_problem).
    An Annual review or a Structural change follows the location's final RA while no other RA
    of it is open; a Structural change can't replace an overdue renewal, unless BCM granted a
    window exception for it (`overdue_ok`)."""
    if reason not in SCOPED_REASONS:
        return None
    name = state.location.name
    if state.final is None:
        return f"{name} has no final RA yet."
    if state.open is not None and state.open.id != own_id:
        return f"{state.open.ref_no or 'An RA'} is already open for {name}."
    if reason == "structural_change" and state.status == "overdue" and not overdue_ok:
        return (
            f"{name}'s renewal is overdue: start an Annual review instead of a Structural change."
        )
    return None


def reason_problems(kind: str, reason: str | None, own_id: int | None = None) -> dict[int, str]:
    """New assessment's building picker: why each location of the side can't be picked."""
    if reason not in SCOPED_REASONS:
        return {}
    excepted = _overdue_exceptions(kind, reason)
    return {
        location_id: problem
        for location_id, state in location_states(kind=kind).items()
        if (problem := reason_problem(reason, state, own_id, location_id in excepted))
    }


def _overdue_exceptions(kind: str, reason: str) -> set[int]:
    """The buildings whose overdue renewal an exception lets take a Structural change."""
    if reason != "structural_change":
        return set()
    from .windows import exception_location_ids

    return exception_location_ids(kind, reason)


def check_pick(
    location: RaLocation,
    reason: str | None,
    user: User | None,
    permissions,
    own_id: int | None = None,
) -> None:
    """A new (or changed) Annual review or Structural change must pick a location the reason
    allows (reason_problem) and the access scope opens to the user (422 on location_id).
    New building is not scoped. `own_id`: the RA whose reason changes."""
    if reason not in SCOPED_REASONS or location is None:
        return
    state = location_states([location.id]).get(location.id)
    if state is None:
        return
    overdue_ok = location.id in _overdue_exceptions(location.kind, reason)
    problem = reason_problem(reason, state, own_id, overdue_ok)
    if problem:
        raise ValidationFailed({"location_id": problem})
    if not allowed(user, permissions, state, reason):
        raise ValidationFailed({"location_id": OUT_OF_SCOPE.format(name=location.name)})


def contributor_levels(rules: list[RaAccessRule] | None = None) -> list[str]:
    """Levels a generated annual review's LICOM may have: those of the active rules."""
    rules = active_rules() if rules is None else rules
    levels = sorted({level for rule in rules for level in (rule.contributor_levels or [])})
    return levels or ["D-2"]


def contributor_problem(
    user: User | None, kind: str, levels: list[str] | None = None
) -> str | None:
    """Why `user` can't be a generated annual review's LICOM, or None."""
    licom = team_name(kind, "licom")
    if user is None:
        return f"Pick the {licom}."
    levels = levels or contributor_levels()
    if user.org_level not in levels:
        return f"The {licom} must be a {' or '.join(levels)} user."
    return access.signer_problem(user, kind)


# --- who opens and edits an RA ----------------------------------------------------------------


def is_editor(assessment: RaAssessment, user: User | None) -> bool:
    """Its assessor (the creator, who is its LIC) or its LICOM, as SCCA's assessor and
    contributor."""
    return user is not None and user.id in {
        assessment.created_by_id,
        assessment.lic_user_id,
        assessment.licom_user_id,
    }


def is_signer(assessment: RaAssessment, user: User | None) -> bool:
    return user is not None and any(row.signer_id == user.id for row in assessment.signoffs)


def _is_generated_draft(assessment: RaAssessment) -> bool:
    return (
        assessment.status == "draft"
        and assessment.renewal_of_id is not None
        and assessment.reason == "annual_review"
    )


def can_view_draft(assessment: RaAssessment, user: User | None) -> bool:
    """Users a rule covers see a generated annual review of a location the rule opens, read
    only (as SCCA's directorate view)."""
    if user is None or not _is_generated_draft(assessment):
        return False
    rules = [rule for rule in active_rules() if applies_to(rule, user)]
    if not rules:
        return False
    state = location_states([assessment.location_id]).get(assessment.location_id)
    return state is not None and any(opens(rule, user, state, "annual_review") for rule in rules)


def can_view(assessment: RaAssessment, user: User | None, permissions) -> bool:
    """BCM of its side, its assessor, LICOM and signers, and the directorate view of a
    generated annual review."""
    if is_bcm(permissions, assessment.formula_version.kind):
        return True
    return (
        is_editor(assessment, user)
        or is_signer(assessment, user)
        or can_view_draft(assessment, user)
    )


def viewable_draft_ids(user: User | None, kind: str) -> set[int]:
    """The generated annual reviews of the side this user's rules open (the Manage list)."""
    if user is None:
        return set()
    locations = scoped_location_ids(user, (), kind) or set()
    if not locations:
        return set()
    return set(
        db.session.scalars(
            db.select(RaAssessment.id).where(
                RaAssessment.status == "draft",
                RaAssessment.reason == "annual_review",
                RaAssessment.renewal_of_id.is_not(None),
                RaAssessment.location_id.in_(locations),
            )
        )
    )


def _mine(user: User):
    return or_(
        RaAssessment.created_by_id == user.id,
        RaAssessment.lic_user_id == user.id,
        RaAssessment.licom_user_id == user.id,
    )


def visible_to(query, user: User | None, permissions, kind: str):
    """Limit a SELECT of the side's RAs to the ones this user may open."""
    if is_bcm(permissions, kind):
        return query
    if user is None:
        return query.where(db.false())
    signs = db.select(RaSignoff.assessment_id).where(RaSignoff.signer_id == user.id)
    condition = _mine(user) | RaAssessment.id.in_(signs)
    if drafts := viewable_draft_ids(user, kind):
        condition = condition | RaAssessment.id.in_(drafts)
    return query.where(condition)


def mine(query, user: User | None, kind: str):
    """Manage: the RAs this user is the assessor or LICOM of, and the generated annual reviews
    their rules open."""
    if user is None:
        return query.where(db.false())
    drafts = viewable_draft_ids(user, kind)
    return query.where(_mine(user) | RaAssessment.id.in_(drafts or {0}))


def my_role(assessment: RaAssessment, user: User | None, directorate: bool = False) -> str | None:
    """assessor, licom or (Manage) `directorate` for a generated annual review the user's
    access scope lets them see read-only."""
    if user is None:
        return None
    if user.id in {assessment.created_by_id, assessment.lic_user_id}:
        return "assessor"
    if user.id == assessment.licom_user_id:
        return "licom"
    if directorate and can_view_draft(assessment, user):
        return "directorate"
    return None


# --- what a user takes part in --------------------------------------------------------------


def involved_assessment_ids(user: User | None, kind: str) -> set[int]:
    """The RAs of the side this user made, is the LIC or LICOM of, or signs."""
    if user is None:
        return set()
    signs = db.select(RaSignoff.assessment_id).where(RaSignoff.signer_id == user.id)
    query = (
        db.select(RaAssessment.id)
        .join(RaAssessment.location)
        .where(
            RaLocation.kind == kind,
            or_(
                RaAssessment.created_by_id == user.id,
                RaAssessment.lic_user_id == user.id,
                RaAssessment.licom_user_id == user.id,
                RaAssessment.id.in_(signs),
            ),
        )
    )
    return set(db.session.scalars(query))


def visible_location_ids(user: User | None, permissions, kind: str) -> set[int] | None:
    """The buildings of the side a user may see (Monitoring, Historical data): those of the RAs
    they take part in and those their access scope opens. None means all (BCM)."""
    if is_bcm(permissions, kind):
        return None
    involved = involved_assessment_ids(user, kind)
    found = set(
        db.session.scalars(
            db.select(RaAssessment.location_id).where(RaAssessment.id.in_(involved or {0}))
        )
    )
    return found | (scoped_location_ids(user, permissions, kind) or set())


def check_user(user: User) -> dict:
    """RA configuration > Access scope > Check a user."""
    rules = active_rules()
    matching = [rule for rule in rules if applies_to(rule, user)]
    reasons = sorted({reason for rule in matching for reason in (rule.reasons or [])})
    locations = {}
    if matching:
        states = location_states()
        for reason in reasons:
            locations[reason] = sum(
                1
                for state in states.values()
                if any(opens(rule, user, state, reason) for rule in matching)
            )
    return {
        "user": {
            "id": user.id,
            "name": user.name,
            "directorate": user.directorate,
            "org_level": user.org_level,
        },
        "rules": [{"id": rule.id, "name": rule.name} for rule in matching],
        "can_generate": any(rule.can_generate for rule in matching),
        "reasons": reasons,
        "locations": locations,
        "can_be_contributor": user.org_level in contributor_levels(rules),
    }
