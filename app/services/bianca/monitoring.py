"""BIANCA Monitoring: KPIs, renewals, the group register, approval bottlenecks and detail view.

Reads directly from the existing BIANCA tables (`bianca_assessments`, `bianca_functions`,
`bianca_it_dependencies`, `bianca_dependencies`, `bianca_signoffs`, `bianca_approval_events`)
and organisation masters (`users`, `ra_locations`) without adding any new tables.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy.orm import selectinload

from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    BiancaSignoff,
    OrganizationUnit,
    User,
)
from ...models.bianca import constants as c
from ..admin import rbac
from ..sanitize import append_safe
from ..scca.workdays import local_today, now_utc, working_days_between
from . import (
    approval,
    assessments,
    attachments,
    comments,
    config,
    function_master,
    lookups,
    org_changes,
    period,
    renewal,
    windows,
)
from . import calculator as calc
from . import settings as bianca_settings
from .reference import ATTESTATION, REFERENCE_GUIDES

RENEWAL_HORIZON_DAYS = 90
REMINDER_DAYS = 3
ESCALATION_DAYS = 7

SIGNOFF_LABELS = {
    "bcm_coordinator": "Prepared by",
    "group_head": "Acknowledged by",
    "head_of": "Approved by",
    "bcm_head": "Received by",
}

SIGNOFF_SHORT_TITLES = {
    "bcm_coordinator": "BCM Coordinator / RTF",
    "group_head": "Group Head / IMT",
    "head_of": "Head of Sub-Directorate / Directorate",
    "bcm_head": "Business Continuity Management Head",
}


@dataclass
class Filters:
    q: str | None = None
    category: str | None = None
    state: str | None = None
    reason: str | None = None
    basis: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    directorate: str | None = None
    sub_directorate: str | None = None
    org_group: str | None = None
    bucket: str | None = None
    user: User | None = None
    permissions: list[str] | None = None

    def describe(self, selected_count: int | None = None) -> str:
        parts = []
        if self.q:
            parts.append(f"search '{self.q}'")
        if self.category:
            parts.append(f"category: {self.category}")
        if self.state:
            parts.append(f"state: {self.state}")
        if self.reason:
            parts.append(f"reason: {self.reason}")
        if self.directorate:
            parts.append(f"directorate: {self.directorate}")
        if self.sub_directorate:
            parts.append(f"sub directorate: {self.sub_directorate}")
        if self.org_group:
            parts.append(f"group: {self.org_group}")
        if self.bucket:
            parts.append(f"bucket: {self.bucket}")
        if self.date_from or self.date_to:
            parts.append(
                f"date: {self.date_from.isoformat() if self.date_from else '…'}"
                f" – {self.date_to.isoformat() if self.date_to else '…'}"
            )
        if selected_count:
            parts.append(f"{selected_count} selected group(s)")
        return ", ".join(parts) if parts else "All visible groups"


def _can_monitor_all(permissions: list[str] | None) -> bool:
    if permissions is None:
        return True
    return "bianca.view_all" in permissions


def _can_monitor_directorate(permissions: list[str] | None) -> bool:
    return (
        permissions is not None
        and "bianca.monitor" in permissions
        and "bianca.view_all" not in permissions
    )


def can_view_assessment(
    bia: BiancaAssessment, user: User | None, permissions: list[str] | None
) -> bool:
    """Whether `user` may open `bia` detail/export from Monitoring."""
    if _can_monitor_all(permissions):
        return True
    return assessments.can_view(
        bia,
        user,
        permissions or [],
        include_directorate=_can_monitor_directorate(permissions),
    )


def _group_id(name: str, directorate: str = "", sub_directorate: str = "") -> int:
    """Deterministic positive integer ID from an org path so URLs and modals stay unique."""
    clean_d = "" if directorate in ("", "—") else directorate.strip().lower()
    clean_s = "" if sub_directorate in ("", "—") else sub_directorate.strip().lower()
    key = (
        f"{clean_d}|{clean_s}|{name.strip().lower()}"
        if (clean_d or clean_s)
        else name.strip().lower()
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:7]
    return int(digest, 16) % 900_000 + 1


def _group_code(name: str, seq: int) -> str:
    words = [w for w in name.replace("&", " ").replace("/", " ").split() if w.isalpha()]
    initials = "".join(w[0].upper() for w in words[:4]) or "GRP"
    return f"GRP-{initials}-{seq:02d}"


def _status_ui(bia: BiancaAssessment) -> str:
    """Map DB status ('draft' | 'in_approval' | 'final' | 'invalid') to the UI status scale."""
    if bia.status == "final":
        return "approved"
    if bia.status == "in_approval":
        return "in_signoff"
    if bia.status == "invalid":
        return "invalid"
    return "draft"


def _assessment_date(bia: BiancaAssessment) -> date | None:
    dt = bia.finalised_at or bia.submitted_at or bia.created_at
    return dt.date() if dt else None


def _approved_date(bia: BiancaAssessment) -> date | None:
    if bia.status != "final":
        return None
    dt = bia.finalised_at or bia.updated_at or bia.created_at
    return dt.date() if dt else None


def renewal_due(bia: BiancaAssessment) -> date | None:
    """When a final BIA is due for review: its BIA configuration's review period (renewal.py)."""
    from . import renewal

    return renewal.due_date(bia)


def _add_one_year(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d + timedelta(days=365)


def _renewal_bucket(days_left: int | None) -> str | None:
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


def _location_building(bia: BiancaAssessment, which: str) -> str:
    loc = getattr(bia, f"{which}_location")
    floor = getattr(bia, f"{which}_floor")
    mode = getattr(bia, f"{which}_location_mode")
    if mode:
        label = config.load(bia).OFFICE_LOCATION_LABELS[mode]
        if mode == "work_from_home":
            return label
        if not loc:
            return f"{label} (site not specified)"
        return f"{label}: {loc.name} ({floor})" if floor else f"{label}: {loc.name}"
    if not loc:
        return floor or "—"
    return f"{loc.name} ({floor})" if floor else loc.name


def _location_address(bia: BiancaAssessment, which: str) -> str:
    loc = bia.main_location if which == "main" else bia.alt_location
    if not loc:
        return "—"
    parts = [p for p in (loc.address, loc.city, loc.province) if p]
    return ", ".join(parts) if parts else loc.name


def _step_title(role: str | None, cfg=None) -> str | None:
    if not role:
        return None
    if cfg is not None and role in getattr(cfg, "ROLE_TITLES", {}):
        return cfg.ROLE_TITLES[role]
    return SIGNOFF_SHORT_TITLES.get(role, role)


def _list_label_maps(cfg) -> dict[str, dict[str, str]]:
    """Build {list_key: {code: label}} from the BIA's configured list_items."""
    items_by_key = config.list_items(cfg.payload)
    return {
        key: {
            item["code"]: (item.get("label") or item["code"])
            for item in items
            if item.get("code") is not None
        }
        for key, items in items_by_key.items()
    }


def _list_label(
    label_maps: dict[str, dict[str, str]],
    key: str,
    code: str | None,
    default: str = "—",
) -> str:
    if not code:
        return default
    return label_maps.get(key, {}).get(code, code)


APPROVER_SUBJECTS = {
    "group_head": "Group Head",
    "acknowledged_by_group": "Group Head",
    "head_of": "Head of",
    "approved_by": "Head of",
    "bcm_head": "BCM Head",
    "received_by_bcm": "BCM Head",
    "bcm_reviewer": "BCM Reviewer",
}


def _approver_subject(role: str | None, cfg=None) -> str:
    if not role:
        return "Approver"
    if role in APPROVER_SUBJECTS:
        return APPROVER_SUBJECTS[role]
    title = _step_title(role, cfg) or role
    return title.split("(")[0].strip() or title


def _revision_state(bia: BiancaAssessment) -> str | None:
    """Distinguish Need Revision (rejected, no edit yet) vs In Revision (rejected, edited)."""
    if not bia.in_revision:
        return None
    rejected_times = [
        ev.created_at for ev in bia.events if ev.action == "rejected" and ev.created_at is not None
    ]
    if not rejected_times:
        return "need_revision"
    last_rejected = max(rejected_times)
    acted = any(
        ev.action in ("saved", "uploaded", "attached", "detached")
        and ev.created_at is not None
        and ev.created_at > last_rejected
        for ev in bia.events
    )
    if not acted and bia.updated_at is not None:
        acted = bia.updated_at > last_rejected + timedelta(seconds=2)
    return "in_revision" if acted else "need_revision"


def _is_escalated_bia(bia: BiancaAssessment, escalation_days: int, now) -> bool:
    if bia.status != "in_approval":
        return False
    pending_role = bia.pending_role or "group_head"
    signoff = next((s for s in bia.signoffs if s.role == pending_role), None)
    if signoff and signoff.escalated_at is not None:
        return True
    wait_since = (
        (signoff.pending_since if signoff and signoff.pending_since else None)
        or bia.submitted_at
        or bia.updated_at
        or now
    )
    return max(0, working_days_between(wait_since, now)) >= escalation_days


def _active_org_paths() -> set[tuple[str, str, str]]:
    """Active (directorate, sub_directorate, org_group) paths in DB, case-folded."""
    paths = lookups.organization_paths()
    return {
        (
            (d or "").strip().casefold(),
            (s or "").strip().casefold(),
            (g or "").strip().casefold(),
        )
        for d, s, g in db.session.execute(db.select(paths))
        if (g or "").strip()
    }


def _bia_group_missing(bia: BiancaAssessment, active_paths: set[tuple[str, str, str]]) -> bool:
    """True when a BIA's org path is no longer active/present in DB (deleted or renamed)."""
    path = (
        (bia.directorate or "").strip().casefold(),
        (bia.sub_directorate or "").strip().casefold(),
        (bia.org_group or "").strip().casefold(),
    )
    return not path[2] or path not in active_paths


def _std_status(
    bia: BiancaAssessment,
    cfg,
    *,
    escalation_days: int = ESCALATION_DAYS,
    now=None,
    expired: bool = False,
    days_left: int | None = None,
) -> tuple[str, str, str, str]:
    """Return `(status_group, status_group_label, status_detail, status_detail_label)`."""
    now = now or now_utc()
    if bia.status == "draft":
        rev = _revision_state(bia)
        if rev == "need_revision":
            return ("draft", "Draft", "need_revision", "Need Revision")
        if rev == "in_revision":
            return ("draft", "Draft", "in_revision", "In Revision")
        return ("draft", "Draft", "waiting_submission", "Waiting for Submission Task")

    if bia.status == "in_approval":
        if _is_escalated_bia(bia, escalation_days, now):
            return ("in_approval", "In Approval", "escalated", "Escalated")
        subj = _approver_subject(bia.pending_role, cfg)
        return ("in_approval", "In Approval", "waiting_approval", f"Waiting for Approval by {subj}")

    if bia.status == "cancelled":
        return ("final", "Final", "cancelled", "Cancelled")

    # Made invalid by an organization change (D19): not a running BIA of the Group any more.
    if bia.status == "invalid":
        return ("invalid", "Invalid", "invalid", "Invalid")

    # Final BIA
    if expired:
        return ("final", "Final", "expired", "Expired")
    if days_left is not None and days_left <= RENEWAL_HORIZON_DAYS:
        if days_left < 0:
            return ("in_renewal", "In Renewal", "overdue", "Overdue")
        if days_left <= 30:
            return ("in_renewal", "In Renewal", "due_30", "Due in 30 days")
        if days_left <= 60:
            return ("in_renewal", "In Renewal", "due_60", "Due in 60 days")
        return ("in_renewal", "In Renewal", "due_90", "Due in 90 days")
    return ("final", "Final", "full_approved", "Full Approved")


def _assessor_name(bia: BiancaAssessment | None) -> str | None:
    """Return who filled out the BIA (creator first, falling back to BCM Coordinator)."""
    if bia is None:
        return None
    if bia.created_by is not None:
        return bia.created_by.display_name or bia.created_by.username
    return bia.bcm_coordinator


def _ref_dict(
    bia: BiancaAssessment,
    reason: str,
    *,
    escalation_days: int = ESCALATION_DAYS,
    now=None,
    expired: bool = False,
    days_left: int | None = None,
) -> dict:
    cfg = config.load(bia)
    labels = _list_label_maps(cfg)
    a_date = _assessment_date(bia)
    f_date = _approved_date(bia)
    in_rev = bia.in_revision
    rev_state = _revision_state(bia)
    role = bia.pending_role if bia.status == "in_approval" else None
    raw_shortest = calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], cfg)
    s_group, s_group_lbl, s_detail, s_detail_lbl = _std_status(
        bia,
        cfg,
        escalation_days=escalation_days,
        now=now,
        expired=expired,
        days_left=days_left,
    )
    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "config_version": cfg.code,
        "period_year": a_date.year if a_date else local_today().year,
        "assessment_date": a_date.isoformat() if a_date else None,
        "reason": reason,
        "status": _status_ui(bia),
        "raw_status": bia.status,
        "is_returned": in_rev,
        "revision_state": rev_state,
        "status_group": s_group,
        "status_group_label": s_group_lbl,
        "status_detail": s_detail,
        "status_detail_label": s_detail_lbl,
        "current_signoff_role": role,
        "current_step_title": _step_title(role, cfg),
        "highest_category": calc.highest_category([fn.category for fn in bia.functions], cfg),
        "shortest_mtd": _list_label(labels, "dependency_mtd", raw_shortest, "") or None,
        "function_count": len(bia.functions),
        "approved_at": f_date.isoformat() if f_date else None,
        "created_at": bia.created_at.isoformat() if bia.created_at else None,
        "assessor": _assessor_name(bia),
    }


GROUP_STATUS_LABELS = {
    "approved": "Final",
    "in_signoff": "In approval",
    "need_revision": "Need revision",
    "in_revision": "In revision",
    "draft": "Draft",
    "not_started": "Not started",
}


def _group_status(approved_ref: dict | None, open_ref: dict | None) -> tuple[str, str]:
    if open_ref is not None:
        if open_ref.get("revision_state") in ("need_revision", "in_revision"):
            code = open_ref["revision_state"]
        elif open_ref.get("is_returned"):
            code = "in_revision"
        elif open_ref.get("status") == "in_signoff":
            code = "in_signoff"
        else:
            code = "draft"
        return code, GROUP_STATUS_LABELS[code]
    if approved_ref is not None:
        return "approved", GROUP_STATUS_LABELS["approved"]
    return "not_started", GROUP_STATUS_LABELS["not_started"]


def _serialize_user(u: User) -> dict:
    return {
        "id": u.id,
        "name": u.display_name or u.username,
        "job_title": u.job_title,
        "email": u.email,
        "org_level": u.org_level,
        "directorate": u.directorate,
        "sub_directorate": u.sub_directorate,
        "org_group": u.org_group,
        "roles": [r.name for r in u.roles],
    }


def _load_org_codes() -> dict[str, str]:
    """Map org_group names to their official Master Data Organization code."""
    rows = db.session.execute(
        db.select(OrganizationUnit.org_group, OrganizationUnit.code).where(
            OrganizationUnit.org_group != "",
            OrganizationUnit.code.is_not(None),
            OrganizationUnit.code != "",
        )
    )
    return {g.strip(): c.strip() for g, c in rows if g and c and c.strip()}


def _load_user_directory():
    """Load active `bianca.access` users indexed by group, D-1 directorate, and D-2 sub."""
    stmt = (
        db.select(User)
        .options(selectinload(User.roles))
        .where(
            User.is_active.is_(True),
            User.id.in_(rbac.users_with("bianca.access")),
        )
        .order_by(User.display_name, User.id)
    )
    by_group: dict[str, list[dict]] = defaultdict(list)
    by_dir: dict[str, list[dict]] = defaultdict(list)
    by_sub: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for u in db.session.scalars(stmt):
        item = _serialize_user(u)
        clean_g = (u.org_group or "").strip()
        clean_d = (u.directorate or "").strip()
        clean_s = (u.sub_directorate or "").strip()
        lvl = (u.org_level or "").strip().upper()
        if clean_g:
            by_group[clean_g].append(item)
        if lvl == "D-1" and clean_d:
            by_dir[clean_d].append(item)
        elif lvl == "D-2" and clean_s:
            by_sub[(clean_d, clean_s)].append(item)
    return by_group, by_dir, by_sub


def _directorate_users_for(
    directorate: str | None,
    sub_directorate: str | None,
    org_group: str,
    by_group: dict[str, list[dict]],
    by_dir: dict[str, list[dict]],
    by_sub: dict[tuple[str, str], list[dict]],
) -> list[dict]:
    clean_d = (directorate or "").strip()
    clean_s = (sub_directorate or "").strip()
    if not clean_d or clean_d == "—":
        return []
    existing_ids = {u["id"] for u in by_group.get(org_group, ())}
    out: list[dict] = []
    for candidate in (
        *(by_dir.get(clean_d, ()) if clean_d else ()),
        *(by_sub.get((clean_d, clean_s), ()) if clean_s and clean_s != "—" else ()),
    ):
        if candidate["id"] in existing_ids:
            continue
        existing_ids.add(candidate["id"])
        out.append(candidate)
    return out


def _load_group_rows(filters: Filters) -> list[dict]:
    """Read visible BIAs and active user groups, grouping them into one monitoring row per Group."""
    can_all = _can_monitor_all(filters.permissions)
    can_dir = _can_monitor_directorate(filters.permissions)
    user_dir = (filters.user.directorate or "").strip() if filters.user else ""
    query = db.select(BiancaAssessment)
    if not can_all:
        query = assessments.visible_to(
            query,
            filters.user,
            filters.permissions or [],
            include_directorate=can_dir,
        )
    bias = db.session.scalars(
        query.order_by(BiancaAssessment.created_at.desc(), BiancaAssessment.id.desc())
    ).all()

    by_group: dict[tuple[str, str, str], list[BiancaAssessment]] = defaultdict(list)
    for bia in bias:
        clean_d = (bia.directorate or "—").strip() or "—"
        clean_s = (bia.sub_directorate or "—").strip() or "—"
        g_name = (bia.org_group or "Unassigned Group").strip()
        by_group[(clean_d, clean_s, g_name)].append(bia)

    # Include active user groups that have no BIA yet when monitoring all or one's own directorate.
    if can_all or (can_dir and user_dir):
        paths = lookups.organization_paths()
        for d_name, s_name, g_name in db.session.execute(db.select(paths)):
            clean_d = (d_name or "—").strip() or "—"
            if not can_all and clean_d != user_dir:
                continue
            clean_s = (s_name or "—").strip() or "—"
            clean_g = (g_name or "").strip()
            if clean_g and (clean_d, clean_s, clean_g) not in by_group:
                by_group[(clean_d, clean_s, clean_g)] = []

    active_paths = _active_org_paths()
    users_by_org, dir_leaders, sub_leaders = _load_user_directory()
    org_codes = _load_org_codes()
    allowed_org_users = None if can_all else {k[2] for k in by_group.keys()}

    today = local_today()
    now = now_utc()
    escalation_days = int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS))
    rows: list[dict] = []
    sorted_keys = sorted(by_group.keys(), key=lambda k: (k[2].lower(), k[0].lower(), k[1].lower()))
    for seq, key in enumerate(sorted_keys, 1):
        directorate, sub_directorate, g_name = key
        group_bias = by_group[key]
        # Chronological order to assign 'new_group' to the first BIA and 'annual_review' after.
        chrono = list(reversed(group_bias))
        reasons: dict[int, str] = {}
        for idx, b in enumerate(chrono):
            reasons[b.id] = "new_group" if idx == 0 else "annual_review"

        approved_bia = next((b for b in group_bias if b.status == "final"), None)
        open_bia = next((b for b in group_bias if b.status in ("draft", "in_approval")), None)
        latest_bia = group_bias[0] if group_bias else None

        group_info = {
            "id": _group_id(g_name, directorate, sub_directorate),
            "code": org_codes.get(g_name) or _group_code(g_name, seq),
            "name": g_name,
            "directorate": directorate,
            "sub_directorate": sub_directorate,
            "main_building": _location_building(latest_bia, "main") if latest_bia else "—",
            "alt_building": _location_building(latest_bia, "alt") if latest_bia else "—",
        }

        approved_expired = bool(approved_bia and _bia_group_missing(approved_bia, active_paths))
        f_date = _approved_date(approved_bia) if approved_bia else None
        r_date = renewal_due(approved_bia) if (f_date and not approved_expired) else None
        days_left = (r_date - today).days if r_date else None
        bucket = _renewal_bucket(days_left)

        approved_ref = (
            _ref_dict(
                approved_bia,
                reasons[approved_bia.id],
                escalation_days=escalation_days,
                now=now,
                expired=approved_expired,
                days_left=days_left,
            )
            if approved_bia
            else None
        )
        open_ref = (
            _ref_dict(open_bia, reasons[open_bia.id], escalation_days=escalation_days, now=now)
            if open_bia
            else None
        )
        history_refs = []
        for b in group_bias:
            b_expired = bool(b.status == "final" and _bia_group_missing(b, active_paths))
            b_days_left = (
                days_left if (approved_bia and b.id == approved_bia.id and not b_expired) else None
            )
            history_refs.append(
                _ref_dict(
                    b,
                    reasons[b.id],
                    escalation_days=escalation_days,
                    now=now,
                    expired=b_expired,
                    days_left=b_days_left,
                )
            )
        g_status, g_status_label = _group_status(approved_ref, open_ref)

        assessor = _assessor_name(latest_bia)
        alt_coord = latest_bia.bcm_alternate if latest_bia else None

        group_users = (
            users_by_org.get(g_name, [])
            if (allowed_org_users is None or g_name in allowed_org_users)
            else []
        )
        directorate_users = (
            _directorate_users_for(
                directorate,
                sub_directorate,
                g_name,
                users_by_org,
                dir_leaders,
                sub_leaders,
            )
            if (allowed_org_users is None or g_name in allowed_org_users)
            else []
        )

        can_generate = bool(approved_ref and not approved_expired and open_ref is None)
        renewal_problem = None
        if (
            can_generate
            and approved_bia is not None
            and filters.user is not None
            and filters.permissions is not None
        ):
            can_generate = renewal.can_start(approved_bia, filters.user, filters.permissions)
        if can_generate:
            live_cfg = config.load()
            renewal_problem = windows.start_problem(
                live_cfg,
                "annual_review",
                directorate,
                sub_directorate,
                g_name,
                r_date,
                today,
            )
            if renewal_problem is not None:
                can_generate = False

        rows.append(
            {
                "group": group_info,
                "group_status": g_status,
                "group_status_label": g_status_label,
                "approved": approved_ref,
                "open": open_ref,
                "assessment_count": len(group_bias),
                "renewal_date": r_date.isoformat() if r_date else None,
                "days_left": days_left,
                "bucket": bucket,
                "assessor": assessor,
                "alt_coordinator": alt_coord,
                "group_users": group_users,
                "directorate_users": directorate_users,
                "can_generate": can_generate,
                "renewal_problem": renewal_problem,
                "history": history_refs,
            }
        )

    return rows


def _matches(row: dict, filters: Filters, renewals_only: bool = False) -> bool:
    g = row["group"]
    if filters.directorate and g["directorate"] != filters.directorate:
        return False
    if filters.sub_directorate and g["sub_directorate"] != filters.sub_directorate:
        return False
    if filters.org_group and g["name"] != filters.org_group:
        return False

    if filters.q:
        q = filters.q.lower().strip()
        hay = " ".join(
            str(x)
            for x in (
                g["name"],
                g["code"],
                g["directorate"],
                g["sub_directorate"],
                (row["approved"] or {}).get("ref_no"),
                (row["open"] or {}).get("ref_no"),
                row.get("assessor"),
                row.get("alt_coordinator"),
                *(u["name"] for u in row.get("group_users") or ()),
                *(u["name"] for u in row.get("directorate_users") or ()),
            )
            if x
        ).lower()
        if q not in hay:
            return False

    if filters.category:
        cat = (row["approved"] or row["open"] or {}).get("highest_category")
        if filters.category == "none" and cat is not None:
            return False
        if filters.category != "none" and cat != filters.category:
            return False

    if filters.reason:
        reasons = {r.get("reason") for r in (row["approved"], row["open"]) if r and r.get("reason")}
        if filters.reason not in reasons:
            return False

    if not renewals_only and filters.state:
        st = filters.state
        app_row = row["approved"]
        open_row = row["open"]
        if st in ("approved", "final") and not app_row:
            return False
        if st == "full_approved" and not (
            app_row and app_row.get("status_detail") == "full_approved"
        ):
            return False
        if st == "valid" and not (
            app_row and app_row.get("status_detail") != "expired" and row.get("bucket") != "overdue"
        ):
            return False
        if st == "in_renewal" and not (
            app_row and row.get("bucket") in ("overdue", "due_30", "due_60", "due_90")
        ):
            return False
        if st == "none" and app_row is not None:
            return False
        if st == "not_started" and (app_row is not None or open_row is not None):
            return False
        if st in ("in_signoff", "in_approval") and (
            not open_row or open_row["status"] != "in_signoff"
        ):
            return False
        if st == "waiting_approval" and (
            not open_row or open_row.get("status_detail") != "waiting_approval"
        ):
            return False
        if st == "escalated" and (not open_row or open_row.get("status_detail") != "escalated"):
            return False
        if st == "draft_group" and not (
            (open_row and open_row.get("status_group") == "draft") or (not open_row and not app_row)
        ):
            return False
        if st == "draft" and (
            not open_row or open_row["status"] != "draft" or open_row.get("is_returned")
        ):
            return False
        if st == "waiting_submission" and not (
            (open_row and open_row["status"] == "draft" and not open_row.get("is_returned"))
            or (not open_row and not app_row)
        ):
            return False
        if st == "need_revision" and (
            not open_row or open_row.get("revision_state") != "need_revision"
        ):
            return False
        if st == "in_revision" and (
            not open_row or open_row.get("revision_state") != "in_revision"
        ):
            return False
        if st == "returned" and (not open_row or not open_row.get("is_returned")):
            return False
        if st == "overdue" and not (app_row and row.get("bucket") == "overdue"):
            return False
        if st in ("due_soon", "due_30") and not (app_row and row.get("bucket") == "due_30"):
            return False
        if st == "due_60" and not (app_row and row.get("bucket") == "due_60"):
            return False
        if st == "due_90" and not (app_row and row.get("bucket") == "due_90"):
            return False
        if st == "expired" and not (app_row and app_row.get("status_detail") == "expired"):
            return False
        # Cancelled and invalid are terminal: a group matches when any BIA in its history
        # ended that way, the same rule the register's status counts use.
        if st in ("cancelled", "invalid") and not any(
            h.get("status_detail") == st for h in (row.get("history") or ())
        ):
            return False
        if st == "open" and not open_row:
            return False

    if filters.date_from or filters.date_to:
        dated = [
            r["assessment_date"]
            for r in (row["approved"], row["open"])
            if r and r.get("assessment_date")
        ]
        if not dated:
            return False
        ok = False
        for d_str in dated:
            d_val = date.fromisoformat(d_str)
            if filters.date_from and d_val < filters.date_from:
                continue
            if filters.date_to and d_val > filters.date_to:
                continue
            ok = True
            break
        if not ok:
            return False

    return True


def _paginate(items: list, page: int = 1, per_page: int = 20) -> dict:
    p = max(1, page or 1)
    pp = min(max(1, per_page or 20), 100)
    total = len(items)
    start = (p - 1) * pp
    return {
        "items": items[start : start + pp],
        "page": p,
        "per_page": pp,
        "total": total,
        "pages": max(1, (total + pp - 1) // pp) if total else 0,
    }


def org_values(filters: Filters) -> dict:
    rows = _load_group_rows(filters)
    directorates = sorted({r["group"]["directorate"] for r in rows if r["group"]["directorate"]})
    sub_dirs = sorted(
        {
            r["group"]["sub_directorate"]
            for r in rows
            if r["group"]["sub_directorate"]
            and (not filters.directorate or r["group"]["directorate"] == filters.directorate)
        }
    )
    groups = sorted(
        {
            r["group"]["name"]
            for r in rows
            if r["group"]["name"]
            and (not filters.directorate or r["group"]["directorate"] == filters.directorate)
            and (
                not filters.sub_directorate
                or r["group"]["sub_directorate"] == filters.sub_directorate
            )
        }
    )
    return {
        "directorates": directorates,
        "sub_directorates": sub_dirs,
        "groups": groups,
    }


def _build_bottlenecks(filters: Filters, allowed_group_ids: set[int]) -> list[dict]:
    now = now_utc()
    cfg = bianca_settings.get()
    org_codes = _load_org_codes()
    reminder_days = int(cfg.get("reminder_after_days", REMINDER_DAYS))
    escalation_days = int(cfg.get("escalate_after_days", ESCALATION_DAYS))
    rows = db.session.scalars(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.status == "in_approval")
        .order_by(BiancaAssessment.submitted_at.asc(), BiancaAssessment.id.asc())
    ).all()

    items: list[dict] = []
    for seq, bia in enumerate(rows, 1):
        g_name = (bia.org_group or "Unassigned Group").strip()
        d_name = (bia.directorate or "—").strip() or "—"
        s_name = (bia.sub_directorate or "—").strip() or "—"
        gid = _group_id(g_name, d_name, s_name)
        if gid not in allowed_group_ids:
            continue
        if filters.directorate and d_name != filters.directorate:
            continue
        if filters.sub_directorate and s_name != filters.sub_directorate:
            continue
        if filters.org_group and g_name != filters.org_group:
            continue
        if filters.date_from or filters.date_to:
            a_date = _assessment_date(bia)
            if a_date is None:
                continue
            if filters.date_from and a_date < filters.date_from:
                continue
            if filters.date_to and a_date > filters.date_to:
                continue
        bia_cfg = config.load(bia)
        if filters.category:
            cat = calc.highest_category([fn.category for fn in bia.functions], bia_cfg)
            if filters.category == "none" and cat is not None:
                continue
            if filters.category != "none" and cat != filters.category:
                continue
        pending_role = bia.pending_role or "group_head"
        signoff = next((s for s in bia.signoffs if s.role == pending_role), None)
        wait_since_dt = (
            (signoff.pending_since if signoff and signoff.pending_since else None)
            or bia.submitted_at
            or bia.updated_at
            or now
        )
        sub_dt = bia.submitted_at or wait_since_dt
        wait_days = max(0, working_days_between(wait_since_dt, now))
        total_days = max(0, working_days_between(sub_dt, now))
        reminders = signoff.reminders_sent if signoff else 0
        escalated_at = (
            signoff.escalated_at.date().isoformat() if signoff and signoff.escalated_at else None
        )
        if escalated_at or wait_days >= escalation_days:
            level = "escalated"
        elif reminders > 0 or wait_days >= reminder_days:
            level = "reminder"
        else:
            level = "ok"

        signer_name = signoff.name if signoff and signoff.name else None
        step_title = _step_title(pending_role, bia_cfg) or pending_role
        signer_title = signoff.designation if signoff and signoff.designation else step_title
        subj = _approver_subject(pending_role, bia_cfg)
        status_detail = "escalated" if level == "escalated" else "waiting_approval"
        status_detail_label = (
            "Escalated" if level == "escalated" else f"Waiting for Approval by {subj}"
        )
        items.append(
            {
                "id": bia.id,
                "ref_no": bia.ref_no,
                "group": {
                    "id": gid,
                    "code": org_codes.get(g_name) or _group_code(g_name, seq),
                    "name": g_name,
                    "directorate": bia.directorate or "—",
                    "sub_directorate": bia.sub_directorate or "—",
                    "main_building": _location_building(bia, "main"),
                    "alt_building": _location_building(bia, "alt"),
                },
                "step": pending_role,
                "step_title": step_title,
                "coordinator": bia.bcm_coordinator
                or (bia.created_by.display_name if bia.created_by else None),
                "signer": (
                    {"name": signer_name, "job_title": signer_title} if signer_name else None
                ),
                "waiting_since": wait_since_dt.date().isoformat(),
                "working_days_waiting": wait_days,
                "working_days_in_signoff": total_days,
                "reminders_sent": reminders,
                "escalated_at": escalated_at,
                "level": level,
                "status_group": "in_approval",
                "status_group_label": "In Approval",
                "status_detail": status_detail,
                "status_detail_label": status_detail_label,
            }
        )
    items.sort(key=lambda x: (-x["working_days_waiting"], x["id"]))
    return items


def _in_date_range(d_str: str | None, date_from: date | None, date_to: date | None) -> bool:
    if not date_from and not date_to:
        return True
    if not d_str:
        return False
    d_val = date.fromisoformat(d_str[:10])
    if date_from and d_val < date_from:
        return False
    if date_to and d_val > date_to:
        return False
    return True


def _overview_months(date_from: date | None, date_to: date | None, today: date) -> list[str]:
    if not date_from and not date_to:
        months: list[str] = []
        y, m = today.year, today.month
        for _ in range(12):
            months.append(f"{y:04d}-{m:02d}")
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        months.reverse()
        return months

    end_d = date_to or today
    if date_from:
        start_d = date_from
    else:
        y, m = end_d.year, end_d.month - 11
        while m <= 0:
            m += 12
            y -= 1
        start_d = date(y, m, 1)

    if start_d > end_d:
        return []

    months = []
    y, m = start_d.year, start_d.month
    while (y, m) <= (end_d.year, end_d.month):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months[-36:]


def _overview_by_assessments(
    filters: Filters,
    all_rows: list[dict],
    years_seen: set[int],
    today: date,
) -> dict:
    """Aggregate Overview KPIs, pie/bar/line charts based on individual BIA assessments."""
    items: list[dict] = []
    for r in all_rows:
        for h in r["history"]:
            if _assessment_matches(h, r, filters):
                items.append({**h, "group": r["group"]})

    drafts = 0
    need_revision = 0
    in_revision = 0
    in_signoff = 0
    waiting_approval = 0
    waiting_group_head = 0
    waiting_head_of = 0
    waiting_bcm_head = 0
    escalated_open = 0
    full_approved = 0
    expired_count = 0
    cancelled_count = 0
    invalid_count = 0
    overdue = 0
    due_30 = 0
    due_60 = 0
    due_90 = 0

    group_counts = {
        "draft": 0,
        "in_approval": 0,
        "final": 0,
        "in_renewal": 0,
        "invalid": 0,
    }
    by_category_map: dict[str, int] = {
        "Business Critical": 0,
        "Important": 0,
        "Others": 0,
        "none": 0,
    }

    for it in items:
        sg = it.get("status_group") or "draft"
        if sg in group_counts:
            group_counts[sg] += 1

        sd = it.get("status_detail")
        if sd == "waiting_submission":
            drafts += 1
        elif sd == "need_revision":
            need_revision += 1
        elif sd == "in_revision":
            in_revision += 1
        elif sd == "escalated":
            in_signoff += 1
            escalated_open += 1
        elif sd == "waiting_approval":
            in_signoff += 1
            waiting_approval += 1
            role = it.get("current_signoff_role") or ""
            if role in ("group_head", "acknowledged_by_group"):
                waiting_group_head += 1
            elif role in ("head_of", "approved_by"):
                waiting_head_of += 1
            else:
                waiting_bcm_head += 1
        elif sd == "full_approved":
            full_approved += 1
        elif sd == "expired":
            expired_count += 1
        elif sd == "cancelled":
            cancelled_count += 1
        elif sd == "invalid":
            invalid_count += 1
        elif sd == "overdue":
            overdue += 1
        elif sd == "due_30":
            due_30 += 1
        elif sd == "due_60":
            due_60 += 1
        elif sd == "due_90":
            due_90 += 1

        if it.get("raw_status") == "final":
            cat = it.get("highest_category") or "none"
            by_category_map[cat if cat in by_category_map else "none"] += 1

    months = _overview_months(filters.date_from, filters.date_to, today)
    month_counts = {k: 0 for k in months}
    for it in items:
        app_at = it.get("approved_at")
        if (
            app_at
            and app_at[:7] in month_counts
            and _in_date_range(app_at, filters.date_from, filters.date_to)
        ):
            month_counts[app_at[:7]] += 1

    assessed = sum(1 for it in items if it.get("raw_status") == "final")
    return {
        "basis": "assessments",
        "cards": {
            "assessments": len(items),
            "groups": len({it["group"]["id"] for it in items}),
            "assessed": assessed,
            "not_assessed": len(items) - assessed,
            "drafts": drafts,
            "waiting_submission": drafts,
            "need_revision": need_revision,
            "in_revision": in_revision,
            "returned": need_revision + in_revision,
            "in_signoff": in_signoff,
            "waiting_approval": waiting_approval,
            "waiting_group_head": waiting_group_head,
            "waiting_head_of": waiting_head_of,
            "waiting_bcm_head": waiting_bcm_head,
            "full_approved": full_approved,
            "expired": expired_count,
            "cancelled": cancelled_count,
            "invalid": invalid_count,
            "overdue_renewals": overdue,
            "due_30": due_30,
            "due_60": due_60,
            "due_90": due_90,
            "due_in_90_days": due_30 + due_60 + due_90,
            "business_critical": by_category_map["Business Critical"],
            "stuck_approvals": escalated_open,
        },
        "by_status_group": [
            {"group": "draft", "label": "Draft", "count": group_counts["draft"]},
            {"group": "in_approval", "label": "In Approval", "count": group_counts["in_approval"]},
            {"group": "final", "label": "Final", "count": group_counts["final"]},
            {"group": "in_renewal", "label": "In Renewal", "count": group_counts["in_renewal"]},
            {"group": "invalid", "label": "Invalid", "count": group_counts["invalid"]},
        ],
        "by_category": [
            {"category": cat, "groups": by_category_map[cat]}
            for cat in ("Business Critical", "Important", "Others", "none")
        ],
        "approved_per_month": [{"month": k, "assessments": month_counts[k]} for k in months],
        "available_years": sorted(years_seen, reverse=True),
        "escalation_days": int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS)),
    }


def overview(filters: Filters) -> dict:
    all_rows = _load_group_rows(filters)

    today = local_today()
    years_seen: set[int] = {today.year}
    for r in all_rows:
        for h in r["history"]:
            for key in ("assessment_date", "approved_at"):
                raw_d = h.get(key)
                if raw_d and len(raw_d) >= 4 and raw_d[:4].isdigit():
                    years_seen.add(int(raw_d[:4]))

    if filters.basis == "assessments":
        return _overview_by_assessments(filters, all_rows, years_seen, today)

    rows = [r for r in all_rows if _matches(r, filters)]

    drafts = 0
    need_revision = 0
    in_revision = 0
    in_signoff = 0
    waiting_approval = 0
    waiting_group_head = 0
    waiting_head_of = 0
    waiting_bcm_head = 0
    escalated_open = 0
    not_started_count = 0
    expired_count = 0
    cancelled_count = 0
    invalid_count = 0

    group_counts = {
        "draft": 0,
        "in_approval": 0,
        "final": 0,
        "in_renewal": 0,
    }

    for r in rows:
        for h in r["history"]:
            h_date = h.get("approved_at") or h.get("assessment_date")
            if not _in_date_range(h_date, filters.date_from, filters.date_to):
                continue
            if h.get("status_detail") == "expired":
                expired_count += 1
            elif h.get("status_detail") == "cancelled":
                cancelled_count += 1
            elif h.get("status_detail") == "invalid":
                invalid_count += 1

        op = r["open"]
        app = r["approved"]
        if op:
            rev = op.get("revision_state")
            if rev == "need_revision":
                need_revision += 1
                group_counts["draft"] += 1
            elif rev == "in_revision" or op.get("is_returned"):
                in_revision += 1
                group_counts["draft"] += 1
            elif op["status"] == "draft":
                drafts += 1
                group_counts["draft"] += 1
            elif op["status"] == "in_signoff":
                in_signoff += 1
                group_counts["in_approval"] += 1
                if op.get("status_detail") == "escalated":
                    escalated_open += 1
                else:
                    waiting_approval += 1
                    role = op.get("current_signoff_role") or ""
                    if role in ("group_head", "acknowledged_by_group"):
                        waiting_group_head += 1
                    elif role in ("head_of", "approved_by"):
                        waiting_head_of += 1
                    else:
                        waiting_bcm_head += 1
        elif app:
            if r.get("bucket") in ("overdue", "due_30", "due_60", "due_90"):
                group_counts["in_renewal"] += 1
            else:
                group_counts["final"] += 1
        else:
            not_started_count += 1
            group_counts["draft"] += 1

    by_category_map: dict[str, int] = {
        "Business Critical": 0,
        "Important": 0,
        "Others": 0,
        "none": 0,
    }
    for r in rows:
        if r["approved"]:
            cat = r["approved"].get("highest_category") or "none"
            by_category_map[cat if cat in by_category_map else "none"] += 1

    allowed_ids = {r["group"]["id"] for r in rows}
    b_rows = _build_bottlenecks(filters, allowed_ids)
    stuck = sum(1 for b in b_rows if b["level"] == "escalated")

    # Monthly approvals over the selected period (or last 12 months by default).
    months = _overview_months(filters.date_from, filters.date_to, today)
    month_counts = {k: 0 for k in months}
    for r in rows:
        for h in r["history"]:
            app_at = h.get("approved_at")
            if (
                app_at
                and app_at[:7] in month_counts
                and _in_date_range(app_at, filters.date_from, filters.date_to)
            ):
                month_counts[app_at[:7]] += 1

    existing_order = (
        "overdue",
        "due_30",
        "due_60",
        "due_90",
        "full_approved",
        "no_final",
        "not_started",
    )
    existing_counts = {k: 0 for k in existing_order}
    for r in rows:
        if r["approved"]:
            if r["approved"].get("status_detail") == "expired":
                continue
            b = r.get("bucket")
            if b == "overdue":
                existing_counts["overdue"] += 1
            elif b == "due_30":
                existing_counts["due_30"] += 1
            elif b == "due_60":
                existing_counts["due_60"] += 1
            elif b == "due_90":
                existing_counts["due_90"] += 1
            else:
                existing_counts["full_approved"] += 1
        elif r["open"]:
            existing_counts["no_final"] += 1
        else:
            existing_counts["not_started"] += 1

    open_order = (
        "escalated",
        "waiting_approval",
        "need_revision",
        "in_revision",
        "waiting_submission",
    )
    open_counts = {
        "escalated": escalated_open,
        "waiting_approval": waiting_approval,
        "need_revision": need_revision,
        "in_revision": in_revision,
        "waiting_submission": drafts,
    }

    by_existing_status = [
        {"status": key, "groups": existing_counts[key]}
        for key in sorted(
            existing_order,
            key=lambda k: (-existing_counts[k], existing_order.index(k)),
        )
    ]
    by_open_status = [
        {"status": key, "groups": open_counts[key]}
        for key in sorted(
            open_order,
            key=lambda k: (-open_counts[k], open_order.index(k)),
        )
    ]
    by_status_group = [
        {"group": "draft", "label": "Draft", "count": group_counts["draft"]},
        {"group": "in_approval", "label": "In Approval", "count": group_counts["in_approval"]},
        {"group": "final", "label": "Final", "count": group_counts["final"]},
        {"group": "in_renewal", "label": "In Renewal", "count": group_counts["in_renewal"]},
    ]

    return {
        "basis": "groups",
        "cards": {
            "groups": len(rows),
            "assessed": sum(1 for r in rows if r["approved"] is not None),
            "not_assessed": sum(1 for r in rows if r["approved"] is None),
            "drafts": drafts,
            "waiting_submission": drafts + not_started_count,
            "need_revision": need_revision,
            "in_revision": in_revision,
            "returned": need_revision + in_revision,
            "in_signoff": in_signoff,
            "waiting_approval": waiting_approval,
            "waiting_group_head": waiting_group_head,
            "waiting_head_of": waiting_head_of,
            "waiting_bcm_head": waiting_bcm_head,
            "full_approved": existing_counts["full_approved"],
            "expired": expired_count,
            "cancelled": cancelled_count,
            "invalid": invalid_count,
            "overdue_renewals": existing_counts["overdue"],
            "due_30": existing_counts["due_30"],
            "due_60": existing_counts["due_60"],
            "due_90": existing_counts["due_90"],
            "due_in_90_days": (
                existing_counts["due_30"] + existing_counts["due_60"] + existing_counts["due_90"]
            ),
            "business_critical": by_category_map["Business Critical"],
            "stuck_approvals": stuck,
        },
        "by_existing_status": by_existing_status,
        "by_open_status": by_open_status,
        "by_status_group": by_status_group,
        "by_category": [
            {"category": cat, "groups": by_category_map[cat]}
            for cat in ("Business Critical", "Important", "Others", "none")
        ],
        "approved_per_month": [{"month": k, "assessments": month_counts[k]} for k in months],
        "available_years": sorted(years_seen, reverse=True),
        "escalation_days": int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS)),
    }


def _renewal_state_matches(row: dict, state: str | None) -> bool:
    if not state:
        return True
    bucket = row.get("bucket")
    if state in ("due_soon", "due_30"):
        return bucket == "due_30"
    if state in ("overdue", "due_60", "due_90"):
        return bucket == state
    if state == "valid":
        return bucket in ("due_30", "due_60", "due_90")
    return state in ("in_renewal", "approved", "final")


def _bottleneck_state_matches(row: dict, state: str | None) -> bool:
    if not state:
        return True
    if state in ("waiting_approval", "escalated"):
        return row.get("status_detail") == state
    return state in ("in_signoff", "in_approval", "open")


def _sort_renewals(items: list[dict], sort_key: str | None, direction: str) -> list[dict]:
    if not sort_key:
        return sorted(items, key=lambda r: r["renewal_date"] or "9999-12-31")
    reverse = (direction or "asc").lower() == "desc"
    if sort_key == "days_left":
        with_val = [r for r in items if r.get("days_left") is not None]
        without_val = [r for r in items if r.get("days_left") is None]
        with_val.sort(key=lambda r: (r["days_left"], r["group"]["name"].lower()), reverse=reverse)
        return with_val + without_val
    return _sort_register(items, sort_key, direction)


def renewals(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "asc",
) -> dict:
    all_rows = _load_group_rows(filters)
    matching = [
        r
        for r in all_rows
        if r["approved"]
        and r["bucket"] in ("overdue", "due_30", "due_60", "due_90")
        and _matches(r, filters, renewals_only=True)
        and _renewal_state_matches(r, filters.state)
    ]
    counts = {
        "overdue": sum(1 for r in matching if r["bucket"] == "overdue"),
        "due_30": sum(1 for r in matching if r["bucket"] == "due_30"),
        "due_60": sum(1 for r in matching if r["bucket"] == "due_60"),
        "due_90": sum(1 for r in matching if r["bucket"] == "due_90"),
    }
    bucket_rows = (
        [r for r in matching if r["bucket"] == filters.bucket]
        if filters.bucket in ("overdue", "due_30", "due_60", "due_90")
        else matching
    )
    bucket_rows = _sort_renewals(bucket_rows, sort, direction)
    out = _paginate(bucket_rows, page, per_page)
    out["counts"] = counts
    return out


def _sort_register(items: list[dict], sort_key: str | None, direction: str) -> list[dict]:
    if not sort_key:
        return items
    reverse = (direction or "asc").lower() == "desc"
    if sort_key == "group":
        return sorted(
            items,
            key=lambda r: (r["group"]["name"].lower(), r["group"]["id"]),
            reverse=reverse,
        )
    if sort_key == "directorate":
        return sorted(
            items,
            key=lambda r: (
                (r["group"].get("directorate") or "").lower(),
                r["group"]["name"].lower(),
            ),
            reverse=reverse,
        )
    if sort_key == "sub_directorate":
        return sorted(
            items,
            key=lambda r: (
                (r["group"].get("sub_directorate") or "").lower(),
                r["group"]["name"].lower(),
            ),
            reverse=reverse,
        )
    if sort_key == "category":
        cat_order = {cat: idx for idx, cat in enumerate(c.BF_CATEGORIES)}
        return sorted(
            items,
            key=lambda r: (
                cat_order.get(
                    ((r.get("approved") or r.get("open") or {}).get("highest_category") or ""),
                    len(cat_order),
                ),
                r["group"]["name"].lower(),
            ),
            reverse=reverse,
        )
    if sort_key == "shortest_mtd":

        def _mtd_key(r: dict) -> tuple:
            mtd = (r.get("approved") or r.get("open") or {}).get("shortest_mtd")
            hrs = calc.mtd_hours(mtd) if mtd else None
            return (hrs is None, hrs if hrs is not None else 0.0, r["group"]["name"].lower())

        return sorted(items, key=_mtd_key, reverse=reverse)
    if sort_key in ("functions", "assessment_count"):

        def _count_key(r: dict) -> tuple:
            val = (
                r.get("assessment_count") or 0
                if sort_key == "assessment_count"
                else ((r.get("approved") or r.get("open") or {}).get("function_count") or 0)
            )
            return (val, r["group"]["name"].lower())

        return sorted(items, key=_count_key, reverse=reverse)
    if sort_key == "approved_at":
        with_val = [r for r in items if (r.get("approved") or {}).get("approved_at")]
        without_val = [r for r in items if not (r.get("approved") or {}).get("approved_at")]
        with_val.sort(
            key=lambda r: (r["approved"]["approved_at"], r["group"]["name"].lower()),
            reverse=reverse,
        )
        return with_val + without_val
    if sort_key == "renewal_date":
        with_val = [r for r in items if r.get("renewal_date")]
        without_val = [r for r in items if not r.get("renewal_date")]
        with_val.sort(
            key=lambda r: (r["renewal_date"], r["group"]["name"].lower()),
            reverse=reverse,
        )
        return with_val + without_val
    if sort_key == "group_status":
        return sorted(
            items,
            key=lambda r: ((r.get("group_status") or "").lower(), r["group"]["name"].lower()),
            reverse=reverse,
        )
    if sort_key == "open_status":
        return sorted(
            items,
            key=lambda r: (
                (
                    (r.get("open") or {}).get("revision_state")
                    or (r.get("open") or {}).get("status")
                    or ""
                ),
                r["group"]["name"].lower(),
            ),
            reverse=reverse,
        )
    if sort_key == "assessor":
        return sorted(
            items,
            key=lambda r: ((r.get("assessor") or "").lower(), r["group"]["name"].lower()),
            reverse=reverse,
        )
    return items


def _assessment_matches(item: dict, group_row: dict, filters: Filters) -> bool:
    """Filter an individual BIA assessment row in `All BIA` mode."""
    g = group_row["group"]
    if filters.directorate and g["directorate"] != filters.directorate:
        return False
    if filters.sub_directorate and g["sub_directorate"] != filters.sub_directorate:
        return False
    if filters.org_group and g["name"] != filters.org_group:
        return False
    if filters.q:
        needle = filters.q.lower()
        hay = [
            g["name"],
            g["code"],
            g["directorate"],
            g["sub_directorate"],
            item.get("ref_no") or "",
            item.get("assessor") or group_row.get("assessor") or "",
            group_row.get("alt_coordinator") or "",
            *(u["name"] for u in group_row.get("group_users") or ()),
            *(u["name"] for u in group_row.get("directorate_users") or ()),
        ]
        if not any(needle in v.lower() for v in hay if v):
            return False
    if filters.category:
        cat = item.get("highest_category")
        if filters.category == "none":
            if cat is not None:
                return False
        elif cat != filters.category:
            return False
    if filters.reason and item.get("reason") != filters.reason:
        return False
    if filters.date_from or filters.date_to:
        raw = item.get("assessment_date") or item.get("approved_at") or item.get("created_at")
        dt = date.fromisoformat(raw[:10]) if raw else None
        if dt is None:
            return False
        if filters.date_from and dt < filters.date_from:
            return False
        if filters.date_to and dt > filters.date_to:
            return False
    if filters.state:
        st = filters.state
        sg = item.get("status_group")
        sd = item.get("status_detail")
        if st in ("approved", "final") and item.get("raw_status") != "final":
            return False
        elif st == "final_group" and sg != "final":
            return False
        elif st == "full_approved" and sd != "full_approved":
            return False
        elif st == "expired" and sd != "expired":
            return False
        elif st == "cancelled" and sd != "cancelled":
            return False
        elif st == "invalid" and sd != "invalid":
            return False
        elif st == "in_renewal" and sg != "in_renewal":
            return False
        elif st == "overdue" and sd != "overdue":
            return False
        elif st in ("due_soon", "due_30") and sd != "due_30":
            return False
        elif st == "due_60" and sd != "due_60":
            return False
        elif st == "due_90" and sd != "due_90":
            return False
        elif st == "valid" and not (
            item.get("raw_status") == "final" and sd not in ("expired", "overdue")
        ):
            return False
        elif st == "draft_group" and sg != "draft":
            return False
        elif st in ("draft", "waiting_submission") and sd != "waiting_submission":
            return False
        elif st == "need_revision" and sd != "need_revision":
            return False
        elif st == "in_revision" and sd != "in_revision":
            return False
        elif st == "returned" and not item.get("is_returned"):
            return False
        elif st in ("in_signoff", "in_approval") and sg != "in_approval":
            return False
        elif st == "waiting_approval" and sd != "waiting_approval":
            return False
        elif st == "escalated" and sd != "escalated":
            return False
        elif st in ("none", "not_started"):
            return False
        elif st == "open" and item.get("raw_status") not in ("draft", "in_approval"):
            return False
    return True


def _build_assessment_rows(filters: Filters) -> list[dict]:
    all_rows = _load_group_rows(filters)
    items: list[dict] = []
    for r in all_rows:
        g = r["group"]
        is_latest_approved_id = (r["approved"] or {}).get("id")
        for h in r["history"]:
            if not _assessment_matches(h, r, filters):
                continue
            renewal_date = r["renewal_date"] if h["id"] == is_latest_approved_id else None
            days_left = r["days_left"] if h["id"] == is_latest_approved_id else None
            in_ren = h.get("status_group") == "in_renewal"
            bucket = r["bucket"] if (h["id"] == is_latest_approved_id and in_ren) else None
            items.append(
                {
                    **h,
                    "group": g,
                    "renewal_date": renewal_date,
                    "days_left": days_left,
                    "bucket": bucket,
                    "assessor": h.get("assessor") or r.get("assessor"),
                    "alt_coordinator": r.get("alt_coordinator"),
                }
            )
    return items


def _sort_assessments(items: list[dict], sort: str | None, direction: str) -> list[dict]:
    if not sort:
        return sorted(
            items,
            key=lambda x: (
                x.get("assessment_date") or x.get("created_at") or "",
                (x.get("ref_no") or "").lower(),
                x.get("id") or 0,
            ),
            reverse=True,
        )
    reverse = direction == "desc"

    cat_order = {cat: idx for idx, cat in enumerate(c.BF_CATEGORIES)}

    def key(item: dict):
        if sort == "ref_no":
            return (item.get("ref_no") or "").lower()
        if sort == "group":
            return (item["group"]["name"] or "").lower()
        if sort == "code":
            return (item["group"].get("code") or "").lower()
        if sort == "reason":
            return (item.get("reason") or "").lower()
        if sort == "current_step":
            return (item.get("current_step_title") or "").lower()
        if sort == "status":
            return (
                (item.get("status_group_label") or "").lower(),
                (item.get("status_detail_label") or "").lower(),
            )
        if sort == "directorate":
            return (item["group"].get("directorate") or "").lower()
        if sort == "sub_directorate":
            return (item["group"].get("sub_directorate") or "").lower()
        if sort == "category":
            return cat_order.get(item.get("highest_category") or "", len(cat_order))
        if sort == "shortest_mtd":
            hrs = calc.mtd_hours(item.get("shortest_mtd"))
            return hrs if hrs is not None else float("inf")
        if sort == "functions":
            return item.get("function_count") or 0
        if sort == "approved_at":
            return item.get("approved_at") or ""
        if sort == "renewal_date":
            return item.get("renewal_date") or ""
        if sort == "assessor":
            return (item.get("assessor") or "").lower()
        return item.get("created_at") or ""

    return sorted(items, key=key, reverse=reverse)


def assessments_list(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "asc",
) -> dict:
    """Return 1 row per individual BIA assessment (`All BIA` mode)."""
    rows = _sort_assessments(_build_assessment_rows(filters), sort, direction)
    return _paginate(rows, page, per_page)


def register(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "asc",
) -> dict:
    all_rows = _load_group_rows(filters)
    rows = _sort_register([r for r in all_rows if _matches(r, filters)], sort, direction)
    return _paginate(rows, page, per_page)


def _hierarchy_sort_key(row: dict) -> tuple:
    g = row["group"]
    d = (g.get("directorate") or "—").strip()
    s = (g.get("sub_directorate") or "—").strip()
    n = (g.get("name") or "").strip()
    return (d == "—", d.lower(), s == "—", s.lower(), n.lower())


def _is_returned_open(op: dict | None) -> bool:
    if not op:
        return False
    return bool(op.get("is_returned")) or op.get("revision_state") in (
        "in_revision",
        "need_revision",
    )


def _rollup_rows(rows: list[dict], bottlenecks_by_gid: dict[int, list[dict]]) -> dict:
    """Aggregate compliance coverage, alerts, open BIA counts, category & MTD for a slice."""
    status_counts = {
        "approved": 0,
        "renewal_due": 0,
        "due_soon": 0,
        "overdue": 0,
        "no_final": 0,
        "not_started": 0,
    }
    open_counts = {
        "total": 0,
        "in_signoff": 0,
        "draft": 0,
        "in_revision": 0,
        "need_revision": 0,
        "returned": 0,
        "longest_working_days": None,
    }
    alert_groups: dict[str, list[str]] = {
        "overdue": [],
        "returned": [],
        "stuck": [],
        "due_soon": [],
        "not_started": [],
    }

    categories: list[str | None] = []
    critical_count = 0
    important_count = 0
    others_count = 0
    best_mtd: tuple[float, str] | None = None
    fallback_mtd: str | None = None
    longest_wait: int | None = None

    for r in rows:
        gid = r["group"]["id"]
        gname = r["group"]["name"]
        app = r["approved"]
        op = r["open"]
        bucket = r.get("bucket")

        if app is not None:
            if app.get("status_detail") == "expired":
                status_counts["no_final"] += 1
            elif bucket == "overdue":
                status_counts["overdue"] += 1
                alert_groups["overdue"].append(gname)
            elif bucket == "due_30":
                status_counts["due_soon"] += 1
                alert_groups["due_soon"].append(gname)
            elif bucket in ("due_60", "due_90"):
                status_counts["renewal_due"] += 1
            else:
                status_counts["approved"] += 1
        elif op is not None:
            status_counts["no_final"] += 1
        else:
            status_counts["not_started"] += 1
            alert_groups["not_started"].append(gname)

        if op is not None:
            open_counts["total"] += 1
            if op.get("revision_state") == "need_revision":
                open_counts["need_revision"] += 1
                open_counts["returned"] += 1
                alert_groups["returned"].append(gname)
            elif _is_returned_open(op):
                open_counts["in_revision"] += 1
                open_counts["returned"] += 1
                alert_groups["returned"].append(gname)
            elif op["status"] == "draft":
                open_counts["draft"] += 1
            elif op["status"] == "in_signoff":
                open_counts["in_signoff"] += 1

        g_bots = bottlenecks_by_gid.get(gid) or []
        for b in g_bots:
            wd = b.get("working_days_waiting")
            if wd is not None and (longest_wait is None or wd > longest_wait):
                longest_wait = wd
        if any(b.get("level") == "escalated" for b in g_bots):
            alert_groups["stuck"].append(gname)

        rec = app or op
        if rec:
            cat = rec.get("highest_category")
            if cat:
                categories.append(cat)
                if cat == "Business Critical":
                    critical_count += 1
                elif cat == "Important":
                    important_count += 1
                else:
                    others_count += 1
            mtd = rec.get("shortest_mtd")
            if mtd:
                if fallback_mtd is None:
                    fallback_mtd = mtd
                hrs = calc.mtd_hours(mtd)
                if hrs is not None and (best_mtd is None or hrs < best_mtd[0]):
                    best_mtd = (hrs, mtd)

    open_counts["longest_working_days"] = longest_wait

    alert_meta = (
        ("overdue", "error"),
        ("returned", "error"),
        ("stuck", "error"),
        ("due_soon", "warning"),
        ("not_started", "neutral"),
    )
    alert_items = [
        {
            "key": key,
            "count": len(alert_groups[key]),
            "severity": sev,
            "groups": alert_groups[key],
        }
        for key, sev in alert_meta
        if alert_groups[key]
    ]
    alert_counts = {key: len(alert_groups[key]) for key, _ in alert_meta}
    alert_counts["total"] = sum(alert_counts.values())

    if alert_counts["overdue"] or alert_counts["returned"] or alert_counts["stuck"]:
        severity = "error"
    elif alert_counts["due_soon"]:
        severity = "warning"
    else:
        severity = "ok"

    total = len(rows)
    valid_final = (
        status_counts["approved"] + status_counts["renewal_due"] + status_counts["due_soon"]
    )
    total_final = valid_final + status_counts["overdue"]

    return {
        "group_count": total,
        "group_ids": [r["group"]["id"] for r in rows],
        "coverage": {
            "valid_final": valid_final,
            "total_final": total_final,
            "total": total,
            "pct": round((valid_final / total) * 100) if total else 0,
            "approved": status_counts["approved"] + status_counts["renewal_due"],
            "due_soon": status_counts["due_soon"],
            "overdue": status_counts["overdue"],
            "no_final": status_counts["no_final"] + status_counts["not_started"],
        },
        "status_counts": status_counts,
        "open_counts": open_counts,
        "alerts": alert_items,
        "alert_counts": alert_counts,
        "needs_attention": alert_counts["total"] > 0,
        "severity": severity,
        "highest_category": calc.highest_category(categories),
        "critical_count": critical_count,
        "category_counts": {
            "critical": critical_count,
            "important": important_count,
            "others": others_count,
        },
        "shortest_mtd": best_mtd[1] if best_mtd else fallback_mtd,
    }


def _directorate_sort_key(item: dict, sort: str) -> tuple:
    name = item["name"]
    is_unassigned = name == "—"
    ac = item["alert_counts"]
    if sort == "name":
        return (is_unassigned, name.lower())
    if sort == "groups":
        return (-item["group_count"], is_unassigned, name.lower())
    return (
        -ac["overdue"],
        -ac["returned"],
        -ac["stuck"],
        -ac["due_soon"],
        -ac["not_started"],
        is_unassigned,
        name.lower(),
    )


def _group_urgency_key(row: dict, bottlenecks_by_gid: dict[int, list[dict]]) -> tuple:
    gid = row["group"]["id"]
    app = row["approved"]
    op = row["open"]
    bucket = row.get("bucket")
    g_bots = bottlenecks_by_gid.get(gid) or []
    is_overdue = 1 if (app and bucket == "overdue") else 0
    is_returned = 1 if _is_returned_open(op) else 0
    is_stuck = 1 if any(b.get("level") == "escalated" for b in g_bots) else 0
    is_due_soon = 1 if (app and bucket == "due_30") else 0
    is_not_started = 1 if (app is None and op is None) else 0
    return (
        -is_overdue,
        -is_returned,
        -is_stuck,
        -is_due_soon,
        -is_not_started,
        row["group"]["name"].lower(),
    )


def _build_needs_action(rows: list[dict], bottlenecks_by_gid: dict[int, list[dict]]) -> list[dict]:
    """Build prioritized actionable items across a Directorate for the Needs Action panel."""
    items: list[dict] = []
    priority_order = {"overdue": 0, "returned": 1, "stuck": 2, "due_soon": 3, "not_started": 4}

    for r in rows:
        g = r["group"]
        gid = g["id"]
        app = r["approved"]
        op = r["open"]
        bucket = r.get("bucket")
        days_left = r.get("days_left")
        sub_name = g.get("sub_directorate") or "—"

        if app and bucket == "overdue":
            overdue_days = abs(days_left) if days_left is not None else None
            summary = (
                f"Final BIA expired {overdue_days} day{'s' if overdue_days != 1 else ''} ago"
                if overdue_days is not None
                else "Final BIA overdue for annual review"
            )
            items.append(
                {
                    "kind": "overdue",
                    "severity": "error",
                    "group_id": gid,
                    "group_name": g["name"],
                    "sub_directorate": sub_name,
                    "bia_id": op["id"] if op else app["id"],
                    "ref_no": app.get("ref_no"),
                    "approved_id": app["id"],
                    "open_id": op["id"] if op else None,
                    "open_ref_no": op.get("ref_no") if op else None,
                    "can_generate": bool(r.get("can_generate")),
                    "can_remind_renewal": True,
                    "can_remind_approval": False,
                    "days": overdue_days,
                    "summary": summary,
                }
            )
        elif app and bucket == "due_30":
            summary = (
                f"Final BIA expires in {days_left} day{'s' if days_left != 1 else ''}"
                if days_left is not None
                else "Final BIA due soon for renewal"
            )
            items.append(
                {
                    "kind": "due_soon",
                    "severity": "warning",
                    "group_id": gid,
                    "group_name": g["name"],
                    "sub_directorate": sub_name,
                    "bia_id": op["id"] if op else app["id"],
                    "ref_no": app.get("ref_no"),
                    "approved_id": app["id"],
                    "open_id": op["id"] if op else None,
                    "open_ref_no": op.get("ref_no") if op else None,
                    "can_generate": bool(r.get("can_generate")),
                    "can_remind_renewal": True,
                    "can_remind_approval": False,
                    "days": days_left,
                    "summary": summary,
                }
            )

        if op and _is_returned_open(op):
            items.append(
                {
                    "kind": "returned",
                    "severity": "error",
                    "group_id": gid,
                    "group_name": g["name"],
                    "sub_directorate": sub_name,
                    "bia_id": op["id"],
                    "ref_no": op.get("ref_no"),
                    "approved_id": app["id"] if app else None,
                    "open_id": op["id"],
                    "open_ref_no": op.get("ref_no"),
                    "can_generate": False,
                    "can_remind_renewal": False,
                    "can_remind_approval": False,
                    "days": None,
                    "summary": f"{op.get('ref_no') or 'Open BIA'} returned for revision",
                }
            )

        for b in bottlenecks_by_gid.get(gid) or []:
            if b.get("level") == "escalated":
                wd = b.get("working_days_waiting")
                step_title = b.get("step_title") or b.get("step") or "Approval"
                items.append(
                    {
                        "kind": "stuck",
                        "severity": "error",
                        "group_id": gid,
                        "group_name": g["name"],
                        "sub_directorate": sub_name,
                        "bia_id": b["id"],
                        "ref_no": b.get("ref_no"),
                        "approved_id": app["id"] if app else None,
                        "open_id": b["id"],
                        "open_ref_no": b.get("ref_no"),
                        "can_generate": False,
                        "can_remind_renewal": False,
                        "can_remind_approval": True,
                        "days": wd,
                        "summary": (
                            f"{b.get('ref_no') or 'BIA'} waiting {wd} working day"
                            f"{'s' if wd != 1 else ''} at {step_title}"
                        ),
                    }
                )

        if app is None and op is None:
            items.append(
                {
                    "kind": "not_started",
                    "severity": "neutral",
                    "group_id": gid,
                    "group_name": g["name"],
                    "sub_directorate": sub_name,
                    "bia_id": None,
                    "ref_no": None,
                    "approved_id": None,
                    "open_id": None,
                    "open_ref_no": None,
                    "can_generate": False,
                    "can_remind_renewal": False,
                    "can_remind_approval": False,
                    "days": None,
                    "summary": "No BIA submitted yet",
                }
            )

    items.sort(
        key=lambda x: (
            priority_order.get(x["kind"], 99),
            -(x["days"] or 0) if x["kind"] in ("overdue", "stuck") else (x["days"] or 9999),
            x["group_name"].lower(),
        )
    )
    return items


def _bottlenecks_by_group(filters: Filters, rows: list[dict]) -> dict[int, list[dict]]:
    allowed_ids = {r["group"]["id"] for r in rows}
    by_gid: dict[int, list[dict]] = defaultdict(list)
    for b in _build_bottlenecks(filters, allowed_ids):
        if _bottleneck_state_matches(b, filters.state):
            by_gid[b["group"]["id"]].append(b)
    return by_gid


def directorates(
    filters: Filters,
    sort: str = "urgent",
    attention_only: bool = False,
    page: int = 1,
    per_page: int = 50,
) -> dict:
    """List Directorates with compliance rollups, alert chips, and urgency sorting."""
    all_rows = _load_group_rows(filters)
    rows = [r for r in all_rows if _matches(r, filters)]
    bots = _bottlenecks_by_group(filters, rows)

    by_dir: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        d_name = (r["group"].get("directorate") or "—").strip() or "—"
        by_dir[d_name].append(r)

    dir_items: list[dict] = []
    for d_name, d_rows in by_dir.items():
        subs = {(r["group"].get("sub_directorate") or "—").strip() or "—" for r in d_rows}
        rollup = _rollup_rows(d_rows, bots)
        dir_items.append(
            {
                "name": d_name,
                "sub_directorate_count": len(subs),
                **rollup,
            }
        )

    sort_key = sort if sort in ("urgent", "name", "groups") else "urgent"
    dir_items.sort(key=lambda item: _directorate_sort_key(item, sort_key))

    all_dir_count = len(dir_items)
    attention_dir_count = sum(1 for d in dir_items if d["needs_attention"])
    filtered_items = [d for d in dir_items if d["needs_attention"]] if attention_only else dir_items

    out = _paginate(filtered_items, page, per_page)
    out["total_directorates"] = all_dir_count
    out["total_groups"] = sum(d["group_count"] for d in filtered_items)
    out["attention_directorates"] = attention_dir_count
    overall = _rollup_rows(rows, bots)
    out["summary"] = {
        "total_groups": overall["group_count"],
        "valid_final": overall["coverage"]["valid_final"],
        "overdue": overall["alert_counts"]["overdue"],
        "returned": overall["alert_counts"]["returned"],
        "stuck": overall["alert_counts"]["stuck"],
        "due_soon": overall["alert_counts"]["due_soon"],
        "not_started": overall["alert_counts"]["not_started"],
        "as_of": local_today().isoformat(),
    }
    out["escalation_days"] = int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS))
    return out


def directorate_detail(
    name: str,
    filters: Filters,
    sort: str = "urgent",
    attention_only: bool = False,
) -> dict:
    """Detail view for one Directorate: KPI rollup, Needs Action panel, and Sub-Directorates."""
    target = (name or "").strip() or "—"
    # Build switcher list using the caller's filters minus directorate/sub_directorate/org_group
    # so Prev/Next and Switch Directorate match the List page order.
    switcher_filters = Filters(
        q=filters.q,
        category=filters.category,
        state=filters.state,
        reason=filters.reason,
        date_from=filters.date_from,
        date_to=filters.date_to,
        directorate=None,
        sub_directorate=None,
        org_group=None,
        bucket=filters.bucket,
        user=filters.user,
        permissions=filters.permissions,
    )
    all_rows = _load_group_rows(switcher_filters)
    switcher_rows = [r for r in all_rows if _matches(r, switcher_filters)]
    all_bots = _bottlenecks_by_group(switcher_filters, switcher_rows)

    by_dir_switch: dict[str, list[dict]] = defaultdict(list)
    for r in switcher_rows:
        d_name = (r["group"].get("directorate") or "—").strip() or "—"
        by_dir_switch[d_name].append(r)

    switcher_raw: list[dict] = []
    for d_name, d_rows in by_dir_switch.items():
        r_up = _rollup_rows(d_rows, all_bots)
        switcher_raw.append({"name": d_name, **r_up})

    sort_key = sort if sort in ("urgent", "name", "groups") else "urgent"
    switcher_raw.sort(key=lambda item: _directorate_sort_key(item, sort_key))
    if attention_only:
        switcher_raw = [d for d in switcher_raw if d["needs_attention"] or d["name"] == target]
    switcher_list = [
        {
            "name": d["name"],
            "group_count": d["group_count"],
            "severity": d["severity"],
            "needs_attention": d["needs_attention"],
        }
        for d in switcher_raw
    ]

    # Now filter rows strictly for this Directorate + active sub/search/state/category filters.
    dir_rows = [
        r
        for r in all_rows
        if ((r["group"].get("directorate") or "—").strip() or "—") == target
        and _matches(r, filters)
    ]
    # Also compute unfiltered-by-local-state counts for this Directorate so KPI tiles work cleanly.
    base_filters = Filters(
        date_from=filters.date_from,
        date_to=filters.date_to,
        user=filters.user,
        permissions=filters.permissions,
    )
    base_dir_rows = [
        r
        for r in all_rows
        if ((r["group"].get("directorate") or "—").strip() or "—") == target
        and _matches(r, base_filters)
    ]
    dir_bots = _bottlenecks_by_group(filters, dir_rows)
    base_bots = _bottlenecks_by_group(base_filters, base_dir_rows)

    by_sub: dict[str, list[dict]] = defaultdict(list)
    for r in dir_rows:
        s_name = (r["group"].get("sub_directorate") or "—").strip() or "—"
        by_sub[s_name].append(r)

    sub_items: list[dict] = []
    for s_name, s_rows in by_sub.items():
        s_rows_sorted = sorted(s_rows, key=lambda r: _group_urgency_key(r, dir_bots))
        enriched_groups = []
        for r in s_rows_sorted:
            g_bots = dir_bots.get(r["group"]["id"]) or []
            enriched_groups.append(
                {
                    **r,
                    "stuck_approval": any(b.get("level") == "escalated" for b in g_bots),
                }
            )
        sub_rollup = _rollup_rows(s_rows_sorted, dir_bots)
        sub_items.append(
            {
                "name": s_name,
                **sub_rollup,
                "groups": enriched_groups,
            }
        )
    sub_items.sort(key=lambda item: _directorate_sort_key(item, "urgent"))

    summary = _rollup_rows(dir_rows, dir_bots)
    summary["sub_directorate_count"] = len(sub_items)

    base_summary = _rollup_rows(base_dir_rows, base_bots)
    base_summary["sub_directorate_count"] = len(
        {(r["group"].get("sub_directorate") or "—").strip() or "—" for r in base_dir_rows}
    )

    return {
        "name": target,
        "exists": bool(base_dir_rows),
        "summary": summary,
        "base_summary": base_summary,
        "needs_action": _build_needs_action(dir_rows, dir_bots),
        "sub_directorates": sub_items,
        "directorates": switcher_list,
        "escalation_days": int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS)),
    }


def group_history(group_id: int, filters: Filters, page: int = 1, per_page: int = 20) -> dict:
    all_rows = _load_group_rows(filters)
    row = next((r for r in all_rows if r["group"]["id"] == group_id), None)
    if not row:
        return _paginate([], page, per_page)
    latest_final_id = row["approved"]["id"] if row["approved"] else None
    items = [
        {
            "id": h["id"],
            "ref_no": h["ref_no"],
            "reason": h["reason"],
            "status": h["status"],
            "is_returned": h.get("is_returned", False),
            "revision_state": h.get("revision_state"),
            "status_group": h.get("status_group"),
            "status_group_label": h.get("status_group_label"),
            "status_detail": h.get("status_detail"),
            "status_detail_label": h.get("status_detail_label"),
            "assessment_date": h["assessment_date"],
            "approved_at": h["approved_at"],
            "highest_category": h["highest_category"],
            "shortest_mtd": h["shortest_mtd"],
            "function_count": h["function_count"],
            "assessor": h.get("assessor") or row["assessor"],
            "alt_coordinator": row["alt_coordinator"],
            "mark": (
                "current"
                if h["status"] == "approved" and h["id"] == latest_final_id
                else ("replaced" if h["status"] == "approved" else None)
            ),
        }
        for h in row["history"]
    ]
    return _paginate(items, page, per_page)


def _sort_bottlenecks(items: list[dict], sort_key: str | None, direction: str) -> list[dict]:
    if not sort_key:
        return items
    reverse = (direction or "asc").lower() == "desc"
    if sort_key in ("working_days_waiting", "working_days_in_signoff", "reminders_sent"):
        return sorted(items, key=lambda x: (x.get(sort_key) or 0, x["id"]), reverse=reverse)
    if sort_key in ("waiting_since", "escalated_at"):
        # Keep missing dates at the end regardless of sort direction.
        with_val = [x for x in items if x.get(sort_key)]
        without_val = [x for x in items if not x.get(sort_key)]
        with_val.sort(key=lambda x: (x[sort_key], x["id"]), reverse=reverse)
        return with_val + without_val
    if sort_key == "group":
        return sorted(items, key=lambda x: (x["group"]["name"].lower(), x["id"]), reverse=reverse)
    if sort_key in ("ref_no", "step_title"):
        return sorted(
            items, key=lambda x: ((x.get(sort_key) or "").lower(), x["id"]), reverse=reverse
        )
    return items


def _filtered_bottlenecks(filters: Filters, all_rows: list[dict] | None = None) -> list[dict]:
    rows = all_rows if all_rows is not None else _load_group_rows(filters)
    allowed_ids = {r["group"]["id"] for r in rows if _matches(r, filters, renewals_only=True)}
    return [
        b
        for b in _build_bottlenecks(filters, allowed_ids)
        if _bottleneck_state_matches(b, filters.state)
    ]


def bottlenecks(
    filters: Filters,
    page: int = 1,
    per_page: int = 20,
    sort: str | None = None,
    direction: str = "asc",
) -> dict:
    b_rows = _filtered_bottlenecks(filters)
    items = _sort_bottlenecks(b_rows, sort, direction)
    return _paginate(items, page, per_page)


def step_averages(filters: Filters) -> dict:
    all_rows = _load_group_rows(filters)
    b_rows = _filtered_bottlenecks(filters, all_rows)
    by_role: dict[str, list[int]] = defaultdict(list)
    for b in b_rows:
        by_role[b["step"]].append(b["working_days_waiting"])

    # Also include completed signoff durations matching the active monitoring filters.
    signoff_stmt = db.select(BiancaSignoff).where(BiancaSignoff.status == "approved")
    matching_bia_ids = {
        h["id"]
        for r in all_rows
        for h in r["history"]
        if h.get("id") and _assessment_matches(h, r, filters)
    }
    if matching_bia_ids:
        signoff_stmt = signoff_stmt.where(BiancaSignoff.assessment_id.in_(matching_bia_ids))
    else:
        signoff_stmt = signoff_stmt.where(db.false())
    signoff_rows = db.session.scalars(signoff_stmt).all()
    for s in signoff_rows:
        if s.pending_since and s.decided_at:
            days = max(0, working_days_between(s.pending_since, s.decided_at))
            by_role[s.role].append(days)

    active_cfg = config.load()
    approver_roles = [
        step["code"]
        for step in getattr(active_cfg, "SIGNOFF_STEPS", ())
        if step["code"] != "bcm_coordinator"
        and (step.get("required", True) or step["code"] in by_role)
    ] or list(c.APPROVER_ROLES)
    items = []
    for role in approver_roles:
        waits = by_role.get(role, [])
        avg = round(sum(waits) / len(waits), 1) if waits else None
        items.append(
            {
                "step": role,
                "step_title": _step_title(role, active_cfg) or role,
                "approvals": len(waits),
                "average_working_days": avg,
            }
        )
    return {"items": items}


def generate_renewals(
    source_ids: list[int],
    actor: User,
    permissions: list[str] | None = None,
    commit: bool = True,
) -> dict:
    """Clone each selected final BIA into a new draft BIA for its review (renewal.py): owned by
    the final BIA's owner, linked to it. With `permissions`, only the BIAs `actor` may renew."""
    from . import renewal

    created = []
    skipped = []
    refused = []
    today = local_today()

    for source_id in source_ids:
        src = db.session.get(BiancaAssessment, source_id)
        if src is None:
            refused.append({"id": source_id, "ref_no": None, "reason": "BIA not found."})
            continue
        if src.status != "final":
            refused.append(
                {
                    "id": src.id,
                    "ref_no": src.ref_no,
                    "group": src.org_group,
                    "reason": "Only a final BIA can be renewed.",
                }
            )
            continue
        if permissions is not None and not renewal.can_start(src, actor, permissions):
            refused.append(
                {
                    "id": src.id,
                    "ref_no": src.ref_no,
                    "group": src.org_group,
                    "reason": "Only a BIA of your own Group can be renewed.",
                }
            )
            continue

        open_existing = renewal.open_draft_of_group(src)
        if open_existing is not None:
            ref_label = open_existing.ref_no or "A BIA"
            skipped.append(
                {
                    "id": src.id,
                    "ref_no": src.ref_no,
                    "group": src.org_group or "—",
                    "reason": f"{ref_label} is already open for {src.org_group}.",
                }
            )
            continue
        # One BIA a Group a period (period.py): the final BIA may be this period's.
        org = (src.directorate, src.sub_directorate, src.org_group)
        if taken := period.problem(org, period.upcoming(org, today, is_renewal=True)):
            skipped.append(
                {"id": src.id, "ref_no": src.ref_no, "group": src.org_group or "—", "reason": taken}
            )
            continue

        live_cfg = config.load()
        win_problem = windows.start_problem(
            live_cfg,
            "annual_review",
            src.directorate,
            src.sub_directorate,
            src.org_group,
            renewal.due_date(src),
            today,
        )
        if win_problem is not None:
            refused.append(
                {
                    "id": src.id,
                    "ref_no": src.ref_no,
                    "group": src.org_group,
                    "reason": win_problem,
                }
            )
            continue

        draft = BiancaAssessment(
            ref_no=assessments.next_ref_no(today),
            directorate=src.directorate,
            sub_directorate=src.sub_directorate,
            org_group=src.org_group,
            group_description=src.group_description,
            main_location_id=src.main_location_id,
            main_location_mode=src.main_location_mode,
            main_floor=src.main_floor,
            alt_location_id=src.alt_location_id,
            alt_location_mode=src.alt_location_mode,
            alt_floor=src.alt_floor,
            recovery_strategy=src.recovery_strategy,
            bcm_coordinator_id=src.bcm_coordinator_id,
            bcm_alternate_id=src.bcm_alternate_id,
            bcm_coordinator=src.bcm_coordinator,
            bcm_coordinator_nik=src.bcm_coordinator_nik,
            bcm_coordinator_phone=src.bcm_coordinator_phone,
            bcm_coordinator_phone_2=src.bcm_coordinator_phone_2,
            bcm_coordinator_email=src.bcm_coordinator_email,
            bcm_alternate=src.bcm_alternate,
            bcm_alternate_nik=src.bcm_alternate_nik,
            bcm_alternate_phone=src.bcm_alternate_phone,
            bcm_alternate_phone_2=src.bcm_alternate_phone_2,
            bcm_alternate_email=src.bcm_alternate_email,
            ra_considers_bc=src.ra_considers_bc,
            ra_tools=src.ra_tools,
            ra_controls_included=src.ra_controls_included,
            ra_justification=src.ra_justification,
            staff_senior=src.staff_senior,
            staff_middle=src.staff_middle,
            staff_manager=src.staff_manager,
            staff_non_staff=src.staff_non_staff,
            staff_others=src.staff_others,
            staff_others_note=src.staff_others_note,
            config_version_id=(
                config.active_version().id if config.active_version() else src.config_version_id
            ),
            personnel_counts=assessments.staff_counts(src),
            personnel_notes=(
                dict(src.personnel_notes)
                if src.personnel_notes is not None
                else ({"staff_others": src.staff_others_note} if src.staff_others_note else {})
            ),
            signoff_users=dict(src.signoff_users) if src.signoff_users else None,
            ra_completed=src.ra_completed,
            loss_formula=src.loss_formula,
            justification_regulatory=src.justification_regulatory,
            justification_customer=src.justification_customer,
            justification_rto=src.justification_rto,
            justification_dependency=src.justification_dependency,
            status="draft",
            input_method="web",
            created_by_id=renewal.owner_for(src, actor).id,
            updated_by_id=actor.id,
        )
        if src.coordinator_user is not None and src.coordinator_user.is_active:
            draft.bcm_coordinator_id = src.coordinator_user.id
            assessments.copy_person(draft, "bcm_coordinator", src.coordinator_user)
        elif not src.bcm_coordinator and actor is not None:
            if actor.is_active:
                draft.bcm_coordinator_id = actor.id
            assessments.copy_person(draft, "bcm_coordinator", actor)
        if src.alternate_user is not None and src.alternate_user.is_active:
            draft.bcm_alternate_id = src.alternate_user.id
            assessments.copy_person(draft, "bcm_alternate", src.alternate_user)
        # Every Alternate of the BIA renewed, as the directory has them now (a user no longer
        # active is left out).
        draft.alternates = assessments.copied_alternates(src)
        assessments.sync_alternate_columns(draft)
        draft.renewal_of = src
        windows.stamp(
            draft,
            windows.check_start(
                live_cfg, draft, is_renewal=True, reason_override="annual_review", today=today
            ),
        )
        db.session.add(draft)
        db.session.flush()

        for fn in src.functions:
            new_fn = BiancaFunction(
                assessment_id=draft.id,
                seq=fn.seq,
                name=fn.name,
                lookup_master_id=fn.lookup_master_id,
                loss=list(fn.loss) if fn.loss else None,
                regulatory_scores=list(fn.regulatory_scores) if fn.regulatory_scores else None,
                customer_scores=list(fn.customer_scores) if fn.customer_scores else None,
                suggested_mtd=fn.suggested_mtd,
                expected_mtd=fn.expected_mtd,
                category=fn.category,
                planned_capacity=fn.planned_capacity,
                total_staff=fn.total_staff,
                staff_required=fn.staff_required,
                recovery_level=fn.recovery_level,
                prioritization_strategy=fn.prioritization_strategy,
                outstanding_strategy=fn.outstanding_strategy,
                alt_site_strategy=fn.alt_site_strategy,
                seats_current=fn.seats_current,
                seats_required=fn.seats_required,
                res_pc=fn.res_pc,
                res_phone=fn.res_phone,
                res_fax=fn.res_fax,
                res_copier=fn.res_copier,
                res_others=fn.res_others,
                vital_record=fn.vital_record,
                vital_record_location=fn.vital_record_location,
                description=fn.description,
                frequency=fn.frequency,
                critical_timings=fn.critical_timings,
                critical_activity=fn.critical_activity,
            )
            db.session.add(new_fn)
            db.session.flush()
            for it in fn.it_dependencies:
                db.session.add(
                    BiancaItDependency(
                        function_id=new_fn.id,
                        seq=it.seq,
                        application_id=it.application_id,
                        application_name=it.application_name,
                        is_other=it.is_other,
                        rto=it.rto,
                        rpo=it.rpo,
                        workaround=it.workaround,
                        backlog_hours=it.backlog_hours,
                        system_usage=it.system_usage,
                        gaps=it.gaps,
                        daat_hours=it.daat_hours,
                    )
                )
            for dep in fn.dependencies:
                db.session.add(
                    BiancaDependency(
                        function_id=new_fn.id,
                        seq=dep.seq,
                        up_name=dep.up_name,
                        up_capacity=dep.up_capacity,
                        up_mtd=dep.up_mtd,
                        up_sla=dep.up_sla,
                        up_outsourced=dep.up_outsourced,
                        up_material=dep.up_material,
                        down_name=dep.down_name,
                        down_capacity=dep.down_capacity,
                        down_mtd=dep.down_mtd,
                        down_sla=dep.down_sla,
                        down_outsourced=dep.down_outsourced,
                        down_material=dep.down_material,
                    )
                )

        db.session.flush()
        db.session.refresh(draft)
        function_master.sync(draft)  # the next version of each function in the master
        renewal.link(src, draft, actor)
        created.append(
            {
                "id": draft.id,
                "ref_no": draft.ref_no,
                "renews": src.ref_no,
                "group": src.org_group or "—",
            }
        )

    if commit:
        db.session.commit()
    return {"created": created, "skipped": skipped, "refused": refused}


def _fmt_hours(val) -> str:
    if val is None:
        return "—"
    num = float(val)
    text = str(int(num)) if num.is_integer() else f"{num:g}"
    return f"{text} hours" if abs(num) != 1 else f"{text} hour"


def _detail_gaps(bia: BiancaAssessment) -> dict[str, list[str]]:
    from . import gaps

    return gaps.gap_list(bia)


def assessment_detail(
    bia: BiancaAssessment, user: User | None = None, permissions: list[str] | None = None
) -> dict:
    """Serialize a BiancaAssessment in the rich 6-tab monitoring detail format."""
    cfg = config.load(bia)
    labels = _list_label_maps(cfg)
    g_name = (bia.org_group or "Unassigned Group").strip()
    a_date = _assessment_date(bia) or local_today()
    f_date = _approved_date(bia)
    r_date = renewal_due(bia) if f_date else None

    # Check if there is an older BIA for the same group to infer reason.
    older_exists = db.session.scalar(
        db.select(BiancaAssessment.id)
        .where(
            BiancaAssessment.directorate == bia.directorate,
            BiancaAssessment.sub_directorate == bia.sub_directorate,
            BiancaAssessment.org_group == bia.org_group,
            BiancaAssessment.id < bia.id,
        )
        .limit(1)
    )
    reason = "annual_review" if older_exists else "new_group"

    fn_items = []
    for fn in bia.functions:
        losses = fn.loss or [0] * len(cfg.PERIODS)
        reg_scores = [s for s in (fn.regulatory_scores or []) if s is not None]
        cust_scores = [s for s in (fn.customer_scores or []) if s is not None]

        it_deps = []
        for idx, it in enumerate(fn.it_dependencies, 1):
            app_code = (
                it.application.application_code
                if it.application and it.application.application_code
                else f"APP-{idx:02d}"
            )
            is_na = (it.application_name or "").strip().upper() == "NA"
            daat_res = (
                calc.daat(fn.expected_mtd, it.rto, it.backlog_hours, cfg)
                if not is_na
                else calc.Daat(None, [])
            )
            daat_hours = daat_res.hours if daat_res.hours is not None else it.daat_hours
            it_deps.append(
                {
                    "app_code": app_code,
                    "app_name": it.application_name or "NA",
                    "is_other": bool(it.is_other),
                    "rto": it.rto or "—",
                    "rpo": calc.normalize_rpo(it.rpo) or it.rpo or "—",
                    "workaround": _list_label(labels, "yes_no", it.workaround or "No", "No"),
                    "backlog_time": _fmt_hours(it.backlog_hours),
                    "daat": _fmt_hours(daat_hours),
                    "daat_negative": daat_hours is not None and float(daat_hours) < 0,
                    "daat_warnings": daat_res.warnings,
                    "rto_reaches_mtd": (
                        calc.rto_reaches_mtd(fn.expected_mtd, it.rto, cfg) if not is_na else None
                    ),
                    "workaround_gap_required": (
                        calc.workaround_gap_required(
                            fn.expected_mtd, it.rto, it.workaround, it.system_usage, cfg
                        )
                        if not is_na
                        else False
                    ),
                    "system_usage": _list_label(
                        labels,
                        "system_usage",
                        it.system_usage or "Full Dependency",
                        "Full Dependency",
                    ),
                    "critical_gap": it.gaps,
                }
            )

        non_it_deps = []
        for dep in fn.dependencies:
            if dep.up_name and dep.up_name.strip().upper() != "NA":
                non_it_deps.append(
                    {
                        "direction": "Upstream",
                        "party_name": dep.up_name,
                        "planned_capacity": _list_label(
                            labels, "upstream_capacity", dep.up_capacity or "100%", "100%"
                        ),
                        "expected_mtd": _list_label(labels, "dependency_mtd", dep.up_mtd),
                        "sla": dep.up_sla or "—",
                        "is_outsourcing": _list_label(
                            labels, "yes_no", dep.up_outsourced or "No", "No"
                        ),
                        "is_material": _list_label(labels, "yes_no", dep.up_material or "No", "No"),
                        "justification": dep.up_justification,
                        "alignment_warnings": calc.dependency_needs_justification(
                            fn.planned_capacity, fn.expected_mtd, dep.up_capacity, dep.up_mtd, cfg
                        ),
                    }
                )
            if dep.down_name and dep.down_name.strip().upper() != "NA":
                non_it_deps.append(
                    {
                        "direction": "Downstream",
                        "party_name": dep.down_name,
                        "planned_capacity": _list_label(
                            labels, "downstream_capacity", dep.down_capacity or "100%", "100%"
                        ),
                        "expected_mtd": _list_label(labels, "dependency_mtd", dep.down_mtd),
                        "sla": dep.down_sla or "—",
                        "is_outsourcing": _list_label(
                            labels, "yes_no", dep.down_outsourced or "No", "No"
                        ),
                        "is_material": _list_label(
                            labels, "yes_no", dep.down_material or "No", "No"
                        ),
                        "justification": dep.down_justification,
                        "alignment_warnings": calc.dependency_needs_justification(
                            fn.planned_capacity,
                            fn.expected_mtd,
                            dep.down_capacity,
                            dep.down_mtd,
                            cfg,
                        ),
                    }
                )

        reg_list = list(fn.regulatory_scores or [1] * len(cfg.PERIODS))
        cust_list = list(fn.customer_scores or [1] * len(cfg.PERIODS))
        trigger = calc.suggested_mtd_trigger(losses, reg_list, cust_list, cfg)
        stored_mtd_h = calc.mtd_hours(fn.suggested_mtd, cfg)
        computed_mtd_h = calc.mtd_hours(trigger["suggested_mtd"], cfg)
        suggested_matches = (
            None
            if (stored_mtd_h is None or computed_mtd_h is None)
            else stored_mtd_h == computed_mtd_h
        )
        saved_suggested = _list_label(labels, "suggested_mtd", fn.suggested_mtd)
        alt_site_label = _list_label(labels, "alt_site_strategies", fn.alt_site_strategy)
        wfh_cfg_label = (
            (getattr(cfg, "OFFICE_LOCATION_LABELS", None) or {})
            .get("work_from_home", "Work From Home")
            .casefold()
        )
        alt_check = f"{fn.alt_site_strategy or ''} {alt_site_label or ''}".casefold()
        is_wfh = (
            "work from home" in alt_check
            or "wfh" in alt_check
            or (bool(wfh_cfg_label) and wfh_cfg_label in alt_check)
        )
        fn_items.append(
            {
                "seq_no": fn.seq,
                "name": fn.name,
                "suggested_mtd": saved_suggested,
                "stored_suggested_mtd": (
                    _list_label(labels, "suggested_mtd", fn.suggested_mtd, "") or None
                ),
                "expected_mtd": _list_label(labels, "dependency_mtd", fn.expected_mtd),
                "computed_suggested_mtd": (
                    _list_label(labels, "suggested_mtd", trigger["suggested_mtd"], "") or None
                ),
                "suggested_trigger_index": trigger["period_index"],
                "suggested_trigger_period": (
                    _list_label(labels, "periods", trigger["period"], "") or None
                ),
                "suggested_triggers": trigger["triggers"],
                "suggested_mtd_matches": suggested_matches,
                "expected_within_suggested": calc.mtd_within_suggested(
                    fn.expected_mtd, fn.suggested_mtd, cfg
                ),
                "category": fn.category or "Others",
                "planned_capacity": _list_label(
                    labels, "percentages", fn.planned_capacity or "100%", "100%"
                ),
                "fin_loss_4h": float(losses[0] or 0) if len(losses) > 0 else 0,
                "fin_loss_d1": float(losses[1] or 0) if len(losses) > 1 else 0,
                "fin_loss_w1": float(losses[4] or 0) if len(losses) > 4 else 0,
                "fin_loss_w4": float(losses[-1] or 0) if losses else 0,
                "peak_loss": float(losses[-1] or 0) if losses else 0,
                "losses": [float(v or 0) for v in losses],
                "regulatory_scores": reg_list,
                "customer_scores": cust_list,
                "reg_score_max": max(reg_scores) if reg_scores else 1,
                "cust_score_max": max(cust_scores) if cust_scores else 1,
                "total_staff": fn.total_staff or 0,
                "required_staff": fn.staff_required or 0,
                "recovery_level": _list_label(
                    labels, "percentages", fn.recovery_level or "100%", "100%"
                ),
                "prioritization_strategy": fn.prioritization_strategy or "—",
                "outstanding_strategy": fn.outstanding_strategy or "—",
                "alt_site_strategy": alt_site_label,
                "alt_site_strategy_code": fn.alt_site_strategy,
                "is_wfh": is_wfh,
                "bcp_seats_current": fn.seats_current or 0,
                "bcp_seats_required": fn.seats_required or 0,
                "equipment": {
                    "pc": fn.res_pc or 0,
                    "phone": fn.res_phone or 0,
                    "fax": fn.res_fax or 0,
                    "copier": fn.res_copier or 0,
                    "others": fn.res_others or None,
                },
                "vital_record": fn.vital_record or "—",
                "vital_record_location": fn.vital_record_location or "—",
                "description": fn.description or "—",
                "frequency": _list_label(labels, "frequencies", fn.frequency),
                "critical_timing": fn.critical_timings or "—",
                "critical_activity": fn.critical_activity or "—",
                "it_dependencies": it_deps,
                "non_it_dependencies": non_it_deps,
            }
        )

    by_role = {s.role: s for s in bia.signoffs}
    configured_roles = [
        step["code"]
        for step in getattr(cfg, "SIGNOFF_STEPS", ())
        if step.get("required", True) or step["code"] in by_role
    ] or list(c.SIGNOFF_ROLES)
    signoffs = []
    for role in configured_roles:
        s = by_role.get(role)
        default_name = (
            bia.bcm_coordinator or (bia.created_by.display_name if bia.created_by else "—")
            if role == "bcm_coordinator"
            else "—"
        )
        status = s.status if s and s.status in ("approved", "pending", "rejected") else "pending"
        if bia.status == "final":
            status = "approved"
        step_title = _step_title(role, cfg) or role
        signoffs.append(
            {
                "role": role,
                "label": SIGNOFF_LABELS.get(role, role),
                "title": step_title,
                "signer_name": (s.name if s and s.name else default_name) or "—",
                "signer_title": (s.designation if s and s.designation else step_title),
                "status": status,
                "signed_at": (s.decided_at.isoformat() + "Z" if s and s.decided_at else None),
                "decision_note": s.decision_note if s else None,
            }
        )

    staff_counts = assessments.staff_counts(bia)
    notes_map = bia.personnel_notes or {}
    personnel_breakdown = [
        {
            "code": code,
            "label": label,
            "count": int(staff_counts.get(code) or 0),
            "note": notes_map.get(code)
            or (bia.staff_others_note if code == "staff_others" else None),
        }
        for code, label in cfg.STAFF_GRADES.items()
    ]
    others_note = notes_map.get("staff_others") or bia.staff_others_note
    loss_totals = calc.loss_totals([fn.loss or [] for fn in bia.functions], cfg)
    role = bia.pending_role if bia.status == "in_approval" else None
    active_paths = _active_org_paths()
    users_by_org, dir_leaders, sub_leaders = _load_user_directory()
    group_users = users_by_org.get(g_name, [])
    directorate_users = _directorate_users_for(
        bia.directorate,
        bia.sub_directorate,
        g_name,
        users_by_org,
        dir_leaders,
        sub_leaders,
    )
    org_codes = _load_org_codes()
    period_labels = [_list_label(labels, "periods", p, p) for p in cfg.PERIODS]
    events = [
        {
            "action": ev.action,
            "role": ev.role,
            "role_title": _step_title(ev.role, cfg) if ev.role else None,
            "actor": ev.actor.display_name if ev.actor else None,
            "note": ev.note,
            "created_at": ev.created_at.isoformat() + "Z" if ev.created_at else None,
        }
        for ev in sorted(
            bia.events,
            key=lambda item: (item.created_at or now_utc(), item.id or 0),
            reverse=True,
        )
    ]
    escalation_days = int(bianca_settings.get().get("escalate_after_days", ESCALATION_DAYS))
    latest_final_id = None
    if bia.org_group:
        latest_final_id = db.session.scalar(
            db.select(BiancaAssessment.id)
            .where(
                BiancaAssessment.directorate == bia.directorate,
                BiancaAssessment.sub_directorate == bia.sub_directorate,
                BiancaAssessment.org_group == bia.org_group,
                BiancaAssessment.status == "final",
            )
            .order_by(BiancaAssessment.finalised_at.desc(), BiancaAssessment.id.desc())
            .limit(1)
        )
    is_expired = bool(bia.status == "final" and _bia_group_missing(bia, active_paths))
    is_superseded = bool(
        bia.status == "final" and latest_final_id is not None and bia.id != latest_final_id
    )
    detail_days_left = (
        (r_date - local_today()).days if (r_date and not is_expired and not is_superseded) else None
    )
    s_group, s_group_lbl, s_detail, s_detail_lbl = _std_status(
        bia,
        cfg,
        escalation_days=escalation_days,
        expired=is_expired,
        days_left=detail_days_left,
    )
    open_renewal_row = renewal.open_draft_of_group(bia) if bia.status == "final" else None
    can_renew = bool(
        bia.status == "final"
        and not is_expired
        and not is_superseded
        and open_renewal_row is None
        and user is not None
        and permissions is not None
        and renewal.can_start(bia, user, permissions)
    )
    return {
        "id": bia.id,
        "ref_no": bia.ref_no or f"BIA-{bia.id}",
        "config_version_id": cfg.version_id,
        "config_version": cfg.code,
        "created_by": bia.created_by.display_name if bia.created_by else None,
        "group_users": group_users,
        "directorate_users": directorate_users,
        "period_year": a_date.year,
        "assessment_date": a_date.isoformat(),
        "approved_at": f_date.isoformat() if f_date else None,
        "renewal_date": r_date.isoformat() if r_date else None,
        "reason": reason,
        "status": _status_ui(bia),
        "invalid_reason": bia.invalid_reason,
        "is_returned": bia.in_revision,
        "revision_state": _revision_state(bia),
        "status_group": s_group,
        "status_group_label": s_group_lbl,
        "status_detail": s_detail,
        "status_detail_label": s_detail_lbl,
        "can_edit": assessments.can_edit(bia, user),
        "can_decide": approval.can_decide(bia, user),
        "can_renew": can_renew,
        "open_renewal": (
            {
                "id": open_renewal_row.id,
                "ref_no": open_renewal_row.ref_no or f"BIA-{open_renewal_row.id}",
                "status": open_renewal_row.status,
            }
            if open_renewal_row is not None
            else None
        ),
        "current_signoff_role": role,
        "current_step_title": _step_title(role, cfg),
        "highest_category": calc.highest_category([fn.category for fn in bia.functions], cfg),
        "shortest_mtd": (
            _list_label(
                labels,
                "dependency_mtd",
                calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], cfg),
                "",
            )
            or None
        ),
        "periods": period_labels,
        "impact_reference": {
            "loss_alert_idr": float(cfg.LOSS_ALERT_IDR),
            "score_alert": int(cfg.SCORE_ALERT),
            "scores": list(getattr(cfg, "SCORES", (1, 2, 3))),
            "financial_bands": list(cfg.payload.get("financial_bands") or []),
            "impact_matrix": list(cfg.payload.get("impact_matrix") or []),
            "expected_mtd": [
                {
                    "value": _list_label(labels, "dependency_mtd", row["value"], row["value"]),
                    "category": row["category"],
                }
                for row in (cfg.payload.get("expected_mtd") or [])
            ],
            "alternate_site_by_category": {
                category: [_list_label(labels, "alt_site_strategies", s, s) for s in strategies]
                for category, strategies in (
                    getattr(cfg, "ALTERNATE_SITE_BY_CATEGORY", None) or {}
                ).items()
            },
        },
        "guides": {
            **REFERENCE_GUIDES,
            "attestation": ATTESTATION,
            **{k: v for k, v in (cfg.payload.get("guides") or {}).items() if v},
        },
        "loss_totals": {
            "fin_loss_4h": loss_totals[0] if len(loss_totals) > 0 else 0,
            "fin_loss_d1": loss_totals[1] if len(loss_totals) > 1 else 0,
            "fin_loss_w1": loss_totals[4] if len(loss_totals) > 4 else 0,
            "fin_loss_w4": loss_totals[-1] if loss_totals else 0,
            "peak_loss": loss_totals[-1] if loss_totals else 0,
            "peak_period": period_labels[-1] if period_labels else None,
        },
        "notes": {
            "ra_justification": bia.ra_justification,
            "loss_formula": bia.loss_formula,
            "justification_regulatory": bia.justification_regulatory,
            "justification_customer": bia.justification_customer,
            "justification_rto": bia.justification_rto,
            "justification_dependency": bia.justification_dependency,
        },
        "gaps": _detail_gaps(bia),
        "group": {
            "id": _group_id(g_name, bia.directorate or "—", bia.sub_directorate or "—"),
            "code": org_codes.get(g_name) or _group_code(g_name, 1),
            "name": g_name,
            "directorate": bia.directorate or "—",
            "sub_directorate": bia.sub_directorate or "—",
            "main_building": _location_building(bia, "main"),
            "alt_building": _location_building(bia, "alt"),
            "description": bia.group_description or "—",
            "main_address": _location_address(bia, "main"),
            "alt_address": _location_address(bia, "alt"),
            "recovery_strategy": bia.recovery_strategy or "—",
        },
        "coordinator": {
            "id": bia.bcm_coordinator_id,
            "name": bia.bcm_coordinator or "—",
            "nik": bia.bcm_coordinator_nik or "—",
            "email": bia.bcm_coordinator_email or "—",
            "phone": bia.bcm_coordinator_phone or "—",
            "phone_2": bia.bcm_coordinator_phone_2 or None,
        },
        "alt_coordinator": {
            "id": bia.bcm_alternate_id,
            "name": bia.bcm_alternate or "—",
            "nik": bia.bcm_alternate_nik or "—",
            "email": bia.bcm_alternate_email or "—",
            "phone": bia.bcm_alternate_phone or "—",
            "phone_2": bia.bcm_alternate_phone_2 or None,
        },
        "ra_questionnaire": {
            "considered_bc": _list_label(
                labels, "yes_no", "Yes" if bia.ra_considers_bc else "No", "No"
            ),
            "considered_bc_flag": bool(bia.ra_considers_bc),
            "tools_used": bia.ra_tools or "—",
            "controls_included": _list_label(
                labels, "yes_no", "Yes" if bia.ra_controls_included else "No", "No"
            ),
            "controls_included_flag": bool(bia.ra_controls_included),
            "ra_justification_required": (
                bia.ra_considers_bc is False and bia.ra_controls_included is False
            ),
            "location_ra_completed": _list_label(
                labels, "yes_no", "Yes" if bia.ra_completed else "No", "No"
            ),
            "location_ra_completed_flag": bool(bia.ra_completed),
            "senior_mgmt": int(staff_counts.get("staff_senior", bia.staff_senior) or 0),
            "middle_mgmt": int(staff_counts.get("staff_middle", bia.staff_middle) or 0),
            "executive_mgr": int(staff_counts.get("staff_manager", bia.staff_manager) or 0),
            "staff": int(staff_counts.get("staff_non_staff", bia.staff_non_staff) or 0),
            "others": int(staff_counts.get("staff_others", bia.staff_others) or 0),
            "others_note": others_note,
            "personnel_breakdown": personnel_breakdown,
            "total_staff": calc.total_staff(staff_counts),
        },
        "renewal_of": (
            {
                "id": bia.renewal_of.id,
                "ref_no": bia.renewal_of.ref_no or f"BIA-{bia.renewal_of.id}",
            }
            if bia.renewal_of
            else None
        ),
        "functions": fn_items,
        "signoffs": signoffs,
        "events": events,
        "comments": comments.comment_rows(bia),
        "org_structure": attachments.attachment_dict(bia, attachments.org_structure(bia)),
        "org_structure_versions": attachments.versions_list(bia),
        **org_changes.unit_timeline(
            (bia.directorate or "", bia.sub_directorate or "", bia.org_group or "")
        ),
    }


EXPORT_STATUS_LABELS = {
    "draft": "Draft",
    "in_signoff": "In approval",
    "approved": "Final",
}


def _export_group_status(row: dict) -> str | None:
    if row["approved"]:
        return row["approved"].get("status_detail_label") or GROUP_STATUS_LABELS["approved"]
    if row["open"]:
        return "In progress (No final BIA)"
    return GROUP_STATUS_LABELS["not_started"]


def _export_status_group(row: dict) -> str:
    op = row.get("open")
    app = row.get("approved")
    if op and op.get("status_group_label"):
        return op["status_group_label"]
    if app:
        if row.get("bucket") in ("overdue", "due_30", "due_60", "due_90"):
            return "In Renewal"
        return "Final"
    return "Draft"


def _open_status_label(op: dict, *, has_approved: bool = True) -> str | None:
    if not op:
        return None if has_approved else "Waiting for Submission Task"
    if op.get("status_detail_label"):
        return op["status_detail_label"]
    if op.get("is_returned"):
        return "In Revision"
    status = op.get("status")
    return EXPORT_STATUS_LABELS.get(status, status)


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _render_xlsx(
    title: str,
    subtitle: str,
    count_label: str,
    columns: list[tuple[str, str]],
    data_rows: list[list],
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.views.sheetView[0].showGridLines = True

    ws.append([title])
    ws["A1"].font = Font(bold=True, size=13, color="790008")
    ws.append([subtitle])
    ws["A2"].font = Font(size=10, color="475569")
    ws.append([f"Exported {local_today().strftime('%d %b %Y')} · {count_label}"])
    ws["A3"].font = Font(size=10, color="475569")
    ws.append([])

    append_safe(ws, [name for name, _ in columns])
    header_row = ws.max_row
    ws.row_dimensions[header_row].height = 24

    thin_side = Side(style="thin", color="E2E8F0")
    header_side = Side(style="thin", color="5C0006")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    header_border = Border(left=header_side, right=header_side, top=header_side, bottom=header_side)
    header_fill = PatternFill("solid", fgColor="790008")
    header_font = Font(bold=True, color="FFFFFF")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")

    for col_idx, cell in enumerate(ws[header_row], start=1):
        kind = columns[col_idx - 1][1]
        cell.fill = header_fill
        cell.font = header_font
        cell.border = header_border
        cell.alignment = Alignment(
            horizontal="right" if kind == "int" else "left",
            vertical="center",
        )

    for row_idx, values in enumerate(data_rows):
        append_safe(ws, values)
        excel_row = ws.max_row
        ws.row_dimensions[excel_row].height = 20
        for col_idx, (_, kind) in enumerate(columns, start=1):
            cell = ws.cell(excel_row, col_idx)
            cell.border = cell_border
            if row_idx % 2 == 1:
                cell.fill = zebra_fill
            if kind == "date":
                if cell.value is not None:
                    cell.number_format = "d mmm yyyy"
                cell.alignment = Alignment(horizontal="left", vertical="center")
            elif kind == "int":
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    last_col = ws.cell(header_row, len(columns)).column_letter
    ws.auto_filter.ref = f"A{header_row}:{last_col}{ws.max_row}"

    for col_idx, (name, kind) in enumerate(columns, start=1):
        max_len = len(name)
        for r_idx in range(header_row + 1, ws.max_row + 1):
            val = ws.cell(r_idx, col_idx).value
            if val is None:
                continue
            text = val.strftime("%d %b %Y") if isinstance(val, date) else str(val)
            if len(text) > max_len:
                max_len = len(text)
        min_width = 16 if kind == "date" else 12 if kind == "int" else len(name) + 3
        col_letter = ws.cell(header_row, col_idx).column_letter
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, min_width), 48)

    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def export_register_xlsx(filters: Filters, group_ids: set[int] | None = None) -> bytes:
    """Export the BIA Monitoring group register as an Excel workbook."""
    all_rows = _load_group_rows(filters)
    rows = sorted(
        (
            r
            for r in all_rows
            if _matches(r, filters) and (not group_ids or r["group"]["id"] in group_ids)
        ),
        key=_hierarchy_sort_key,
    )

    selected_count = len(group_ids) if group_ids else None
    columns = [
        ("Group", "text"),
        ("Group ID", "text"),
        ("Status Group", "text"),
        ("Status", "text"),
        ("BIA Users (Group)", "text"),
        ("Directorate", "text"),
        ("Sub Directorate", "text"),
        ("Functions", "int"),
        ("Highest Category", "text"),
        ("Shortest MTD", "text"),
        ("Last Final BIA", "text"),
        ("Last Final Date", "date"),
        ("Renewal Date", "date"),
        ("Open BIA", "text"),
        ("Open Status", "text"),
        ("Waiting For", "text"),
        ("Assessor", "text"),
        ("Total BIA(s)", "int"),
    ]
    data_rows = []
    for r in rows:
        g = r["group"]
        app = r["approved"] or {}
        op = r["open"] or {}
        rec = r["approved"] or r["open"] or {}
        group_user_names = ", ".join(u["name"] for u in r.get("group_users") or ()) or None
        data_rows.append(
            [
                g["name"],
                g["code"],
                _export_status_group(r),
                _export_group_status(r),
                group_user_names,
                g["directorate"] if g["directorate"] != "—" else None,
                g["sub_directorate"] if g["sub_directorate"] != "—" else None,
                rec.get("function_count", 0),
                app.get("highest_category"),
                app.get("shortest_mtd"),
                app.get("ref_no"),
                _iso_date(app.get("approved_at")),
                _iso_date(r["renewal_date"]),
                op.get("ref_no"),
                _open_status_label(op, has_approved=bool(r["approved"])),
                op.get("current_step_title"),
                r["assessor"],
                r["assessment_count"],
            ]
        )
    return _render_xlsx(
        "BIA Monitoring Register",
        f"Filters: {filters.describe(selected_count)}",
        f"{len(rows)} groups",
        columns,
        data_rows,
    )


def export_assessments_xlsx(filters: Filters, bia_ids: set[int] | None = None) -> bytes:
    """Export all individual BIA assessments (`All BIA` mode) as an Excel workbook."""
    rows = _sort_assessments(_build_assessment_rows(filters), None, "desc")
    if bia_ids:
        rows = [r for r in rows if r["id"] in bia_ids]

    selected_count = len(bia_ids) if bia_ids else None
    columns = [
        ("BIA Ref. No.", "text"),
        ("Group", "text"),
        ("Group ID", "text"),
        ("Status Group", "text"),
        ("BIA Status", "text"),
        ("Waiting For", "text"),
        ("Directorate", "text"),
        ("Sub Directorate", "text"),
        ("Functions", "int"),
        ("Highest Category", "text"),
        ("Shortest MTD", "text"),
        ("Approved Date", "date"),
        ("Renewal Date", "date"),
        ("Assessor", "text"),
        ("Created Date", "date"),
    ]
    data_rows = []
    for r in rows:
        g = r["group"]
        data_rows.append(
            [
                r.get("ref_no"),
                g["name"],
                g["code"],
                r.get("status_group_label"),
                r.get("status_detail_label"),
                r.get("current_step_title"),
                g["directorate"] if g["directorate"] != "—" else None,
                g["sub_directorate"] if g["sub_directorate"] != "—" else None,
                r.get("function_count", 0),
                r.get("highest_category"),
                r.get("shortest_mtd"),
                _iso_date(r.get("approved_at")),
                _iso_date(r.get("renewal_date")),
                r.get("assessor"),
                _iso_date(r.get("created_at")),
            ]
        )
    return _render_xlsx(
        "BIA Monitoring All BIA",
        f"Filters: {filters.describe(selected_count)}",
        f"{len(rows)} BIAs",
        columns,
        data_rows,
    )


def export_renewals_xlsx(filters: Filters, group_ids: set[int] | None = None) -> bytes:
    """Export BIA Monitoring upcoming/overdue renewals as an Excel workbook."""
    all_rows = _load_group_rows(filters)
    due = [
        r
        for r in all_rows
        if r["approved"]
        and r["bucket"] in ("overdue", "due_30", "due_60", "due_90")
        and _matches(r, filters, renewals_only=True)
        and _renewal_state_matches(r, filters.state)
        and (not filters.bucket or r["bucket"] == filters.bucket)
        and (not group_ids or r["group"]["id"] in group_ids)
    ]
    due.sort(key=lambda r: (r["renewal_date"] or "", r["group"]["name"].lower()))

    selected_count = len(group_ids) if group_ids else None
    bucket_labels = {
        "overdue": "Overdue",
        "due_30": "Due in 30 days",
        "due_60": "Due in 60 days",
        "due_90": "Due in 90 days",
    }
    columns = [
        ("Group", "text"),
        ("Group ID", "text"),
        ("Directorate", "text"),
        ("Sub Directorate", "text"),
        ("Highest Category", "text"),
        ("Last Final BIA", "text"),
        ("Last Final Date", "date"),
        ("Renewal Date", "date"),
        ("Renewal Status", "text"),
        ("Days Left", "int"),
        ("Open Renewal BIA", "text"),
        ("Open Status Group", "text"),
        ("Open Status", "text"),
        ("Waiting For", "text"),
        ("Assessor", "text"),
    ]
    data_rows = []
    for r in due:
        g = r["group"]
        app = r["approved"] or {}
        op = r["open"] or {}
        data_rows.append(
            [
                g["name"],
                g["code"],
                g["directorate"] if g["directorate"] != "—" else None,
                g["sub_directorate"] if g["sub_directorate"] != "—" else None,
                app.get("highest_category"),
                app.get("ref_no"),
                _iso_date(app.get("approved_at")),
                _iso_date(r["renewal_date"]),
                bucket_labels.get(r["bucket"] or "", r["bucket"]),
                r.get("days_left"),
                op.get("ref_no"),
                op.get("status_group_label"),
                _open_status_label(op, has_approved=True),
                op.get("current_step_title"),
                r["assessor"],
            ]
        )
    return _render_xlsx(
        "BIA Monitoring Renewals",
        f"Filters: {filters.describe(selected_count)}",
        f"{len(due)} renewals",
        columns,
        data_rows,
    )


def export_bottlenecks_xlsx(filters: Filters, bia_ids: set[int] | None = None) -> bytes:
    """Export BIAs waiting in approval (bottlenecks) as an Excel workbook."""
    rows = _filtered_bottlenecks(filters)
    if bia_ids:
        rows = [r for r in rows if r["id"] in bia_ids]
    level_labels = {
        "ok": "In Approval",
        "reminder": "In Approval (Reminder due)",
        "escalated": "Escalated",
    }
    columns = [
        ("Group", "text"),
        ("Directorate", "text"),
        ("Sub Directorate", "text"),
        ("BIA Ref. No.", "text"),
        ("Current Approval Step", "text"),
        ("Approver", "text"),
        ("Status", "text"),
        ("Assess since", "date"),
        ("Assess days", "int"),
        ("Reminders Sent", "int"),
        ("Escalated On", "date"),
        ("Working Days in Approval", "int"),
    ]
    data_rows = [
        [
            r["group"]["name"],
            r["group"].get("directorate") if r["group"].get("directorate") != "—" else None,
            r["group"].get("sub_directorate") if r["group"].get("sub_directorate") != "—" else None,
            r["ref_no"],
            r["step_title"],
            (r.get("signer") or {}).get("name") or "Unassigned (via Coordinator)",
            level_labels.get(r["level"], r["level"]),
            _iso_date(r.get("waiting_since")),
            r["working_days_waiting"],
            r["reminders_sent"],
            _iso_date(r.get("escalated_at")),
            r["working_days_in_signoff"],
        ]
        for r in rows
    ]
    return _render_xlsx(
        "BIA Approval Bottlenecks",
        f"Filters: {filters.describe()}",
        f"{len(rows)} BIAs in approval",
        columns,
        data_rows,
    )
