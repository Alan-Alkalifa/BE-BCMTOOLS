"""Directorate scope: which applications a user may pick for an Annual review or a System change,
which renewals and generated drafts they see, and who may generate an annual review.

- **Reason rules** (everyone, BCM too): an Annual review (the reason marked `renewal`) can be
  started for an active application with a final SCCA and no open draft or approval (at any
  time, or only in a window when the reason is "Windows only": services/scca/windows.py).
  A System change (any other reason that looks up an application) is refused while the
  application's renewal is overdue: that application takes an Annual review, unless BCM grants
  a System change window exception for it.
- **Access scope** (SCCA configuration > Access scope, `scca_access_rules`): outside BCM
  (`scca.view_all` or `scca.approval.manage`), a user only picks, sees and generates for the
  applications an active rule opens to them. The default rule opens their own directorate's
  applications to D-1 and D-2.
- A generated annual review's assessor is the user who generates it; its contributor is a user
  of a rule's contributor levels (D-2 by default), from any directorate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func

from ...errors import ValidationFailed
from ...extensions import db
from ...models import Application, SccaAccessRule, SccaAssessment, User
from ..admin import applications
from .workdays import local_today

BCM_PERMISSIONS = frozenset({"scca.view_all", "scca.approval.manage"})
DUE_SOON_DAYS = 30
RENEWAL_HORIZON_DAYS = 90
STATUS_LABELS = {
    "overdue": "Overdue",
    "due_30": "Due in 30 days",
    "due_90": "Due in 31–90 days",
    "active": "Active",
}


def is_bcm(permissions) -> bool:
    return bool(BCM_PERMISSIONS & set(permissions or ()))


def renewal_status(due_date: date | None, today: date | None = None) -> str | None:
    """overdue, due_30, due_90 or active (not yet due); None without a renewal date."""
    if due_date is None:
        return None
    days = (due_date - (today or local_today())).days
    if days < 0:
        return "overdue"
    if days <= DUE_SOON_DAYS:
        return "due_30"
    if days <= RENEWAL_HORIZON_DAYS:
        return "due_90"
    return "active"


# --- reasons ------------------------------------------------------------------------------------


def reason_kind(cfg, reason: str | None) -> str | None:
    """`annual` (the reason marked renewal), `change` (another reason that picks an existing
    application, System change in V4.2) or `new` (New application)."""
    if not reason:
        return None
    if cfg.attr("assessment_reason", reason, "renewal", False):
        return "annual"
    if applications.looks_up(cfg, reason):
        return "change"
    return "new"


@dataclass(frozen=True)
class AppState:
    """What the reason and scope rules need to know about an application."""

    application: Application
    final_id: int | None
    final_ref_no: str | None
    finalised_at: object
    due_date: date | None
    category: str | None
    open_id: int | None
    open_ref_no: str | None

    @property
    def status(self) -> str | None:
        return renewal_status(self.due_date)


def app_states(application_ids: list[int] | None = None) -> dict[int, AppState]:
    """Every application's latest final SCCA and open SCCA, read in two queries."""
    query = db.select(Application)
    if application_ids is not None:
        if not application_ids:
            return {}
        query = query.where(Application.id.in_(application_ids))
    apps = {row.id: row for row in db.session.scalars(query)}
    finals: dict[int, tuple] = {}
    opens: dict[int, tuple] = {}
    rows = db.session.execute(
        db.select(
            SccaAssessment.application_id,
            SccaAssessment.id,
            SccaAssessment.ref_no,
            SccaAssessment.status,
            SccaAssessment.assessment_date,
            SccaAssessment.finalised_at,
            SccaAssessment.due_date,
            func.coalesce(SccaAssessment.final_category, SccaAssessment.computed_category),
        ).where(SccaAssessment.application_id.in_(list(apps)))
    ).all()
    for app_id, sid, ref_no, status, assessed, finalised, due, category in rows:
        key = (assessed or date.min, sid)
        if status == "final":
            if app_id not in finals or key > finals[app_id][0]:
                finals[app_id] = (key, sid, ref_no, finalised, due, category)
        elif app_id not in opens or key > opens[app_id][0]:
            opens[app_id] = (key, sid, ref_no)
    states = {}
    for app_id, application in apps.items():
        final = finals.get(app_id)
        opened = opens.get(app_id)
        states[app_id] = AppState(
            application=application,
            final_id=final[1] if final else None,
            final_ref_no=final[2] if final else None,
            finalised_at=final[3] if final else None,
            due_date=final[4] if final else None,
            category=application.category or (final[5] if final else None),
            open_id=opened[1] if opened else None,
            open_ref_no=opened[2] if opened else None,
        )
    return states


def reason_problem(
    kind: str | None, state: AppState, own_id: int | None = None, overdue_ok: bool = False
) -> str | None:
    """Why the application can't be picked for this kind of reason, or None. `overdue_ok`: a
    BCM window exception lets this overdue application take a System change."""
    code = state.application.application_code
    if not state.application.is_active:
        return f"{code} is inactive. Pick another one."
    if kind not in {"annual", "change"}:
        return None
    if state.final_id is None:
        return f"{code} has no final SCCA yet."
    if state.open_id is not None and state.open_id != own_id:
        return f"{state.open_ref_no or 'An SCCA'} is already open for {code}."
    if kind == "change" and state.status == "overdue" and not overdue_ok:
        return f"{code}'s renewal is overdue: start an Annual review instead of a System change."
    return None


# --- access scope rules ---------------------------------------------------------------------


def active_rules(today: date | None = None) -> list[SccaAccessRule]:
    today = today or local_today()
    rules = db.session.scalars(
        db.select(SccaAccessRule)
        .where(SccaAccessRule.is_active.is_(True))
        .order_by(SccaAccessRule.sort_order, SccaAccessRule.id)
    ).all()
    return [
        rule
        for rule in rules
        if (rule.valid_from is None or rule.valid_from <= today)
        and (rule.valid_until is None or rule.valid_until >= today)
    ]


def applies_to(rule: SccaAccessRule, user: User | None) -> bool:
    """A rule names its users, or covers organization levels."""
    if user is None or not user.is_active:
        return False
    if rule.user_ids:
        return user.id in rule.user_ids
    return bool(user.org_level) and user.org_level in (rule.levels or [])


def _directorate_ok(rule: SccaAccessRule, user: User, application: Application) -> bool:
    if not application.directorate:
        return False
    if rule.directorates:
        return application.directorate in rule.directorates
    return bool(user.directorate) and application.directorate == user.directorate


def opens(
    rule: SccaAccessRule, user: User, state: AppState, reason: str, generate: bool = False
) -> bool:
    """Whether the rule opens this application to this user for the reason code."""
    if reason not in (rule.reasons or []):
        return False
    if generate and not rule.can_generate:
        return False
    if not _directorate_ok(rule, user, state.application):
        return False
    if rule.categories and state.category not in rule.categories:
        return False
    if reason_is_annual(reason) and rule.renewal_statuses:
        return state.status in rule.renewal_statuses
    return True


def annual_reason() -> str | None:
    """The reason code marked `renewal` in the active configuration (Annual review), read once
    per request."""
    from flask import g, has_app_context

    if has_app_context() and "scca_annual_reason" in g:
        return g.scca_annual_reason
    from . import config as scca_config
    from .assessments import renewal_reason
    from .formula import active_version

    version = active_version()
    reason = renewal_reason(scca_config.for_version(version)) if version else None
    if has_app_context():
        g.scca_annual_reason = reason
    return reason


def reason_is_annual(reason: str | None) -> bool:
    return bool(reason) and reason == annual_reason()


def allowed(
    user: User | None,
    permissions,
    state: AppState,
    reason: str,
    generate: bool = False,
    rules: list[SccaAccessRule] | None = None,
) -> bool:
    if is_bcm(permissions):
        return True
    if user is None:
        return False
    rules = active_rules() if rules is None else rules
    return any(
        applies_to(rule, user) and opens(rule, user, state, reason, generate) for rule in rules
    )


def in_any_rule(user: User | None, rules: list[SccaAccessRule] | None = None) -> bool:
    rules = active_rules() if rules is None else rules
    return any(applies_to(rule, user) for rule in rules)


def contributor_levels(rules: list[SccaAccessRule] | None = None) -> list[str]:
    """Levels a generated annual review's contributor may have: those of the active rules."""
    rules = active_rules() if rules is None else rules
    levels = sorted({level for rule in rules for level in (rule.contributor_levels or [])})
    return levels or ["D-2"]


def contributor_problem(user: User | None, levels: list[str] | None = None) -> str | None:
    from .signers import can_take_part

    if user is None:
        return "Pick the contributor."
    levels = levels or contributor_levels()
    if user.org_level not in levels:
        return f"The contributor must be a {' or '.join(levels)} user."
    if not can_take_part(user):
        return "This user has no SCCA access. Ask an administrator to give them a role."
    return None


# --- what a user sees ---------------------------------------------------------------------------


def scoped_application_ids(user: User | None, permissions, reason: str) -> set[int] | None:
    """The applications this user may work on for the reason; None means all (BCM)."""
    if is_bcm(permissions):
        return None
    if user is None:
        return set()
    rules = [rule for rule in active_rules() if applies_to(rule, user)]
    if not rules:
        return set()
    return {
        app_id
        for app_id, state in app_states().items()
        if any(opens(rule, user, state, reason) for rule in rules)
    }


def check_pick(
    assessment: SccaAssessment, cfg, user: User | None, permissions, own_id: int | None
) -> None:
    """A new or changed Annual review / System change must pick an application the reason and
    the access scope allow (422 on application_id)."""
    kind = reason_kind(cfg, assessment.assessment_reason)
    # A new draft isn't in the session yet, so read the id from the linked row.
    app_id = assessment.application.id if assessment.application else assessment.application_id
    if kind not in {"annual", "change"} or app_id is None:
        return
    state = app_states([app_id]).get(app_id)
    if state is None:
        return
    overdue_ok = False
    if kind == "change" and state.status == "overdue":
        from .windows import active_exception

        overdue_ok = (
            active_exception(assessment.assessment_reason, app_id, assessment.application_code)
            is not None
        )
    problem = reason_problem(kind, state, own_id, overdue_ok)
    if problem:
        raise ValidationFailed({"application_id": problem})
    if not allowed(user, permissions, state, assessment.assessment_reason):
        raise ValidationFailed(
            {
                "application_id": f"{state.application.application_code} is outside your access"
                " scope (SCCA configuration > Access scope)."
            }
        )


def can_view_draft(assessment: SccaAssessment, user: User | None, permissions) -> bool:
    """In-scope users of the directorate see a generated annual review (read-only)."""
    if assessment.status != "draft" or assessment.renewal_of_id is None:
        return False
    if user is None or assessment.application_id is None:
        return False
    if not reason_is_annual(assessment.assessment_reason or ""):
        return False
    rules = [rule for rule in active_rules() if applies_to(rule, user)]
    if not rules:
        return False
    state = app_states([assessment.application_id]).get(assessment.application_id)
    return state is not None and any(
        opens(rule, user, state, assessment.assessment_reason) for rule in rules
    )


def viewable_draft_ids(user: User | None, permissions) -> set[int]:
    """Generated annual reviews of the applications the user's rules open (Manage list)."""
    if user is None:
        return set()
    reason = annual_reason()
    if not reason:
        return set()
    app_ids = scoped_application_ids(user, (), reason) or set()
    if not app_ids:
        return set()
    return set(
        db.session.scalars(
            db.select(SccaAssessment.id).where(
                SccaAssessment.status == "draft",
                SccaAssessment.renewal_of_id.is_not(None),
                SccaAssessment.assessment_reason == reason,
                SccaAssessment.application_id.in_(app_ids),
            )
        )
    )


def check_user(user: User) -> dict:
    """SCCA configuration > Access scope > Check a user."""
    rules = active_rules()
    matching = [rule for rule in rules if applies_to(rule, user)]
    annual = annual_reason()
    return {
        "user": {
            "id": user.id,
            "name": user.name,
            "directorate": user.directorate,
            "org_level": user.org_level,
        },
        "rules": [{"id": rule.id, "name": rule.name} for rule in matching],
        "can_generate": any(rule.can_generate for rule in matching),
        "reasons": sorted({reason for rule in matching for reason in (rule.reasons or [])}),
        "applications": {
            reason: len(scoped_application_ids(user, (), reason) or set())
            for reason in sorted({r for rule in matching for r in (rule.reasons or [])})
        },
        "annual_reason": annual,
        "can_be_contributor": user.org_level in contributor_levels(rules),
    }


def horizon(today: date | None = None) -> date:
    return (today or local_today()) + timedelta(days=RENEWAL_HORIZON_DAYS)
