"""BIANCA demonstration data seeder (`flask bianca seed-demo`). Never in production.

Creates realistic BIA assessments across every active organization Group (`users.org_group`)
that does not yet have a BIA, covering final (overdue, due within 30/90 days, current),
in-approval, need-revision, and draft states so Monitoring, Renewals, Approval, and Details
views reflect every division.
"""

from __future__ import annotations

from datetime import timedelta

from ...extensions import db
from ...models import (
    Application,
    BiancaApprovalEvent,
    BiancaAssessment,
    BiancaComment,
    BiancaSignoff,
    OrganizationUnit,
    RaLocation,
    User,
)
from ...schemas.bianca.assessment import AssessmentIn
from ..auth import users as user_service
from ..scca.demo import _sub_working
from ..scca.workdays import now_utc
from . import assessments, attachments, config, function_master, renewal

# A tiny placeholder for the demo BIAs' organisation structure.
DEMO_ORG_PDF = b"%PDF-1.4\n% BIANCA demo organisation structure\n"

DEMO_PREFIX = "DEMO BIA:"
STATES = (
    ("final", 405),  # overdue renewal (>365 days ago)
    ("final", 345),  # due within 30 days
    ("final", 300),  # due within 31-90 days
    ("final", 75),  # active / not due yet
    ("in_approval", 8),  # waiting > escalation threshold
    ("in_approval", 2),  # recently submitted
    ("returned", 5),  # need/in revision
    ("draft", 1),  # work in progress
)


def _pick(options, idx: int, default=None):
    if not options:
        return default
    return options[idx % len(options)]


def _pick_from(preferred: str, options, idx: int = 0):
    if preferred in options:
        return preferred
    return _pick(list(options), idx, preferred)


def _build_payload(
    group_name: str,
    seq: int,
    owner: User,
    coord_email: str,
    cfg,
    locs,
    apps,
    alt_user: User | None = None,
):
    n_periods = len(cfg.PERIODS)
    base_loss = 250_000_000 * ((seq % 5) + 1)
    losses = [base_loss * (i + 1) for i in range(n_periods)]

    high_score = cfg.SCORES[-1] if cfg.SCORES else 3
    mid_score = cfg.SCORES[len(cfg.SCORES) // 2] if cfg.SCORES else 2
    low_score = cfg.SCORES[0] if cfg.SCORES else 1
    is_critical = seq % 3 == 0
    is_important = seq % 3 == 1

    suggested_mtd = _pick_from(
        "4 hours" if is_critical else ("1 day" if is_important else "2 days"),
        cfg.SUGGESTED_MTD,
        seq,
    )
    expected_mtd = _pick_from(
        "2 hours" if is_critical else ("1 day" if is_important else "3 days"),
        cfg.EXPECTED_MTD,
        seq,
    )
    if expected_mtd not in cfg.EXPECTED_MTD:
        expected_mtd = _pick(list(cfg.EXPECTED_MTD), seq)

    reg_scores = [high_score if is_critical else mid_score] * n_periods
    cust_scores = [high_score if (is_critical or is_important) else low_score] * n_periods

    main_loc = _pick(locs, seq)
    alt_loc = _pick(locs, seq + 1) if len(locs) > 1 else main_loc
    app_row = _pick(apps, seq)

    yes_val = _pick_from("Yes", cfg.YES_NO, 0)
    no_val = _pick_from("No", cfg.YES_NO, -1)
    usage_val = _pick_from(
        "Full Dependency" if is_critical else "Partial Dependency", cfg.SYSTEM_USAGE, seq
    )
    cap_pct = _pick_from("100%", cfg.PERCENTAGES, -1)
    rec_pct = _pick_from("70%" if is_important else "100%", cfg.PERCENTAGES, seq)
    up_cap = _pick_from("100%", cfg.UPSTREAM_CAPACITY, -1)
    dep_mtd = _pick_from(expected_mtd, cfg.DEPENDENCY_MTD, seq)

    counts = {
        g["code"]: (seq % 4 + 2) if g["code"] != "staff_senior" else 1
        for g in cfg.GRADES
        if g.get("active", True)
    }

    it_entry = (
        {
            "application_id": app_row.id,
            "rto": app_row.rto_hours or "4 hrs",
            "workaround": yes_val if not is_critical else no_val,
            "backlog_hours": 1 if is_critical else 2,
            "system_usage": usage_val,
            "gaps": "RTO exceeds Expected MTD during peak cut-off" if is_critical else None,
        }
        if app_row
        else {
            "is_other": True,
            "application_name": f"{group_name} Core Portal",
            "rto": "4 hrs",
            "rpo": "LST",
            "workaround": yes_val,
            "backlog_hours": 1,
            "system_usage": usage_val,
        }
    )

    other_it_entry = {
        "is_other": True,
        "application_name": f"{group_name} Shadow Tracker",
        "rto": "12 hrs",
        "rpo": "LSB",
        "workaround": yes_val,
        "backlog_hours": 2,
        "system_usage": usage_val,
    }
    it_deps = [it_entry] + ([other_it_entry] if seq % 2 == 0 and app_row else [])

    # Trigger Part 2b misalignment on every 3rd group so justification per row is showcased.
    misaligned = seq % 3 == 1
    up_dep_cap = _pick_from("50%", cfg.UPSTREAM_CAPACITY, seq) if misaligned else up_cap
    up_just = (
        "Manual fallback checklist in place during upstream degradation."
        if misaligned and seq % 2 == 0
        else None
    )
    down_just = (
        "Downstream batch queue buffered until end-of-day cut-off."
        if misaligned and seq % 2 == 0
        else None
    )

    use_wfh_alt = seq % 4 == 2
    alt_mode = "work_from_home" if use_wfh_alt else None
    alt_person = alt_user if (alt_user is not None and alt_user.id != owner.id) else None

    data = {
        "group_description": (
            f"{DEMO_PREFIX} {group_name} core operational activities and continuity."
        ),
        "main_location_id": main_loc.id if main_loc else None,
        "main_floor": f"{(seq % 10) + 5}th Floor" if main_loc else None,
        "alt_location_id": None if use_wfh_alt else (alt_loc.id if alt_loc else None),
        "alt_location_mode": alt_mode,
        "alt_floor": None if use_wfh_alt else (f"{(seq % 6) + 2}th Floor" if alt_loc else None),
        "recovery_strategy": f"Split Operations & Remote Failover for {group_name}",
        "bcm_coordinator_id": owner.id if owner.is_active else None,
        "bcm_coordinator": owner.display_name or owner.username,
        "bcm_coordinator_nik": owner.employee_id or f"EMP-{1000 + owner.id}",
        "bcm_coordinator_email": coord_email,
        "bcm_coordinator_phone": "0812-0000-1000",
        "bcm_coordinator_phone_2": "021-5000-1000" if seq % 2 == 0 else None,
        "bcm_alternate_id": alt_person.id if alt_person else None,
        "bcm_alternate": (
            (alt_person.display_name or alt_person.username)
            if alt_person
            else f"{owner.display_name or owner.username} (Alt)"
        ),
        "bcm_alternate_nik": (
            (alt_person.employee_id or f"EMP-{1000 + alt_person.id}")
            if alt_person
            else f"EMP-{2000 + owner.id}"
        ),
        "bcm_alternate_email": (
            alt_person.email if alt_person and alt_person.email else coord_email
        ),
        "bcm_alternate_phone": "0812-0000-1001",
        "bcm_alternate_phone_2": "021-5000-1001" if seq % 2 == 0 else None,
        "ra_considers_bc": True,
        "ra_tools": "ORMS & Location Risk Assessment",
        "ra_controls_included": True,
        "ra_completed": True,
        "personnel_counts": counts,
        "personnel_notes": {"staff_others": "Contract & vendor support personnel"},
        "loss_formula": f"Estimated hourly revenue & penalty exposure for {group_name}",
        "justification_regulatory": "OJK / Bank Indonesia SLA compliance requirements.",
        "justification_customer": "Direct impact on customer service continuity.",
        "justification_rto": (
            "Dual active-standby recovery plan documented." if is_critical else None
        ),
        "functions": [
            {
                "name": f"{group_name} Critical Operations",
                "loss": losses,
                "regulatory_scores": reg_scores,
                "customer_scores": cust_scores,
                "suggested_mtd": suggested_mtd,
                "expected_mtd": expected_mtd,
                "planned_capacity": cap_pct,
                "total_staff": sum(counts.values()),
                "staff_required": max(2, sum(counts.values()) - 2),
                "recovery_level": rec_pct,
                "prioritization_strategy": "Prioritize time-critical settlement & regulatory tasks",
                "outstanding_strategy": "Batch backlog processing via alternate site team",
                "alt_site_strategy": _pick(list(cfg.ALT_SITE_STRATEGIES), seq),
                "seats_current": 4,
                "seats_required": 6,
                "res_pc": 6,
                "res_phone": 4,
                "res_fax": 1 if seq % 2 == 0 else 0,
                "res_copier": 1,
                "res_others": "VPN token & Bloomberg/core terminal" if seq % 2 == 0 else None,
                "vital_record": f"{group_name} Daily Operational Ledger",
                "vital_record_location": "Cloud & Secondary Vault",
                "description": f"Core daily processing & SLA delivery for {group_name}.",
                "frequency": _pick(list(cfg.FREQUENCIES), seq),
                "critical_timings": "09:00 - 16:00 WIB",
                "critical_activity": f"End-of-day reconciliation and sign-off for {group_name}",
                "it_dependencies": it_deps,
                "dependencies": [
                    {
                        "up_name": "Enterprise Operations & Service Desk",
                        "up_capacity": up_dep_cap,
                        "up_mtd": dep_mtd,
                        "up_sla": "Yes",
                        "up_outsourced": no_val,
                        "up_material": yes_val if is_critical else no_val,
                        "up_justification": up_just,
                        "down_name": "Corporate & Retail Customers",
                        "down_capacity": up_dep_cap,
                        "down_mtd": dep_mtd,
                        "down_sla": "SLA",
                        "down_outsourced": no_val,
                        "down_material": no_val,
                        "down_justification": down_just,
                    }
                ],
            }
        ],
    }
    return AssessmentIn.model_validate(data)


def _step_signer_name(role: str, owner: User, cfg) -> str:
    if role == "bcm_coordinator":
        return owner.display_name or owner.username
    return f"{cfg.ROLE_TITLES.get(role, role)} (Demo)"


def _apply_state(bia: BiancaAssessment, kind: str, age_days: int, owner: User, cfg, now) -> None:
    roles = [s["code"] for s in cfg.SIGNOFF_STEPS if s.get("required", True)] or list(
        cfg.SIGNOFF_ROLES
    )
    approver_roles = [r for r in roles if r != "bcm_coordinator"] or roles

    if kind == "final":
        finalised = now - timedelta(days=age_days)
        submitted = finalised - timedelta(days=5)
        bia.created_at = submitted - timedelta(days=3)
        bia.submitted_at = submitted
        bia.finalised_at = finalised
        bia.status = "final"
        bia.pending_role = None
        for idx, role in enumerate(roles):
            step_pending = submitted + timedelta(days=idx)
            step_done = step_pending + timedelta(days=1 + (idx % 2))
            bia.signoffs.append(
                BiancaSignoff(
                    role=role,
                    user_id=owner.id if role == "bcm_coordinator" else None,
                    name=_step_signer_name(role, owner, cfg),
                    designation=cfg.ROLE_TITLES.get(role, role),
                    status="approved",
                    pending_since=step_pending,
                    decided_at=step_done,
                )
            )
        bia.events.append(
            BiancaApprovalEvent(
                action="finalised",
                role=roles[-1],
                actor_id=owner.id,
                note="Demo final BIA seeded.",
                created_at=finalised,
            )
        )
    elif kind == "in_approval":
        pending_since = _sub_working(now, age_days)
        submitted = pending_since - timedelta(days=2)
        pending_role = _pick(approver_roles, bia.id)
        bia.created_at = submitted - timedelta(days=2)
        bia.submitted_at = submitted
        bia.status = "in_approval"
        bia.pending_role = pending_role
        reached_pending = False
        for role in roles:
            if role == pending_role:
                reached_pending = True
                bia.signoffs.append(
                    BiancaSignoff(
                        role=role,
                        name=f"{cfg.ROLE_TITLES.get(role, role)} (Demo)",
                        designation=cfg.ROLE_TITLES.get(role, role),
                        status="pending",
                        pending_since=pending_since,
                        reminders_sent=1 if age_days >= 5 else 0,
                    )
                )
            elif not reached_pending:
                bia.signoffs.append(
                    BiancaSignoff(
                        role=role,
                        user_id=owner.id if role == "bcm_coordinator" else None,
                        name=_step_signer_name(role, owner, cfg),
                        designation=cfg.ROLE_TITLES.get(role, role),
                        status="approved",
                        pending_since=submitted,
                        decided_at=pending_since,
                    )
                )
            else:
                bia.signoffs.append(
                    BiancaSignoff(
                        role=role,
                        name=f"{cfg.ROLE_TITLES.get(role, role)} (Demo)",
                        designation=cfg.ROLE_TITLES.get(role, role),
                    )
                )
        bia.events.append(
            BiancaApprovalEvent(
                action="submitted",
                role=roles[0],
                actor_id=owner.id,
                created_at=submitted,
            )
        )
        bia.comments.append(
            BiancaComment(
                tab="functions",
                role=pending_role,
                author_id=owner.id,
                body=(
                    "Please verify Part 2a RTO & Part 2b upstream justification "
                    "before final sign-off."
                ),
                created_at=pending_since + timedelta(hours=2),
            )
        )
    elif kind == "returned":
        rejected_at = _sub_working(now, age_days)
        submitted = rejected_at - timedelta(days=3)
        ret_role = approver_roles[0]
        bia.created_at = submitted - timedelta(days=2)
        bia.submitted_at = submitted
        bia.status = "draft"
        bia.pending_role = None
        for role in roles:
            if role == "bcm_coordinator":
                bia.signoffs.append(
                    BiancaSignoff(
                        role=role,
                        user_id=owner.id,
                        name=owner.display_name or owner.username,
                        designation=cfg.ROLE_TITLES.get(role, role),
                        status="approved",
                        decided_at=submitted,
                    )
                )
            elif role == ret_role:
                bia.signoffs.append(
                    BiancaSignoff(
                        role=role,
                        name=f"{cfg.ROLE_TITLES.get(role, role)} (Demo)",
                        designation=cfg.ROLE_TITLES.get(role, role),
                        status="rejected",
                        decided_at=rejected_at,
                        decision_note="Please clarify recovery backlog assumptions.",
                    )
                )
        bia.events.append(
            BiancaApprovalEvent(
                action="rejected",
                role=ret_role,
                note="Please clarify recovery backlog assumptions.",
                created_at=rejected_at,
            )
        )
        bia.comments.append(
            BiancaComment(
                tab="ra",
                role=ret_role,
                author_id=owner.id,
                body=(
                    "RA questionnaire headcount should align with the attached organisation chart."
                ),
                created_at=rejected_at,
            )
        )
        bia.comments.append(
            BiancaComment(
                tab="functions",
                role=ret_role,
                author_id=owner.id,
                body="Clarify recovery backlog clearing time in Part 2a.",
                created_at=rejected_at,
            )
        )
    else:
        bia.created_at = now - timedelta(days=age_days)
        bia.status = "draft"


def seed_single(owner_email: str) -> tuple[BiancaAssessment | None, bool]:
    """Emir's single incomplete draft helper (`--owner <email>`)."""
    user = user_service.get_by_username(owner_email)
    if user is None or not user.is_active or not user.org_group:
        raise ValueError("Choose an active existing user whose profile has a Group.")
    label = "DEMO BIA: parameters and approval preview"
    existing = db.session.scalar(
        db.select(BiancaAssessment).where(
            BiancaAssessment.created_by_id == user.id,
            BiancaAssessment.group_description == label,
        )
    )
    if existing:
        return existing, False
    cfg = config.load()
    data = AssessmentIn.model_validate(
        {
            "group_description": label,
            "personnel_counts": {g["code"]: 0 for g in cfg.GRADES if g["active"]},
            "functions": [
                {
                    "name": "DEMO Payment processing",
                    "loss": [0] * len(cfg.PERIODS),
                    "regulatory_scores": [cfg.SCORES[0]] * len(cfg.PERIODS),
                    "customer_scores": [cfg.SCORES[0]] * len(cfg.PERIODS),
                    "suggested_mtd": cfg.SUGGESTED_MTD[0],
                    "expected_mtd": cfg.EXPECTED_MTD[0],
                }
            ],
        }
    )
    bia = assessments.create(data, user, check_window=False, check_period=False)
    # The label finds the draft again: keep it over the Group's master description.
    bia.group_description = label
    db.session.commit()
    return bia, True


def seed_all_groups(fallback_owner: str | None = None) -> dict:
    """Seed one realistic BIA for every active `users.org_group` lacking any BIA yet."""
    config.seed()
    db.session.flush()
    cfg = config.load()

    fallback_user = user_service.get_by_username(fallback_owner) if fallback_owner else None
    if fallback_owner and (fallback_user is None or not fallback_user.is_active):
        raise ValueError(f"Active fallback user {fallback_owner} not found.")
    if fallback_user is None:
        fallback_user = db.session.scalars(
            db.select(User).where(User.is_active.is_(True)).order_by(User.id)
        ).first()
    if fallback_user is None:
        raise ValueError("No active user exists in the database.")

    existing_groups = {
        (g or "").strip()
        for g in db.session.scalars(
            db.select(BiancaAssessment.org_group).where(BiancaAssessment.org_group.is_not(None))
        )
        if (g or "").strip()
    }

    users = db.session.scalars(
        db.select(User)
        .where(User.is_active.is_(True), User.org_group.is_not(None))
        .order_by(User.org_group, User.id)
    ).all()
    rep_by_group: dict[str, User] = {}
    alt_by_group: dict[str, User] = {}
    for u in users:
        clean_g = (u.org_group or "").strip()
        if clean_g and clean_g not in rep_by_group:
            rep_by_group[clean_g] = u
        elif clean_g and clean_g not in alt_by_group and u.id != rep_by_group[clean_g].id:
            alt_by_group[clean_g] = u

    # Also include active Master Data OrganizationUnit groups that have no users yet.
    org_units = db.session.scalars(
        db.select(OrganizationUnit).where(
            OrganizationUnit.is_active.is_(True),
            OrganizationUnit.org_group != "",
        )
    ).all()
    for unit in org_units:
        clean_g = (unit.org_group or "").strip()
        if clean_g and clean_g not in rep_by_group:
            owner_u = db.session.get(User, unit.owner_id) if unit.owner_id else None
            rep_by_group[clean_g] = owner_u if (owner_u and owner_u.is_active) else fallback_user

    active_users = db.session.scalars(
        db.select(User).where(User.is_active.is_(True)).order_by(User.id)
    ).all()
    locs = db.session.scalars(db.select(RaLocation).order_by(RaLocation.id)).all()
    apps = db.session.scalars(
        db.select(Application).where(Application.is_active.is_(True)).order_by(Application.id)
    ).all()

    now = now_utc()
    created: list[dict] = []
    skipped: list[str] = []

    for seq, (g_name, rep) in enumerate(sorted(rep_by_group.items())):
        if g_name in existing_groups:
            skipped.append(g_name)
            continue

        coord_email = (
            fallback_user.email
            if (fallback_owner and fallback_user.email)
            else (
                rep.email
                if rep.email and not rep.email.endswith("@example.com")
                else (fallback_user.email or rep.email)
            )
        )
        alt_user = alt_by_group.get(g_name) or (
            fallback_user
            if fallback_user.id != rep.id
            else next((u for u in active_users if u.id != rep.id), None)
        )
        payload = _build_payload(
            g_name, seq, rep, coord_email or "", cfg, locs, apps, alt_user=alt_user
        )
        bia = assessments.create(
            payload, rep, configuration=cfg, check_window=False, check_period=False
        )
        # The demo mark finds the BIA again for --reset: keep it over the master description.
        bia.group_description = payload.group_description
        # Submit needs the Group's organisation structure: a placeholder file.
        attachments.store_org_structure(bia, rep, "demo-organisation-structure.pdf", DEMO_ORG_PDF)
        kind, age_days = STATES[seq % len(STATES)]
        _apply_state(bia, kind, age_days, rep, cfg, now)
        db.session.flush()
        function_master.sync(bia)  # its master versions in the period of its (earlier) date
        created.append({"ref_no": bia.ref_no, "group": g_name, "status": kind})

        # On multi-group seeds, also create a linked renewal draft on one overdue group.
        if seq > 0 and kind == "final" and age_days >= 365 and seq % 8 == 0:
            ren_payload = _build_payload(
                g_name, seq + 1, rep, coord_email or "", cfg, locs, apps, alt_user=alt_user
            )
            ren_draft = assessments.create(
                ren_payload, rep, configuration=cfg, check_window=False, check_period=False
            )
            ren_draft.group_description = ren_payload.group_description
            _apply_state(ren_draft, "draft", 1, rep, cfg, now)
            db.session.flush()
            renewal.link(bia, ren_draft, rep)
            created.append({"ref_no": ren_draft.ref_no, "group": g_name, "status": "renewal_draft"})

    db.session.commit()
    return {"created": created, "skipped": skipped, "total_groups": len(rep_by_group)}


def reset() -> int:
    """Remove only BIAs generated by the BIANCA demo seeder."""
    rows = db.session.scalars(
        db.select(BiancaAssessment).where(
            BiancaAssessment.group_description.like(f"{DEMO_PREFIX}%")
        )
    ).all()
    for row in rows:
        db.session.delete(row)
    db.session.commit()
    return len(rows)
