"""BCP > Manage: the renewal (pengkinian) of a final BCP (decision 7 Dec 2026).

A final BCP is never changed: it was signed as it is and stays in force while its next version is
written. Start renewal makes a new draft BCP of the same Group with a new number, the next document
version (1.0, 2.0, 3.0: every renewal goes through the full Proposal for Approval) and a copy of
everything the unit filled in, linked to the final one by `renewal_of_id`. When the Group has a
newer final BIA, the draft says so ("Review and sync") as any other draft does, so the coordinator
sees what the BIA changes before it is copied (D66).

Template ver.23: Proposal for Approval "Pengkinian tahunan dokumen BCP", Bab 1.7 and Bab 9 (a
renewal is due yearly and whenever the business, the organization, key people or the rules
change), and the Histori dokumen table. When the new version becomes final, the approval module
calls `supersede_previous` so the old one stops being in force.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden

from ...extensions import db
from ...models import (
    BcpAttachment,
    BcpContact,
    BcpEvent,
    BcpFunction,
    BcpHistory,
    BcpPerson,
    BcpPlan,
    BcpReadinessItem,
    BcpWorkaround,
    User,
)
from ..admin import audit, rbac
from ..scca.workdays import local_today
from . import attachments, images, plans

IN_PROGRESS = ("draft", "in_approval")
RIGHTS = "Only the Group's BCM coordinator or alternate, or BCM Admin, can renew its BCP."
# The history row of a renewal (Histori dokumen, "Bagian yang Direvisi").
RENEWAL_SECTIONS = "Pengkinian dokumen BCP (dari {ref_no} versi {version}.0)"


def running_for(path: tuple[str, str, str]) -> BcpPlan | None:
    """The Group's BCP being written or approved (a first BCP or a renewal), if any."""
    query = db.select(BcpPlan).where(BcpPlan.status.in_(IN_PROGRESS))
    for field, value in zip(plans.PATH, path, strict=True):
        query = query.where(plans._normalised(getattr(BcpPlan, field)) == value)
    return db.session.scalar(query.order_by(BcpPlan.id.desc()).limit(1))


def latest_final_plan(path: tuple[str, str, str]) -> BcpPlan | None:
    """The Group's BCP in force: its latest final one."""
    query = db.select(BcpPlan).where(BcpPlan.status == "final")
    for field, value in zip(plans.PATH, path, strict=True):
        query = query.where(plans._normalised(getattr(BcpPlan, field)) == value)
    return db.session.scalar(query.order_by(BcpPlan.doc_version.desc(), BcpPlan.id.desc()).limit(1))


def renewal_of(plan: BcpPlan) -> BcpPlan | None:
    """The renewal written from this final BCP that is still being written or approved."""
    return db.session.scalar(
        db.select(BcpPlan)
        .where(BcpPlan.renewal_of_id == plan.id, BcpPlan.status.in_(IN_PROGRESS))
        .order_by(BcpPlan.id.desc())
        .limit(1)
    )


def _may_renew(plan: BcpPlan, user: User) -> bool:
    """As making a BCP: the Group's BCM coordinator or alternate (of the BCP, or of the Group's
    latest final BIA when it names someone else), or a holder of bcp.manage_all."""
    codes = rbac.permission_codes(user)
    if plans.MANAGE_ALL in codes:
        return True
    if "bcp.create" not in codes:
        return False
    latest = plans.latest_final_for(plan)
    coordinators = {plan.coordinator_id, plan.alternate_id}
    if latest is not None:
        coordinators |= {latest.bcm_coordinator_id, latest.bcm_alternate_id}
    return user.id in coordinators - {None}


def refusal(plan: BcpPlan, user: User) -> str | None:
    """Why `user` can't start a renewal of `plan` now (None when they can)."""
    if plan.status != "final":
        return "Only a final BCP is renewed."
    if not _may_renew(plan, user):
        return RIGHTS
    path = plans.path_of(plan)
    running = running_for(path)
    if running is not None:
        return f"{running.ref_no} is already being written for this Group."
    newest = latest_final_plan(path)
    if newest is not None and newest.id != plan.id:
        return f"{newest.ref_no} is the Group's BCP in force: renew that one."
    if plans.no_longer_required(plan):
        return "The Group's latest final BIA has no business critical function."
    return None


def can_renew(plan: BcpPlan, user: User) -> bool:
    return refusal(plan, user) is None


def _copy_functions(source: BcpPlan, draft: BcpPlan) -> dict[int, BcpFunction]:
    copied: dict[int, BcpFunction] = {}
    for fn in source.functions:
        new = BcpFunction(
            seq=fn.seq,
            source_function_id=fn.source_function_id,
            name=fn.name,
            category=fn.category,
            expected_mtd=fn.expected_mtd,
            mtd_hours=fn.mtd_hours,
            apps=[dict(app) for app in fn.apps or []],
            in_bia=fn.in_bia,
            fields={code: dict(values) for code, values in (fn.fields or {}).items()},
            staff_required=fn.staff_required,
            recovery_priority=fn.recovery_priority,
            recovery_order=fn.recovery_order,
            recovery_unit=fn.recovery_unit,
            min_staff=fn.min_staff,
            skills=fn.skills,
            staff_note=fn.staff_note,
        )
        draft.functions.append(new)
        copied[fn.id] = new
    return copied


def _copy_rows(source: BcpPlan, draft: BcpPlan) -> None:
    for person in source.people:
        draft.people.append(
            BcpPerson(
                seq=person.seq,
                team=person.team,
                crisis_role=person.crisis_role,
                user_id=person.user_id,
                name=person.name,
                position=person.position,
                phone_mobile=person.phone_mobile,
                phone_office=person.phone_office,
            )
        )
    for contact in source.contacts:
        draft.contacts.append(
            BcpContact(
                seq=contact.seq,
                kind=contact.kind,
                name=contact.name,
                organization=contact.organization,
                service=contact.service,
                phone_mobile=contact.phone_mobile,
                phone_office=contact.phone_office,
                fax=contact.fax,
                email=contact.email,
                source=contact.source,
            )
        )
    for item in source.readiness:
        draft.readiness.append(
            BcpReadinessItem(
                seq=item.seq,
                kind=item.kind,
                category=item.category,
                item=item.item,
                note=item.note,
                quantity=item.quantity,
                source=item.source,
            )
        )
    for row in source.history:
        draft.history.append(
            BcpHistory(
                seq=row.seq,
                version_label=row.version_label,
                date=row.date,
                changed_sections=row.changed_sections,
                revised_by=row.revised_by,
            )
        )
    # The lampiran images and the appendix document; never an approval's on-behalf evidence.
    for row in source.attachments:
        if row.purpose in images.PURPOSES or row.purpose == attachments.APPENDIX:
            draft.attachments.append(
                BcpAttachment(
                    purpose=row.purpose,
                    filename=row.filename,
                    content_type=row.content_type,
                    size=row.size,
                    sha256=row.sha256,
                    data=row.data,
                    uploaded_by_id=row.uploaded_by_id,
                )
            )


def _function_ids(value: str | list | None, copied: dict[int, BcpFunction]) -> str | list | None:
    """A procedure row's functions ("all" or old function ids) as the copied functions' ids."""
    if not isinstance(value, list):
        return value
    return [copied[old].id for old in value if old in copied]


def start(plan: BcpPlan, revision: int, actor: User) -> BcpPlan:
    """Make the next version of a final BCP as a draft, copying what the unit filled in."""
    if not _may_renew(plan, actor):
        raise Forbidden(RIGHTS)
    if reason := refusal(plan, actor):
        raise Conflict(reason)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    version = (plan.doc_version or 1) + 1
    draft = BcpPlan(
        ref_no=plans.next_ref_no(local_today()),
        name=plan.name,
        config_version_id=plan.config_version_id,
        bia_assessment_id=plan.bia_assessment_id,
        bia_ref_no=plan.bia_ref_no,
        bia_finalised_at=plan.bia_finalised_at,
        directorate=plan.directorate,
        sub_directorate=plan.sub_directorate,
        org_group=plan.org_group,
        group_description=plan.group_description,
        status="draft",
        doc_version=version,
        renewal_of_id=plan.id,
        coordinator_id=plan.coordinator_id,
        alternate_id=plan.alternate_id,
        signoff_users=dict(plan.signoff_users or {}),
        locations=plan.locations,
        escalation=plan.escalation,
        # A new rationale and summary of changes for this version's Proposal for Approval.
        proposal={"rational": "", "changes": []},
        condition_options=plan.condition_options,
        created_by_id=actor.id,
        updated_by_id=actor.id,
    )
    copied = _copy_functions(plan, draft)
    _copy_rows(plan, draft)
    draft.history.append(
        BcpHistory(
            seq=len(draft.history) + 1,
            version_label=f"{version}.0",
            date=local_today(),
            changed_sections=RENEWAL_SECTIONS.format(
                ref_no=plan.ref_no, version=plan.doc_version or 1
            ),
            revised_by=actor.display_name or actor.email,
        )
    )
    draft.events.append(
        BcpEvent(action="renewal_started", actor_id=actor.id, detail={"renews": plan.ref_no})
    )
    # The functions get their ids here, before the procedure rows point at them.
    plans.add_numbered(draft)
    for row in plan.workarounds:
        draft.workarounds.append(
            BcpWorkaround(
                condition_code=row.condition_code,
                seq=row.seq,
                scenario_code=row.scenario_code,
                scenario_name=row.scenario_name,
                procedure_code=row.procedure_code,
                procedure=row.procedure,
                form=row.form,
                pic=row.pic,
                functions=_function_ids(row.functions, copied),
            )
        )
    plan.events.append(
        BcpEvent(action="renewal_started", actor_id=actor.id, detail={"renewal": draft.ref_no})
    )
    audit.record(
        "bcp.renewal_started",
        actor,
        target=draft,
        detail={"ref_no": draft.ref_no, "renews": plan.ref_no, "doc_version": version},
    )
    db.session.commit()
    return draft


def discard(plan: BcpPlan, revision: int, actor: User) -> BcpPlan:
    """Stop a renewal that is not wanted: the draft is cancelled (kept, with its history) and the
    final BCP it renews stays in force. A first BCP is never discarded here."""
    if plan.renewal_of_id is None:
        raise Conflict("Only a renewal can be discarded.")
    if reason := plans.edit_refusal(plan, actor):
        raise Forbidden(reason) if plan.status == "draft" else Conflict(reason)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    plan.status = "cancelled"
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(BcpEvent(action="renewal_discarded", actor_id=actor.id))
    audit.record("bcp.renewal_discarded", actor, target=plan, detail={"ref_no": plan.ref_no})
    db.session.commit()
    return plan


def supersede_previous(plan: BcpPlan) -> BcpPlan | None:
    """For the approval module, when `plan` becomes final: the BCP it renews stops being in
    force. Returns that BCP (None when `plan` renews nothing). The caller commits."""
    previous = db.session.get(BcpPlan, plan.renewal_of_id) if plan.renewal_of_id else None
    if previous is None or previous.status != "final":
        return None
    previous.status = "superseded"
    previous.revision += 1
    previous.events.append(BcpEvent(action="superseded", detail={"by": plan.ref_no}))
    return previous


def ref(plan: BcpPlan | None) -> dict | None:
    if plan is None:
        return None
    return {
        "id": plan.id,
        "ref_no": plan.ref_no,
        "doc_version": plan.doc_version,
        "status": plan.status,
    }
