"""Customizable BCP email templates and data summary fields.

Configured in Administration > BCP configuration > Email templates, and persisted in the
existing `audit_events` table (`event='bcp.email_templates_updated'`) so changes take effect
immediately without extra tables or migrations while keeping a full audit log.
"""

from __future__ import annotations

from typing import Any

from ...extensions import db
from ...models import BiancaAssessment, User
from ...models.bcp.plan import BcpPlan
from ..admin import mail
from ..admin.email_templates_common import (
    FieldMeta,
    TemplateSpec,
    VariableMeta,
    get_config,
    render_parts,
    render_preview,
    save_templates,
    saved_map,
)
from . import monitoring

EVENT_CODE = "bcp.email_templates_updated"

FIELD_CATALOG: tuple[FieldMeta, ...] = (
    FieldMeta("org_group", "Group", "Enterprise Risk"),
    FieldMeta("sub_directorate", "Sub-Directorate", "Enterprise Risk Management"),
    FieldMeta("directorate", "Directorate", "Risk Management"),
    FieldMeta("ref_no", "BCP ref. no.", "BCP-2026-0001"),
    FieldMeta("name", "BCP name", "Enterprise Risk BCP"),
    FieldMeta("bia_ref_no", "Source BIA", "BIA-2026-0022"),
    FieldMeta("doc_version", "Document version", "ver.1"),
    FieldMeta("submitted_by", "Prepared by", "Alan Coordinator"),
    FieldMeta("coordinator", "BCM Coordinator", "Alan Coordinator"),
    FieldMeta("pending_step", "Current Approval Step", "Group Head / IMT"),
    FieldMeta("renewal_date", "Annual Review Due Date", "15 Nov 2027"),
    FieldMeta("status", "Plan Status", "In Approval"),
)
VALID_FIELD_KEYS = {item.key for item in FIELD_CATALOG}
FIELD_META_BY_KEY = {item.key: item for item in FIELD_CATALOG}

VARIABLES: tuple[VariableMeta, ...] = (
    VariableMeta("ref_no", "[BCP Reference No.]", "BCP Reference No.", "BCP-2026-0001"),
    VariableMeta("name", "[BCP Name]", "BCP Name", "Enterprise Risk BCP"),
    VariableMeta("bia_ref_no", "[Source BIA]", "Source BIA", "BIA-2026-0022"),
    VariableMeta("doc_version", "[Document Version]", "Document Version", "ver.1"),
    VariableMeta("group", "[Group]", "Group", "Enterprise Risk", bold_in_body=True),
    VariableMeta(
        "sub_directorate", "[Sub-Directorate]", "Sub-Directorate", "Enterprise Risk Management"
    ),
    VariableMeta("directorate", "[Directorate]", "Directorate", "Risk Management"),
    VariableMeta(
        "step_title",
        "[Approval Step]",
        "Approval Step",
        "Group Head / IMT",
        bold_in_body=True,
    ),
    VariableMeta("actor_name", "[Initiator]", "Initiator", "Claudio Nehemia"),
    VariableMeta("approver_name", "[Assigned Approver]", "Assigned Approver", "Gina Group Head"),
    VariableMeta(
        "new_signer", "[Replacement Approver]", "Replacement Approver", "Hadi Backup Approver"
    ),
    VariableMeta(
        "reason",
        "[Remarks / Justification]",
        "Remarks / Justification",
        "Please clarify fallback contact numbers for Priority Banking.",
    ),
    VariableMeta(
        "days_waiting",
        "[Working Days Pending]",
        "Working Days Pending",
        "11",
        bold_in_body=True,
    ),
    VariableMeta("days_left", "[Days Remaining]", "Days Remaining", "14"),
    VariableMeta("days_overdue", "[Days Overdue]", "Days Overdue", "10", bold_in_body=True),
    VariableMeta(
        "renewal_date",
        "[Annual Review Due Date]",
        "Annual Review Due Date",
        "15 Nov 2027",
        bold_in_body=True,
    ),
    VariableMeta(
        "assignment_summary",
        "[Assignment Summary]",
        "Assignment Summary",
        "BCM reassigned Group Head / IMT for Enterprise Risk to you.",
    ),
)

VAR_BY_KEY = {v.key: v for v in VARIABLES}
VAR_KEY_BY_TAG_INNER = {v.tag[1:-1].lower(): v.key for v in VARIABLES}
VAR_KEY_BY_TAG_INNER.update({v.key.lower(): v.key for v in VARIABLES})
VAR_KEY_BY_TAG_INNER.update(
    {
        "org_group": "group",
        "bcp ref. no.": "ref_no",
        "source bia": "bia_ref_no",
        "sub directorate": "sub_directorate",
        "sender name": "actor_name",
        "approver name": "approver_name",
        "new approver": "new_signer",
        "note / reason": "reason",
        "days waiting": "days_waiting",
        "renewal date": "renewal_date",
    }
)
SAMPLE_VARS: dict[str, str] = {v.key: v.sample for v in VARIABLES}

APPROVAL_SUMMARY_FIELDS = (
    "org_group",
    "directorate",
    "ref_no",
    "name",
    "bia_ref_no",
)
REMINDER_SUMMARY_FIELDS = (
    "org_group",
    "directorate",
    "ref_no",
    "bia_ref_no",
)

TEMPLATE_SPECS: tuple[TemplateSpec, ...] = (
    TemplateSpec(
        key="approval_turn",
        category="Approval & Sign-off",
        label="Sign-off Approval Request",
        description=(
            "Dispatched to the designated signer when a BCP advances to their sign-off stage."
        ),
        default_subject="BCP [BCP Reference No.] waits for your sign-off",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "The Business Continuity Plan for [Group] waits for your sign-off "
            "at step [Approval Step]."
        ),
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
        ),
        has_email_actions=False,
        default_link_label="Review BCP in BCM Tools",
    ),
    TemplateSpec(
        key="reminder_manual",
        category="Reminders & Escalation",
        label="Manual Approval Follow-up",
        description=(
            "Dispatched when BCM or an administrator sends a follow-up reminder "
            "from BCP Monitoring or the Approval Board."
        ),
        default_subject="Reminder: BCP waiting for your approval – [BCP Reference No.] – [Group]",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "[Initiator] sent a reminder: this BCP has been waiting "
            "[Working Days Pending] working days at step [Approval Step].\n"
            "Please review it in BCM Tools."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "actor_name",
            "step_title",
            "days_waiting",
            "approver_name",
        ),
        has_email_actions=False,
        default_link_label="Open BCP in BCM Tools",
    ),
    TemplateSpec(
        key="reminder_auto",
        category="Reminders & Escalation",
        label="Scheduled Approval Reminder",
        description=(
            "Dispatched automatically on working days according to the BCP reminder schedule."
        ),
        default_subject="Reminder: BCP waiting for your approval – [BCP Reference No.] – [Group]",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "This BCP has been waiting [Working Days Pending] working days for your sign-off "
            "at step [Approval Step].\n"
            "Please review it in BCM Tools."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "days_waiting",
            "approver_name",
        ),
        has_email_actions=False,
        default_link_label="Review the BCP in BCM Tools",
    ),
    TemplateSpec(
        key="escalation",
        category="Reminders & Escalation",
        label="Overdue Approval Escalation",
        description=(
            "Dispatched to BCM, escalation recipients, supervisors, and coordinators once a "
            "pending BCP approval step exceeds the escalation threshold."
        ),
        default_subject=(
            "Escalated BCP approval ([Working Days Pending] working days): "
            "[BCP Reference No.] – [Group]"
        ),
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "This BCP has been waiting [Working Days Pending] working days at step "
            "[Approval Step] ([Assigned Approver]).\n"
            "It has passed the escalation threshold set in BCP reminders."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "approver_name",
            "days_waiting",
        ),
        has_email_actions=False,
        default_link_label="Open BCP in BCM Tools",
    ),
    TemplateSpec(
        key="returned",
        category="Approval & Sign-off",
        label="Returned for Changes",
        description="Dispatched to BCP owners when a signer returns the plan for revisions.",
        default_subject="BCP [BCP Reference No.] was returned for changes",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "[Initiator] ([Approval Step]) returned this BCP:\n"
            "[Remarks / Justification]\n"
            "Update it in BCP > Manage and submit it again."
        ),
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "actor_name",
            "step_title",
            "reason",
        ),
        has_email_actions=False,
        default_link_label="Edit BCP in Manage",
    ),
    TemplateSpec(
        key="approved_final",
        category="Approval & Sign-off",
        label="Final Approval Confirmation",
        description="Dispatched to BCP owners once every sign-off step has approved the plan.",
        default_subject="BCP [BCP Reference No.] is approved",
        default_heading="[BCP Reference No.] – [Group]",
        default_body="Every sign-off step approved [BCP Reference No.]: it is final now.",
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
        ),
        has_email_actions=False,
        default_link_label="Open final BCP",
    ),
    TemplateSpec(
        key="reassigned_to",
        category="Approval & Sign-off",
        label="Approval Reassignment (Designated Signer)",
        description="Dispatched to the replacement signer assigned to a BCP approval step.",
        default_subject="BCP [BCP Reference No.] step reassigned to you",
        default_heading="[BCP Reference No.] – [Group]",
        default_body="[Assignment Summary]\nReason: [Remarks / Justification]",
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "reason",
            "assignment_summary",
        ),
        has_email_actions=False,
        default_link_label="Review BCP in BCM Tools",
    ),
    TemplateSpec(
        key="reassigned_from",
        category="Approval & Sign-off",
        label="Approval Reassignment (Previous Signer)",
        description="Dispatched to the previous signer confirming the approval step transfer.",
        default_subject="BCP [BCP Reference No.] step reassigned",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "BCM reassigned [Approval Step] for [Group] to [Replacement Approver].\n"
            "Reason: [Remarks / Justification]"
        ),
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "new_signer",
            "reason",
        ),
        has_email_actions=False,
        default_link_label="Open BCP",
    ),
    TemplateSpec(
        key="approved_on_behalf",
        category="Approval & Sign-off",
        label="Approval Recorded on Behalf",
        description=(
            "Dispatched to the designated signer when BCM records approval on their behalf."
        ),
        default_subject="BCP [BCP Reference No.] approved on your behalf",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "BCM recorded approval for [Approval Step] on your behalf.\n"
            "Note: [Remarks / Justification]"
        ),
        default_fields=APPROVAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "reason",
        ),
        has_email_actions=False,
        default_link_label="Open BCP",
    ),
    TemplateSpec(
        key="renewal_due",
        category="Annual Review & Renewal",
        label="Annual Review Due Notice",
        description=(
            "Dispatched prior to the BCP annual review deadline via manual or scheduled notices."
        ),
        default_subject="BCP review due in [Days Remaining] days: [BCP Reference No.] – [Group]",
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "The review of the BCP of [Group] is due on [Annual Review Due Date] "
            "([Days Remaining] days left), when its BIA is due for renewal.\n"
            "The BCP follows its BIA: renew the Group's BIA, then bring the BCP up to the new "
            "BIA in BCP > Manage."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "renewal_date",
            "days_left",
            "actor_name",
        ),
        has_email_actions=False,
        default_link_label="Open BCP in BCM Tools",
    ),
    TemplateSpec(
        key="renewal_overdue",
        category="Annual Review & Renewal",
        label="Overdue Annual Review Notice",
        description=(
            "Dispatched when a final BCP passes its annual review due date without renewal."
        ),
        default_subject=(
            "Overdue BCP review ([Days Overdue] days overdue): [BCP Reference No.] – [Group]"
        ),
        default_heading="[BCP Reference No.] – [Group]",
        default_body=(
            "The BCP of [Group] passed its review date on [Annual Review Due Date] "
            "([Days Overdue] days overdue).\n"
            "Renew the Group's BIA, then bring the BCP up to it as soon as possible."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "name",
            "bia_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "renewal_date",
            "days_overdue",
            "actor_name",
        ),
        has_email_actions=False,
        default_link_label="Open BCP in BCM Tools",
    ),
)

SPECS_BY_KEY = {spec.key: spec for spec in TEMPLATE_SPECS}

STATUS_LABELS = {
    "draft": "Draft",
    "in_approval": "In Approval",
    "final": "Final",
    "invalid": "Invalid",
}


def get() -> dict[str, Any]:
    """Return active BCP email templates, metadata catalog, and last-updated info."""
    return get_config(EVENT_CODE, TEMPLATE_SPECS, FIELD_CATALOG, VAR_BY_KEY, VALID_FIELD_KEYS)


def save(data: dict, actor: User | None) -> dict[str, Any]:
    """Validate and persist updated BCP email templates to `audit_events`."""
    return save_templates(
        EVENT_CODE,
        data,
        actor,
        TEMPLATE_SPECS,
        FIELD_CATALOG,
        VAR_BY_KEY,
        VALID_FIELD_KEYS,
        "Choose valid BCP summary fields.",
    )


def _user_label(user_id: int | None) -> str | None:
    user = db.session.get(User, user_id) if user_id else None
    if user is None:
        return None
    return user.display_name or user.email or user.username


def _plan_field_values(
    plan: BcpPlan,
    *,
    renewal_date_str: str | None = None,
) -> dict[str, str]:
    submitted_by = _user_label(plan.created_by_id) or "—"
    coordinator = _user_label(plan.coordinator_id) or submitted_by
    pending = monitoring.pending_signoff(plan)
    pending_step = pending.title if pending is not None else (plan.pending_step or "—")

    due = renewal_date_str
    if due is None and plan.status == "final":
        due_d = monitoring.due_date(plan)
        if due_d is not None:
            due = f"{due_d:%d %b %Y}"

    bia_ref = plan.bia_ref_no
    if not bia_ref and plan.bia_assessment_id:
        bia = db.session.get(BiancaAssessment, plan.bia_assessment_id)
        if bia is not None:
            bia_ref = bia.ref_no

    return {
        "ref_no": plan.ref_no or f"BCP #{plan.id}",
        "name": plan.name or "—",
        "bia_ref_no": bia_ref or "—",
        "doc_version": f"ver.{plan.doc_version}" if plan.doc_version else "—",
        "org_group": plan.org_group or "—",
        "sub_directorate": plan.sub_directorate or "—",
        "directorate": plan.directorate or "—",
        "submitted_by": submitted_by,
        "coordinator": coordinator,
        "pending_step": pending_step,
        "renewal_date": due or "—",
        "status": STATUS_LABELS.get(plan.status, plan.status.replace("_", " ").capitalize()),
    }


def render_email(
    key: str,
    plan: BcpPlan,
    *,
    context: dict[str, object] | None = None,
    link: str,
    link_label: str | None = None,
) -> tuple[str, str]:
    """Render `(subject, html_layout_body)` for `key` using saved template & `plan` data."""
    spec = SPECS_BY_KEY[key]
    templates, _ = saved_map(EVENT_CODE, TEMPLATE_SPECS, VALID_FIELD_KEYS)
    entry = templates[key]
    ctx = context or {}
    renewal_date_str = str(ctx["renewal_date"]) if ctx.get("renewal_date") else None
    field_values = _plan_field_values(plan, renewal_date_str=renewal_date_str)
    variables = {
        "ref_no": field_values["ref_no"],
        "name": field_values["name"],
        "bia_ref_no": field_values["bia_ref_no"],
        "doc_version": field_values["doc_version"],
        "group": field_values["org_group"],
        "sub_directorate": field_values["sub_directorate"],
        "directorate": field_values["directorate"],
        "step_title": str(ctx.get("step_title") or field_values["pending_step"]),
        "actor_name": str(ctx.get("actor_name") or "BCM Administration"),
        "approver_name": str(ctx.get("approver_name") or "Unassigned"),
        "new_signer": str(ctx.get("new_signer") or "—"),
        "reason": str(ctx.get("reason") or "—"),
        "days_waiting": str(
            ctx.get("days_waiting") if ctx.get("days_waiting") is not None else "0"
        ),
        "days_left": str(ctx.get("days_left") if ctx.get("days_left") is not None else "0"),
        "days_overdue": str(
            ctx.get("days_overdue") if ctx.get("days_overdue") is not None else "0"
        ),
        "renewal_date": field_values["renewal_date"],
        "assignment_summary": str(ctx.get("assignment_summary") or ""),
    }
    subject, heading, body_html = render_parts(
        entry,
        variables,
        field_values,
        FIELD_META_BY_KEY,
        VAR_BY_KEY,
        VAR_KEY_BY_TAG_INNER,
    )
    html = mail.layout(heading, body_html, link, link_label or spec.default_link_label)
    return subject, html


def preview(data: dict) -> dict[str, Any]:
    """Render a live HTML preview for one BCP template using sample plan data."""
    return render_preview(
        data,
        SPECS_BY_KEY,
        FIELD_CATALOG,
        FIELD_META_BY_KEY,
        SAMPLE_VARS,
        VAR_BY_KEY,
        VAR_KEY_BY_TAG_INNER,
        "https://bcm.cimbniaga.co.id/bcp/approval/1",
    )
