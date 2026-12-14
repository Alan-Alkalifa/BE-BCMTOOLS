"""Renewing a BIA: when a final BIA is due for review, and the draft that reviews it.

A final BIA is valid for the review period of its BIA configuration (`review_period_months`,
12 by default) from the day it became final. Its renewal is a new draft copied from it, owned by
the person who made the final BIA (it is their Group's BIA), and linked to it (`renewal_of`).
The owner starts it from the final BIA (Start renewal); BCM Admin can start many at once in
Monitoring > Renewals. A draft made by someone else tells its owner by email.
"""

from __future__ import annotations

import calendar
from datetime import date

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaAttachment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    User,
)
from ..admin import rbac
from ..scca.workdays import local_today, now_utc
from . import activity, config, org_changes, windows


def review_months(bia: BiancaAssessment) -> int:
    return int(getattr(config.load(bia), "REVIEW_PERIOD_MONTHS", 12) or 12)


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def final_date(bia: BiancaAssessment) -> date | None:
    if bia.status != "final":
        return None
    moment = bia.finalised_at or bia.updated_at or bia.created_at
    return moment.date() if moment else None


def due_date(bia: BiancaAssessment) -> date | None:
    """When a final BIA is due for review (None for one that isn't final)."""
    made = final_date(bia)
    return add_months(made, review_months(bia)) if made else None


def open_draft_of_org(
    directorate: str | None, sub_directorate: str | None, org_group: str | None
) -> BiancaAssessment | None:
    return db.session.scalar(
        db.select(BiancaAssessment).where(
            BiancaAssessment.directorate == directorate,
            BiancaAssessment.sub_directorate == sub_directorate,
            BiancaAssessment.org_group == org_group,
            BiancaAssessment.status.in_(("draft", "in_approval")),
        )
    )


def open_draft_of_group(bia: BiancaAssessment) -> BiancaAssessment | None:
    return open_draft_of_org(bia.directorate, bia.sub_directorate, bia.org_group)


def open_child_draft(src_id: int) -> BiancaAssessment | None:
    return db.session.scalar(
        db.select(BiancaAssessment)
        .where(
            BiancaAssessment.renewal_of_id == src_id,
            BiancaAssessment.status.in_(("draft", "in_approval")),
        )
        .order_by(BiancaAssessment.id.desc())
        .limit(1)
    )


def latest_org_for(bia: BiancaAssessment) -> tuple[str | None, str | None, str | None]:
    """Return the active Master Data path if `bia`'s unit was renamed/moved, else `bia`'s path."""
    timeline = org_changes.unit_timeline(
        (bia.directorate or "", bia.sub_directorate or "", bia.org_group or "")
    )
    unit = timeline.get("organization_unit")
    if unit and unit.get("exists") and unit.get("is_active"):
        return (unit.get("directorate"), unit.get("sub_directorate"), unit.get("org_group"))
    return (bia.directorate, bia.sub_directorate, bia.org_group)


def owner_for(src: BiancaAssessment, actor: User) -> User:
    """The final BIA's owner, when they can still work on BIAs; otherwise whoever renews it."""
    owner = src.created_by
    if owner is not None and owner.is_active and "bianca.access" in rbac.permission_codes(owner):
        return owner
    return actor


def can_start(src: BiancaAssessment, user: User | None, permissions: list[str]) -> bool:
    """Start renewal on a final BIA: its owner, someone of its Group who can create BIAs, or
    whoever runs renewals in Monitoring."""
    from . import assessments

    if user is None or src.status != "final":
        return False
    if "bianca.approval.manage" in permissions or assessments.VIEW_ALL in permissions:
        return True
    return "bianca.create" in permissions and (
        assessments.is_owner(src, user) or assessments.same_group(src, user)
    )


def can_start_update(
    src: BiancaAssessment,
    user: User | None,
    permissions: list[str],
    target_org: tuple[str | None, str | None, str | None] | None = None,
) -> bool:
    """Start an org-change update draft on a final BIA; allows users on the unit's new path."""
    if can_start(src, user, permissions):
        return True
    if user is None or src.status != "final" or "bianca.create" not in permissions:
        return False
    org = target_org or latest_org_for(src)
    user_org = (
        (user.directorate or "").strip().casefold(),
        (user.sub_directorate or "").strip().casefold(),
        (user.org_group or "").strip().casefold(),
    )
    target = tuple((part or "").strip().casefold() for part in org)
    return bool(target[2]) and user_org == target


def clone_draft_from(
    src: BiancaAssessment,
    actor: User,
    *,
    ref_no: str,
    target_org: tuple[str | None, str | None, str | None] | None = None,
    reason_override: str = "annual_review",
    live_cfg=None,
    day: date | None = None,
) -> BiancaAssessment:
    """Clone `src` (headers, locations, functions, dependencies) into a new linked draft."""
    from . import assessments

    live_cfg = live_cfg or config.load()
    day = day or today()
    directorate, sub_directorate, org_group = target_org or (
        src.directorate,
        src.sub_directorate,
        src.org_group,
    )
    draft = BiancaAssessment(
        ref_no=ref_no,
        directorate=directorate,
        sub_directorate=sub_directorate,
        org_group=org_group,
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
        created_by_id=owner_for(src, actor).id,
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
    draft.alternates = assessments.copied_alternates(src)
    assessments.sync_alternate_columns(draft)
    draft.renewal_of = src
    windows.stamp(
        draft,
        windows.check_start(
            live_cfg,
            draft,
            is_renewal=(reason_override == "annual_review"),
            reason_override=reason_override,
            today=day,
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
    from . import function_master

    function_master.sync(draft)
    return draft


def copy_attachments(src: BiancaAssessment, draft: BiancaAssessment) -> None:
    """The final BIA's files, as they are now (its history of organisation structures stays
    with it)."""
    for row in src.attachments:
        if row.superseded_at is not None:
            continue
        draft.attachments.append(
            BiancaAttachment(
                purpose=row.purpose,
                filename=row.filename,
                content_type=row.content_type,
                size=row.size,
                sha256=row.sha256,
                data=row.data,
                uploaded_by_id=row.uploaded_by_id,
                created_at=now_utc(),
            )
        )


def link(
    src: BiancaAssessment,
    draft: BiancaAssessment,
    actor: User,
    *,
    is_org_update: bool = False,
) -> None:
    """After the copy: link the draft to the final BIA, log it, and tell the owner."""
    draft.renewal_of_id = src.id
    copy_attachments(src, draft)
    for fn_src, fn_new in zip(src.functions, draft.functions, strict=False):
        for dep_src, dep_new in zip(fn_src.dependencies, fn_new.dependencies, strict=False):
            dep_new.up_justification = dep_src.up_justification
            dep_new.down_justification = dep_src.down_justification
    db.session.flush()
    if is_org_update:
        activity.log(
            draft,
            "update_started",
            actor,
            f"Updates {src.ref_no or 'a final BIA'}",
            mirror_audit=False,
        )
        activity.log(
            src, "update_created", actor, f"Update draft {draft.ref_no}", mirror_audit=False
        )
        activity.record(
            "update_started", draft, actor, renewal_of=src.ref_no, status_to=draft.status
        )
        activity.record("update_created", src, actor, draft_ref=draft.ref_no)
    else:
        activity.log(
            draft,
            "renewal_started",
            actor,
            f"Renews {src.ref_no or 'a final BIA'}",
            mirror_audit=False,
        )
        activity.log(
            src, "renewal_created", actor, f"Renewal draft {draft.ref_no}", mirror_audit=False
        )
        activity.record(
            "renewal_started", draft, actor, renewal_of=src.ref_no, status_to=draft.status
        )
        activity.record("renewal_created", src, actor, draft_ref=draft.ref_no)
    owner = draft.created_by
    assigned = None
    from . import organization

    assigned = organization.assigned_owner(draft)
    should_notify = (owner is not None and owner.id != actor.id) or (
        assigned is not None and assigned.id != actor.id
    )
    if should_notify:
        from . import approval

        heading = (
            f"Update draft for {src.ref_no or 'your BIA'} is ready"
            if is_org_update
            else f"Renewal of {src.ref_no or 'your BIA'} is ready to fill in"
        )
        action_verb = (
            "started the organization update for" if is_org_update else "started the renewal of"
        )
        approval._notify_owner(
            draft,
            heading,
            [
                f"{actor.display_name} {action_verb} {src.ref_no or 'your BIA'}: a "
                "draft copied from it is ready for you to review, update and submit."
            ],
            config.load(draft),
            template_key="renewal_draft_created",
            context={
                "source_ref_no": src.ref_no or f"BIA #{src.id}",
                "actor_name": actor.display_name or actor.username,
            },
        )


def start(src: BiancaAssessment, actor: User, permissions: list[str]) -> BiancaAssessment:
    """Start renewal on one final BIA (its page): the new draft, or why it can't be made."""
    if not can_start(src, actor, permissions):
        raise ValidationFailed({"renewal": "Only a final BIA of your Group can be renewed."})
    from . import monitoring

    result = monitoring.generate_renewals([src.id], actor, permissions, commit=False)
    if result["created"]:
        return db.session.get(BiancaAssessment, result["created"][0]["id"])
    reason = (result["skipped"] or result["refused"])[0]["reason"]
    raise ValidationFailed({"renewal": reason})


def start_update(src: BiancaAssessment, actor: User, permissions: list[str]) -> BiancaAssessment:
    """Create an org-change update draft (-R1) from a Final BIA marked Need Update."""
    from . import assessments

    if src.status != "final":
        raise ValidationFailed({"update": "Only a final BIA can be updated."})
    if not src.needs_update:
        raise ValidationFailed({"update": "This BIA is not flagged as Need Update."})
    if existing_child := open_child_draft(src.id):
        child_ref = existing_child.ref_no or f"#{existing_child.id}"
        raise ValidationFailed({"update": f"Update draft {child_ref} is already open."})
    target_org = latest_org_for(src)
    if not can_start_update(src, actor, permissions, target_org):
        raise ValidationFailed({"update": "Only a final BIA of your Group can be updated."})
    if existing_org := open_draft_of_org(*target_org):
        org_ref = existing_org.ref_no or "A BIA"
        group_name = target_org[2] or "this Group"
        raise ValidationFailed({"update": f"{org_ref} is already open for {group_name}."})
    draft = clone_draft_from(
        src,
        actor,
        ref_no=assessments.next_revision_ref_no(src.ref_no),
        target_org=target_org,
        reason_override="org_change",
    )
    link(src, draft, actor, is_org_update=True)
    return draft


def today() -> date:
    return local_today()
