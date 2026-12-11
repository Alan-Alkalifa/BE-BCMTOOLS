"""BIANCA assessment windows: when a reason marked "Windows only" can be started.

- **Availability**: each BIA reason (`new_group` Initial assessment, `annual_review` Annual review)
  is open all year (default) or only in windows (`window_reasons[reason] == "windows"`).
- **Windows** belong to the published BIA configuration version (`BiancaConfigVersion`). An
  Annual review window also checks whether the Group's latest final BIA is due by `due_by`.
- **Exceptions** (`bianca.window.exception`, `BiancaWindowException`) open one Group
  `(directorate, sub_directorate, org_group)` for one reason until `ends_on` (ignores `due_by`).
- **Editing**: ONLY applies to drafts that have **never been submitted yet** (`status == "draft"`
  and `submitted_at is None` and `not in_revision`). Once submitted (or returned for revision
  after a submission), windows and exceptions never block or lock the BIA.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func
from werkzeug.exceptions import Conflict

from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaAssessmentWindow,
    BiancaConfigVersion,
    BiancaWindowException,
)
from ...models.bianca import BIA_WINDOW_REASONS
from .. import assessment_windows as rules
from ..assessment_windows import (
    ALL_YEAR,
    WINDOWS,
    Occurrence,
    WindowClosed,
    grace_end,
    occurrences,
    window_view,
)
from ..scca.workdays import local_today

__all__ = [
    "ALL_YEAR",
    "WINDOWS",
    "Occurrence",
    "WindowClosed",
    "grace_end",
    "occurrences",
    "window_view",
]

REASON_LABELS: dict[str, str] = dict(BIA_WINDOW_REASONS)
_day = rules.fmt


@dataclass(frozen=True)
class Start:
    """What a BIA draft starts under: reason, optional window/exception, and edit-until date."""

    reason: str
    window: BiancaAssessmentWindow | None = None
    exception: BiancaWindowException | None = None
    edit_until: date | None = None


def _norm(value: str | None) -> str:
    return (value or "").strip().casefold()


def _same_org(
    a_dir: str | None,
    a_sub: str | None,
    a_grp: str | None,
    b_dir: str | None,
    b_sub: str | None,
    b_grp: str | None,
) -> bool:
    return (_norm(a_dir), _norm(a_sub), _norm(a_grp)) == (
        _norm(b_dir),
        _norm(b_sub),
        _norm(b_grp),
    )


def availability(cfg, reason: str | None) -> str:
    if not reason:
        return ALL_YEAR
    mapping = getattr(cfg, "WINDOW_REASONS", None) or {}
    return WINDOWS if mapping.get(reason) == WINDOWS else ALL_YEAR


def windowed(cfg, reason: str | None) -> bool:
    return availability(cfg, reason) == WINDOWS


def _live_version() -> BiancaConfigVersion | None:
    from .config import active_version

    return active_version()


def _live_cfg():
    """Active published configuration version: it decides live window availability and windows."""
    version = _live_version()
    if version is None:
        return None
    from . import config as bianca_config

    return bianca_config.Configuration(version.payload, version.id, version.code)


def limited(reason: str | None) -> bool:
    cfg = _live_cfg()
    return cfg is not None and windowed(cfg, reason)


def live_windows() -> list[BiancaAssessmentWindow]:
    version = _live_version()
    return list(version.windows) if version is not None else []


def open_window(reason: str, today: date | None = None, windows=None) -> Occurrence | None:
    today = today or local_today()
    return rules.open_run(reason, today, windows if windows is not None else live_windows())


def next_window(reason: str, today: date | None = None, windows=None) -> Occurrence | None:
    today = today or local_today()
    return rules.next_run(reason, today, windows if windows is not None else live_windows())


def occurrence_of(bia: BiancaAssessment) -> Occurrence | None:
    window = bia.window
    return None if window is None else rules.run_of(window, bia.edit_until)


def infer_reason(
    directorate: str | None,
    sub_directorate: str | None,
    org_group: str | None,
    *,
    is_renewal: bool = False,
    exclude_id: int | None = None,
) -> str:
    """`annual_review` if renewing or the Group already had a BIA; otherwise `new_group`."""
    if is_renewal:
        return "annual_review"
    if not (org_group or "").strip():
        return "new_group"
    query = db.select(BiancaAssessment.id).where(
        BiancaAssessment.org_group == org_group,
        BiancaAssessment.status != "cancelled",
    )
    if (directorate or "").strip():
        query = query.where(BiancaAssessment.directorate == directorate)
    if (sub_directorate or "").strip():
        query = query.where(BiancaAssessment.sub_directorate == sub_directorate)
    if exclude_id is not None:
        query = query.where(BiancaAssessment.id != exclude_id)
    return "annual_review" if db.session.scalar(query.limit(1)) is not None else "new_group"


def _latest_due_date(
    directorate: str | None, sub_directorate: str | None, org_group: str | None
) -> date | None:
    """Renewal due date of the Group's latest final BIA."""
    if not (org_group or "").strip():
        return None
    from . import renewal

    query = (
        db.select(BiancaAssessment)
        .where(
            BiancaAssessment.org_group == org_group,
            BiancaAssessment.status == "final",
        )
        .order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc())
    )
    if (directorate or "").strip():
        query = query.where(BiancaAssessment.directorate == directorate)
    if (sub_directorate or "").strip():
        query = query.where(BiancaAssessment.sub_directorate == sub_directorate)
    latest = db.session.scalar(query.limit(1))
    return renewal.due_date(latest) if latest is not None else None


# --- exceptions ---------------------------------------------------------------------------------


def active_exception(
    reason: str | None,
    directorate: str | None,
    sub_directorate: str | None,
    org_group: str | None,
    today: date | None = None,
) -> BiancaWindowException | None:
    """The active exception opening this Group for this reason today."""
    if not reason or not (org_group or "").strip():
        return None
    today = today or local_today()
    rows = db.session.scalars(
        db.select(BiancaWindowException)
        .where(
            BiancaWindowException.reason == reason,
            BiancaWindowException.revoked_at.is_(None),
            BiancaWindowException.ends_on >= today,
        )
        .order_by(BiancaWindowException.ends_on.desc(), BiancaWindowException.id.desc())
    ).all()
    for row in rows:
        if _same_org(
            row.directorate,
            row.sub_directorate,
            row.org_group,
            directorate,
            sub_directorate,
            org_group,
        ):
            return row
    return None


def exception_view(row: BiancaWindowException | None) -> dict | None:
    if row is None:
        return None

    def iso(value):
        return value.isoformat() + "Z" if value else None

    return {
        "id": row.id,
        "reason": row.reason,
        "directorate": row.directorate,
        "sub_directorate": row.sub_directorate,
        "org_group": row.org_group,
        "ends_on": row.ends_on.isoformat(),
        "note": row.note,
        "granted_by": row.granted_by.display_name if row.granted_by else None,
        "granted_at": iso(row.granted_at),
        "updated_by": row.updated_by.display_name if row.updated_by else None,
        "updated_at": iso(row.updated_at),
        "revoked_by": row.revoked_by.display_name if row.revoked_by else None,
        "revoked_at": iso(row.revoked_at),
        "active": row.revoked_at is None and row.ends_on >= local_today(),
    }


# --- starting & editing a BIA -------------------------------------------------------------------


def closed_message(reason: str, today: date | None = None) -> str:
    label = REASON_LABELS.get(reason, reason)
    return rules.closed_message(label, next_window(reason, today), "Group")


def _reason_of(bia: BiancaAssessment) -> str:
    return bia.assessment_reason or infer_reason(
        bia.directorate,
        bia.sub_directorate,
        bia.org_group,
        is_renewal=bia.renewal_of_id is not None,
        exclude_id=bia.id,
    )


def check_start(
    cfg,
    bia: BiancaAssessment,
    *,
    is_renewal: bool = False,
    reason_override: str | None = None,
    today: date | None = None,
) -> Start:
    """Validate whether a BIA can be started for its Group today and return its `Start`."""
    live_cfg = _live_cfg() or cfg
    today = today or local_today()
    reason = reason_override or infer_reason(
        bia.directorate,
        bia.sub_directorate,
        bia.org_group,
        is_renewal=is_renewal or bia.renewal_of_id is not None,
        exclude_id=bia.id,
    )
    if not windowed(live_cfg, reason):
        return Start(reason=reason)
    exception = active_exception(reason, bia.directorate, bia.sub_directorate, bia.org_group, today)
    if exception is not None:
        return Start(reason=reason, exception=exception, edit_until=exception.ends_on)
    window = open_window(reason, today)
    if window is None:
        raise WindowClosed({"assessment_reason": closed_message(reason, today)})
    if reason == "annual_review" and window.due_by is not None:
        from . import renewal

        due = (
            renewal.due_date(bia.renewal_of)
            if bia.renewal_of is not None
            else _latest_due_date(bia.directorate, bia.sub_directorate, bia.org_group)
        )
        if due is None or due > window.due_by:
            raise WindowClosed(
                {
                    "org_group": (
                        f"This window covers Groups due by {_day(window.due_by)}; this one is"
                        f" due on {_day(due)}. Ask BCM for a window exception to review it now."
                    )
                }
            )
    return Start(reason=reason, window=window.window, edit_until=grace_end(window))


def start_problem(
    cfg,
    reason: str,
    directorate: str | None,
    sub_directorate: str | None,
    org_group: str | None,
    due_date: date | None,
    today: date | None = None,
    windows=None,
) -> str | None:
    """Why `reason` can't be started today for this Group (for Monitoring > Renewals)."""
    if not reason or not windowed(cfg, reason):
        return None
    today = today or local_today()
    if active_exception(reason, directorate, sub_directorate, org_group, today) is not None:
        return None
    window = open_window(reason, today, windows)
    if window is None:
        return closed_message(reason, today)
    if reason == "annual_review" and window.due_by is not None:
        if due_date is None or due_date > window.due_by:
            return f"Not due by {_day(window.due_by)}, the cut-off of the window {window.name}."
    return None


def stamp(bia: BiancaAssessment, start: Start | None) -> None:
    bia.assessment_reason = start.reason if start else None
    bia.window = start.window if start else None
    bia.window_exception = start.exception if start else None
    bia.edit_until = start.edit_until if start else None


def _is_unsubmitted_draft(bia: BiancaAssessment) -> bool:
    """Window/exception locks ONLY apply before the BIA is first submitted to approval."""
    return bia.status == "draft" and bia.submitted_at is None and not bia.in_revision


def _reopen(bia: BiancaAssessment, today: date) -> bool:
    reason = _reason_of(bia)
    exception = active_exception(reason, bia.directorate, bia.sub_directorate, bia.org_group, today)
    if exception is not None:
        bia.window_exception = exception
        bia.edit_until = exception.ends_on
        return True
    run = open_window(reason, today)
    if run is not None:
        bia.window = run.window
        bia.edit_until = grace_end(run)
        return True
    return False


def is_closed(bia: BiancaAssessment, today: date | None = None) -> bool:
    """True when an unsubmitted draft is read-only because its edit-until date has passed."""
    if not _is_unsubmitted_draft(bia) or bia.edit_until is None:
        return False
    today = today or local_today()
    if today <= bia.edit_until:
        return False
    reason = _reason_of(bia)
    if not limited(reason):
        return False
    if active_exception(
        reason, bia.directorate, bia.sub_directorate, bia.org_group, today
    ) or open_window(reason, today):
        return False
    return True


def ensure_editable(bia: BiancaAssessment, today: date | None = None) -> None:
    """Before changing or submitting an unsubmitted draft (409 once window + grace passed)."""
    if not _is_unsubmitted_draft(bia) or bia.edit_until is None:
        return
    today = today or local_today()
    if today <= bia.edit_until or not limited(_reason_of(bia)) or _reopen(bia, today):
        return
    raise Conflict(
        f"This draft could be changed and submitted until {_day(bia.edit_until)}, when its"
        " assessment window closed. It is read-only until the next window opens or BCM Admin"
        " grants a window exception for this Group."
    )


def state(bia: BiancaAssessment, today: date | None = None) -> dict | None:
    """Window state serialized on BIA detail (`edit_until`, `phase`, `window`, `exception`)."""
    if (
        bia.edit_until is None
        and bia.window_id is None
        and bia.exception_id is None
        and not _is_unsubmitted_draft(bia)
    ):
        return None
    if not _is_unsubmitted_draft(bia) and bia.window_id is None and bia.exception_id is None:
        return None
    today = today or local_today()
    window, exception = occurrence_of(bia), bia.window_exception
    reason = _reason_of(bia)
    if not _is_unsubmitted_draft(bia) or bia.edit_until is None or not limited(reason):
        phase = None
    elif is_closed(bia, today):
        phase = "closed"
    elif window is not None and bia.edit_until == grace_end(window) and (today > window.ends_on):
        phase = "grace"
    else:
        phase = "open"
    return {
        "reason": reason,
        "edit_until": bia.edit_until.isoformat() if bia.edit_until else None,
        "phase": phase,
        "window": window_view(window),
        "exception": exception_view(exception),
    }


def window_phase(bia: BiancaAssessment, today: date | None = None) -> str | None:
    if not _is_unsubmitted_draft(bia) or bia.edit_until is None:
        return None
    return (state(bia, today) or {}).get("phase")


def current(cfg, today: date | None = None) -> dict:
    """Per reason of the live version: open all year, or its window today and the next one."""
    today = today or local_today()
    windows = live_windows()
    reasons = []
    for code, label in BIA_WINDOW_REASONS:
        mode = availability(cfg, code)
        now = open_window(code, today, windows) if mode == WINDOWS else None
        reasons.append(
            {
                "code": code,
                "label": label,
                "availability": mode,
                "kind": "annual" if code == "annual_review" else "new",
                "open": mode == ALL_YEAR or now is not None,
                "window": window_view(now),
                "next_window": window_view(next_window(code, today, windows))
                if mode == WINDOWS
                else None,
            }
        )
    return {"today": today.isoformat(), "reasons": reasons}


def _same_campaign(window: BiancaAssessmentWindow):
    return db.select(BiancaAssessmentWindow.id).where(BiancaAssessmentWindow.key == window.key)


def drafts_started_in(window) -> list[BiancaAssessment]:
    run = window if isinstance(window, Occurrence) else None
    row = run.window if run is not None else window
    query = db.select(BiancaAssessment).where(
        BiancaAssessment.window_id.in_(_same_campaign(row)),
        BiancaAssessment.status == "draft",
        BiancaAssessment.submitted_at.is_(None),
    )
    if run is not None and row.repeat_yearly:
        query = query.where(BiancaAssessment.edit_until == grace_end(run))
    return list(db.session.scalars(query))


def count_started(window: BiancaAssessmentWindow) -> int:
    return int(
        db.session.scalar(
            db.select(func.count(BiancaAssessment.id)).where(
                BiancaAssessment.window_id.in_(_same_campaign(window))
            )
        )
        or 0
    )


def transition(until: date, actor=None) -> dict:
    """Rollout: unsubmitted drafts of a Windows-only reason with no edit-until get `until`."""
    from ..admin import audit
    from . import config as bianca_config

    reasons: set[str] = set()
    for slot in ("active", "draft"):
        version = db.session.scalar(
            db.select(BiancaConfigVersion).where(BiancaConfigVersion.slot == slot)
        )
        if version is None:
            continue
        cfg = bianca_config.Configuration(version.payload, version.id, version.code)
        reasons |= {code for code, _ in BIA_WINDOW_REASONS if windowed(cfg, code)}
    if not reasons:
        return {"reasons": [], "drafts": 0}
    drafts = db.session.scalars(
        db.select(BiancaAssessment).where(
            BiancaAssessment.status == "draft",
            BiancaAssessment.submitted_at.is_(None),
            BiancaAssessment.edit_until.is_(None),
        )
    ).all()
    updated = 0
    for draft in drafts:
        if draft.in_revision:
            continue
        reason = _reason_of(draft)
        if reason in reasons:
            draft.assessment_reason = reason
            draft.edit_until = until
            updated += 1
    audit.record(
        "bianca.window_transition",
        actor,
        detail={"until": until.isoformat(), "reasons": sorted(reasons), "drafts": updated},
    )
    db.session.commit()
    return {"reasons": sorted(reasons), "drafts": updated}
