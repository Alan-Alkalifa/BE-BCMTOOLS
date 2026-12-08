"""Customizable BIANCA email templates and data summary fields.

Configured in Administration > BIA configuration > Email templates, and persisted in the
existing `audit_events` table (`event='bianca.email_templates_updated'`) so changes take effect
immediately without extra tables or migrations while keeping a full audit log.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from typing import Any

from ...errors import ValidationFailed
from ...extensions import db
from ...models import AuditEvent, BiancaAssessment, User
from ...models.bianca import constants as c
from ..admin import audit, mail
from ..admin.mail_layout import LOGO_CID, LOGO_PATH
from . import calculator as calc

EVENT_CODE = "bianca.email_templates_updated"
_CURLY_RE = re.compile(r"\{([a-z0-9_]+)\}")
_BRACKET_RE = re.compile(r"\[([^\[\]\r\n]{1,60})\]")
_MAX_SUBJECT_LEN = 200
_MAX_HEADING_LEN = 200
_MAX_BODY_LEN = 4000


@dataclass(frozen=True, slots=True)
class FieldMeta:
    key: str
    label: str
    sample: str


FIELD_CATALOG: tuple[FieldMeta, ...] = (
    FieldMeta("org_group", "Group", "Enterprise Risk"),
    FieldMeta("sub_directorate", "Sub-Directorate", "Enterprise Risk Management"),
    FieldMeta("directorate", "Directorate", "Risk Management"),
    FieldMeta("ref_no", "BIA Reference No.", "BIA-2026-0022"),
    FieldMeta("highest_criticality", "Highest Criticality", "Business Critical"),
    FieldMeta("shortest_mtd", "Shortest MTD", "4 hours"),
    FieldMeta("functions_count", "Total Business Functions", "6"),
    FieldMeta("submitted_by", "Prepared / Submitted By", "Alan Coordinator"),
    FieldMeta("coordinator", "BCM Coordinator", "Alan Coordinator"),
    FieldMeta("pending_step", "Current Approval Step", "Group Head / IMT (Acknowledged by)"),
    FieldMeta("renewal_date", "Annual Review Due Date", "15 Nov 2027"),
    FieldMeta("status", "Assessment Status", "Pending Approval"),
)
VALID_FIELD_KEYS = {item.key for item in FIELD_CATALOG}
FIELD_META_BY_KEY = {item.key: item for item in FIELD_CATALOG}


@dataclass(frozen=True, slots=True)
class VariableMeta:
    key: str
    tag: str
    label: str
    sample: str
    bold_in_body: bool = False


VARIABLES: tuple[VariableMeta, ...] = (
    VariableMeta("ref_no", "[BIA Reference No.]", "BIA Reference No.", "BIA-2026-0022"),
    VariableMeta(
        "source_ref_no",
        "[Previous BIA Reference No.]",
        "Previous BIA Reference No.",
        "BIA-2025-0008",
    ),
    VariableMeta("group", "[Group]", "Group", "Enterprise Risk", bold_in_body=True),
    VariableMeta(
        "sub_directorate", "[Sub-Directorate]", "Sub-Directorate", "Enterprise Risk Management"
    ),
    VariableMeta("directorate", "[Directorate]", "Directorate", "Risk Management"),
    VariableMeta(
        "step_title",
        "[Approval Step]",
        "Approval Step",
        "Group Head / IMT (Acknowledged by)",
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
        "Further recovery time justification is required for Mobile Banking.",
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
        "2027-11-15",
        bold_in_body=True,
    ),
    VariableMeta(
        "highest_criticality", "[Highest Criticality]", "Highest Criticality", "Business Critical"
    ),
    VariableMeta("shortest_mtd", "[Shortest MTD]", "Shortest MTD", "4 hours"),
    VariableMeta("functions_count", "[Total Business Functions]", "Total Business Functions", "6"),
    VariableMeta("submitted_by", "[Prepared By]", "Prepared By", "Alan Coordinator"),
)

VAR_BY_KEY = {v.key: v for v in VARIABLES}
# Case-insensitive lookup from bracket label (without `[` and `]`) -> canonical key
VAR_KEY_BY_TAG_INNER = {v.tag[1:-1].lower(): v.key for v in VARIABLES}
VAR_KEY_BY_TAG_INNER.update({v.key.lower(): v.key for v in VARIABLES})
VAR_KEY_BY_TAG_INNER.update(
    {
        "org_group": "group",
        "bia ref. no.": "ref_no",
        "previous bia ref. no.": "source_ref_no",
        "sub directorate": "sub_directorate",
        "sender name": "actor_name",
        "approver name": "approver_name",
        "new approver": "new_signer",
        "note / reason": "reason",
        "days waiting": "days_waiting",
        "renewal date": "renewal_date",
        "business functions": "functions_count",
        "submitted by": "submitted_by",
    }
)

SAMPLE_VARS: dict[str, str] = {v.key: v.sample for v in VARIABLES}


@dataclass(frozen=True, slots=True)
class TemplateSpec:
    key: str
    category: str
    label: str
    description: str
    default_subject: str
    default_heading: str
    default_body: str
    default_fields: tuple[str, ...]
    variables: tuple[str, ...]
    has_email_actions: bool = False
    default_link_label: str = "Open BIA Assessment"


DEFAULT_SUMMARY_FIELDS = (
    "org_group",
    "directorate",
    "ref_no",
    "highest_criticality",
    "shortest_mtd",
    "functions_count",
    "submitted_by",
)

REMINDER_SUMMARY_FIELDS = (
    "org_group",
    "directorate",
    "ref_no",
    "highest_criticality",
    "shortest_mtd",
)

RENEWAL_SUMMARY_FIELDS = (
    "org_group",
    "directorate",
    "ref_no",
    "renewal_date",
    "highest_criticality",
    "shortest_mtd",
)

TEMPLATE_SPECS: tuple[TemplateSpec, ...] = (
    TemplateSpec(
        key="approval_turn",
        category="Approval & Sign-off",
        label="Sign-off Approval Request",
        description=(
            "Dispatched to the designated approver upon BIA submission or progression "
            "to their approval stage."
        ),
        default_subject=("[Action Required] BIA Sign-off Approval — [BIA Reference No.] ([Group])"),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that the Business Impact Analysis (BIA) for [Group] "
            "requires your formal review and sign-off as [Approval Step].\n"
            "Kindly record your decision using the controls below (valid for 7 calendar days), "
            "or access the complete assessment in BCM Tools."
        ),
        default_fields=DEFAULT_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "highest_criticality",
            "shortest_mtd",
            "functions_count",
            "submitted_by",
        ),
        has_email_actions=True,
        default_link_label="Review Complete BIA in BCM Tools",
    ),
    TemplateSpec(
        key="reminder_manual",
        category="Reminders & Escalation",
        label="Manual Approval Follow-up",
        description=(
            "Dispatched when BCM or an administrator initiates a follow-up reminder "
            "from Monitoring or the Approval Board."
        ),
        default_subject=(
            "[Reminder] Pending BIA Sign-off Approval — [BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that [Initiator] has issued a follow-up reminder regarding "
            "the BIA for [Group], which has been pending for [Working Days Pending] working days "
            "at the [Approval Step] stage.\n"
            "Kindly record your decision using the controls below, or review the complete "
            "assessment in BCM Tools."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "actor_name",
            "step_title",
            "days_waiting",
            "approver_name",
        ),
        has_email_actions=True,
        default_link_label="Review Complete BIA in BCM Tools",
    ),
    TemplateSpec(
        key="reminder_auto",
        category="Reminders & Escalation",
        label="Scheduled Approval Reminder",
        description=(
            "Dispatched automatically on working days in accordance with the configured "
            "reminder schedule."
        ),
        default_subject=(
            "[Reminder] Pending BIA Sign-off Approval — [BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "This is a courtesy reminder that the Business Impact Analysis (BIA) for [Group] "
            "has been awaiting your review and sign-off for [Working Days Pending] working days "
            "at the [Approval Step] stage.\n"
            "Kindly record your decision using the controls below, or review the complete "
            "assessment in BCM Tools."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "days_waiting",
            "approver_name",
        ),
        has_email_actions=True,
        default_link_label="Review Complete BIA in BCM Tools",
    ),
    TemplateSpec(
        key="escalation",
        category="Reminders & Escalation",
        label="Overdue Approval Escalation",
        description=(
            "Dispatched to BCM, supervisors, and coordinators once a pending approval "
            "stage exceeds the escalation threshold."
        ),
        default_subject=(
            "[Escalation] Overdue BIA Sign-off ([Working Days Pending] Working Days) — "
            "[BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that the Business Impact Analysis (BIA) for [Group] has been "
            "pending for [Working Days Pending] working days at the [Approval Step] stage "
            "(Assigned Approver: [Assigned Approver]).\n"
            "This assessment has exceeded the configured approval escalation threshold and "
            "requires prompt follow-up."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "approver_name",
            "days_waiting",
        ),
        default_link_label="View BIA in Monitoring",
    ),
    TemplateSpec(
        key="returned",
        category="Approval & Sign-off",
        label="Returned for Amendment",
        description=(
            "Dispatched to the preparer and unit owner when an approver returns a BIA for revision."
        ),
        default_subject=(
            "[Revision Required] BIA Returned for Amendment — [BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — Returned for Amendment",
        default_body=(
            "Please be advised that [Initiator] ([Approval Step]) has returned the Business "
            "Impact Analysis (BIA) for [Group] for revision with the following remarks:\n"
            "[Remarks / Justification]\n"
            "Kindly update the assessment under BIANCA > Manage and resubmit it for approval."
        ),
        default_fields=DEFAULT_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "actor_name",
            "step_title",
            "reason",
            "submitted_by",
        ),
    ),
    TemplateSpec(
        key="approved_final",
        category="Approval & Sign-off",
        label="Final Approval Confirmation",
        description=(
            "Dispatched to the preparer and unit owner upon completion of all required "
            "sign-off stages."
        ),
        default_subject=("[Completed] BIA Final Approval Granted — [BIA Reference No.] ([Group])"),
        default_heading="[BIA Reference No.] — Final Approval Granted",
        default_body=(
            "We are pleased to inform you that all required sign-off stages have approved "
            "the Business Impact Analysis (BIA) [BIA Reference No.] for [Group].\n"
            "This assessment is now officially finalized and recorded in BCM Tools."
        ),
        default_fields=DEFAULT_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "highest_criticality",
            "shortest_mtd",
            "functions_count",
            "submitted_by",
        ),
    ),
    TemplateSpec(
        key="reassigned_to",
        category="Approval & Sign-off",
        label="Approval Reassignment (Designated Approver)",
        description=(
            "Dispatched to the replacement approver assigned to assume an active sign-off stage."
        ),
        default_subject=(
            "[Action Required] BIA Approval Reassigned — [BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that BCM Administration has reassigned the [Approval Step] "
            "sign-off stage for [Group] ([BIA Reference No.]) to your attention.\n"
            "Justification: [Remarks / Justification]\n"
            "Kindly record your decision using the controls below, or review the complete "
            "assessment in BCM Tools."
        ),
        default_fields=REMINDER_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "reason",
            "actor_name",
        ),
        has_email_actions=True,
        default_link_label="Review Complete BIA in BCM Tools",
    ),
    TemplateSpec(
        key="reassigned_from",
        category="Approval & Sign-off",
        label="Approval Reassignment (Previous Approver)",
        description=(
            "Dispatched to the previous approver confirming that the approval stage has "
            "been transferred."
        ),
        default_subject=("[Notice] BIA Approval Stage Reassigned — [BIA Reference No.] ([Group])"),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that BCM Administration has reassigned the [Approval Step] "
            "sign-off stage for [Group] ([BIA Reference No.]) to [Replacement Approver].\n"
            "Justification: [Remarks / Justification]"
        ),
        default_fields=("org_group", "directorate", "ref_no", "pending_step"),
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "new_signer",
            "reason",
        ),
    ),
    TemplateSpec(
        key="approved_on_behalf",
        category="Approval & Sign-off",
        label="Approval Recorded on Behalf",
        description=(
            "Dispatched to the designated approver when BCM records sign-off approval on "
            "their behalf."
        ),
        default_subject=(
            "[Notice] BIA Approval Recorded on Your Behalf — [BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that BCM Administration has recorded sign-off approval for "
            "the [Approval Step] stage on [Group] ([BIA Reference No.]) on your behalf.\n"
            "Remarks: [Remarks / Justification]"
        ),
        default_fields=DEFAULT_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "step_title",
            "reason",
            "actor_name",
        ),
    ),
    TemplateSpec(
        key="renewal_due",
        category="Annual Review & Renewal",
        label="Annual Review Due Notice",
        description=(
            "Dispatched prior to the annual review deadline via scheduled or manual notification."
        ),
        default_subject=(
            "[Annual Review] BIA Renewal Due in [Days Remaining] Days — "
            "[BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that the annual Business Impact Analysis (BIA) review for "
            "[Group] ([BIA Reference No.]) is scheduled for completion by "
            "[Annual Review Due Date] ([Days Remaining] calendar days remaining).\n"
            "Kindly initiate and prepare the annual review in BIANCA prior to the due date."
        ),
        default_fields=RENEWAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "renewal_date",
            "days_left",
            "actor_name",
        ),
        default_link_label="View BIA in Monitoring",
    ),
    TemplateSpec(
        key="renewal_overdue",
        category="Annual Review & Renewal",
        label="Overdue Annual Review Notice",
        description=(
            "Dispatched when a finalized BIA passes its annual review deadline without "
            "an active renewal."
        ),
        default_subject=(
            "[Overdue] BIA Annual Review ([Days Overdue] Days Overdue) — "
            "[BIA Reference No.] ([Group])"
        ),
        default_heading="[BIA Reference No.] — [Group]",
        default_body=(
            "Please be advised that the Business Impact Analysis (BIA) for [Group] "
            "([BIA Reference No.]) has passed its annual review due date of "
            "[Annual Review Due Date] ([Days Overdue] calendar days overdue).\n"
            "Kindly complete and submit the annual review at your earliest convenience "
            "to maintain compliance."
        ),
        default_fields=RENEWAL_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "renewal_date",
            "days_overdue",
            "actor_name",
        ),
        default_link_label="View BIA in Monitoring",
    ),
    TemplateSpec(
        key="renewal_draft_created",
        category="Annual Review & Renewal",
        label="Annual Renewal Draft Initiated",
        description=(
            "Dispatched to the unit owner when an annual renewal draft is initiated "
            "from an existing finalized BIA."
        ),
        default_subject=(
            "[Action Required] BIA Annual Renewal Draft Ready — [BIA Reference No.] ([Group])"
        ),
        default_heading="Annual Renewal Draft Ready — [Previous BIA Reference No.]",
        default_body=(
            "Please be advised that [Initiator] has initiated the annual renewal of "
            "[Previous BIA Reference No.]. Draft [BIA Reference No.] for [Group] is now "
            "available for your review, update, and formal submission in BCM Tools."
        ),
        default_fields=DEFAULT_SUMMARY_FIELDS,
        variables=(
            "ref_no",
            "source_ref_no",
            "group",
            "sub_directorate",
            "directorate",
            "actor_name",
            "submitted_by",
        ),
    ),
)

SPECS_BY_KEY = {spec.key: spec for spec in TEMPLATE_SPECS}

STATUS_LABELS = {
    "draft": "Draft",
    "in_approval": "Pending Approval",
    "final": "Approved (Final)",
}


@lru_cache(maxsize=1)
def _logo_data_uri() -> str | None:
    if not LOGO_PATH.exists():
        return None
    encoded = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _default_entry(spec: TemplateSpec) -> dict[str, Any]:
    return {
        "subject": spec.default_subject,
        "heading": spec.default_heading,
        "body": spec.default_body,
        "fields": list(spec.default_fields),
    }


def _saved_map() -> tuple[dict[str, dict[str, Any]], AuditEvent | None]:
    latest = db.session.scalars(
        db.select(AuditEvent)
        .where(AuditEvent.event == EVENT_CODE)
        .order_by(AuditEvent.id.desc())
        .limit(1)
    ).first()
    raw_templates = (
        latest.detail.get("templates") if latest and isinstance(latest.detail, dict) else None
    )
    out: dict[str, dict[str, Any]] = {}
    for spec in TEMPLATE_SPECS:
        entry = _default_entry(spec)
        if isinstance(raw_templates, dict) and isinstance(raw_templates.get(spec.key), dict):
            saved = raw_templates[spec.key]
            if isinstance(saved.get("subject"), str) and saved["subject"].strip():
                entry["subject"] = saved["subject"].strip()
            if isinstance(saved.get("heading"), str) and saved["heading"].strip():
                entry["heading"] = saved["heading"].strip()
            if isinstance(saved.get("body"), str) and saved["body"].strip():
                entry["body"] = saved["body"].strip()
            if isinstance(saved.get("fields"), list):
                entry["fields"] = [
                    str(k)
                    for k in dict.fromkeys(saved["fields"])
                    if isinstance(k, str) and k in VALID_FIELD_KEYS
                ]
        out[spec.key] = entry
    return out, latest


def get() -> dict[str, Any]:
    """Return active email templates, metadata catalog, and last-updated info."""
    values, latest = _saved_map()
    return {
        "templates": values,
        "catalog": [
            {
                "key": spec.key,
                "category": spec.category,
                "label": spec.label,
                "description": spec.description,
                "default_subject": spec.default_subject,
                "default_heading": spec.default_heading,
                "default_body": spec.default_body,
                "default_fields": list(spec.default_fields),
                "has_email_actions": spec.has_email_actions,
                "variables": [
                    {
                        "key": var,
                        "token": VAR_BY_KEY[var].tag,
                        "label": VAR_BY_KEY[var].label,
                        "sample": VAR_BY_KEY[var].sample,
                    }
                    for var in spec.variables
                    if var in VAR_BY_KEY
                ],
            }
            for spec in TEMPLATE_SPECS
        ],
        "fields": [{"key": f.key, "label": f.label, "sample": f.sample} for f in FIELD_CATALOG],
        "updated_at": latest.created_at.isoformat() + "Z" if latest and latest.created_at else None,
        "updated_by": (
            (latest.actor.display_name if latest.actor else latest.username) if latest else None
        ),
    }


def _validate(data: dict) -> dict[str, dict[str, Any]]:
    raw_templates = data.get("templates")
    if not isinstance(raw_templates, dict):
        raise ValidationFailed({"templates": "Provide the email templates object."})
    errors: dict[str, str] = {}
    current, _ = _saved_map()
    cleaned: dict[str, dict[str, Any]] = {}

    for spec in TEMPLATE_SPECS:
        item = raw_templates.get(spec.key)
        if item is None:
            cleaned[spec.key] = current[spec.key]
            continue
        if not isinstance(item, dict):
            errors[spec.key] = f"Invalid configuration for {spec.label}."
            continue
        subject = str(item.get("subject", "")).strip()
        heading_raw = item.get("heading")
        heading = (
            str(heading_raw).strip()
            if isinstance(heading_raw, str) and heading_raw.strip()
            else spec.default_heading
        )
        body = str(item.get("body", "")).strip()
        if not subject:
            errors[f"{spec.key}.subject"] = "Enter an email subject."
        elif len(subject) > _MAX_SUBJECT_LEN:
            errors[f"{spec.key}.subject"] = f"Keep subject under {_MAX_SUBJECT_LEN} characters."
        if len(heading) > _MAX_HEADING_LEN:
            errors[f"{spec.key}.heading"] = f"Keep heading under {_MAX_HEADING_LEN} characters."
        if not body:
            errors[f"{spec.key}.body"] = "Enter an email message body."
        elif len(body) > _MAX_BODY_LEN:
            errors[f"{spec.key}.body"] = f"Keep body under {_MAX_BODY_LEN} characters."
        raw_fields = item.get("fields", spec.default_fields)
        if not isinstance(raw_fields, list) or any(not isinstance(k, str) for k in raw_fields):
            errors[f"{spec.key}.fields"] = "Choose valid BIA summary fields."
            fields: list[str] = []
        else:
            unknown = [k for k in raw_fields if k not in VALID_FIELD_KEYS]
            if unknown:
                errors[f"{spec.key}.fields"] = f"Unknown summary field: {unknown[0]}."
                fields = []
            else:
                fields = list(dict.fromkeys(raw_fields))
        if not any(k.startswith(spec.key) for k in errors):
            cleaned[spec.key] = {
                "subject": subject,
                "heading": heading,
                "body": body,
                "fields": fields,
            }

    if errors:
        raise ValidationFailed(errors)
    return cleaned


def save(data: dict, actor: User | None) -> dict[str, Any]:
    """Validate and persist updated BIA email templates to `audit_events`."""
    before, _ = _saved_map()
    cleaned = _validate(data)
    changed = [key for key in SPECS_BY_KEY if before[key] != cleaned[key]]
    audit.record(
        EVENT_CODE,
        actor,
        detail={"templates": cleaned, "changed": changed},
    )
    db.session.commit()
    return get()


def _substitute(
    template: str,
    variables: dict[str, str],
    *,
    html_mode: bool,
) -> str:
    """Replace both friendly `[Group]` tags and `{group}` tokens safely."""

    def render_var(var_key: str) -> str:
        val = variables.get(var_key, "")
        if not html_mode:
            return val
        escaped = escape(val)
        meta = VAR_BY_KEY.get(var_key)
        if meta and meta.bold_in_body:
            return f"<b>{escaped}</b>"
        return escaped

    def replace_bracket(match: re.Match[str]) -> str:
        inner = match.group(1).strip().lower()
        var_key = VAR_KEY_BY_TAG_INNER.get(inner)
        if var_key is None:
            return match.group(0)
        return render_var(var_key)

    def replace_curly(match: re.Match[str]) -> str:
        key = match.group(1)
        var_key = "group" if key == "org_group" else key
        if var_key not in variables:
            return match.group(0)
        return render_var(var_key)

    out = _BRACKET_RE.sub(replace_bracket, template)
    return _CURLY_RE.sub(replace_curly, out)


def _step_label(bia: BiancaAssessment, role: str | None, cfg) -> str:
    if not role:
        return "—"
    if cfg is not None:
        titles = getattr(cfg, "ROLE_TITLES", None) or {}
        if role in titles:
            return str(titles[role])
    return c.ROLE_TITLES.get(role, role.replace("_", " ").title())


def _assessment_field_values(
    bia: BiancaAssessment,
    cfg=None,
    *,
    renewal_date_str: str | None = None,
) -> dict[str, str]:
    from . import monitoring

    cat = calc.highest_category([fn.category for fn in bia.functions], cfg) or "Not rated"
    mtd = calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], cfg) or "—"
    submitted_by = (
        (bia.created_by.display_name or bia.created_by.username)
        if bia.created_by
        else (bia.bcm_coordinator or "—")
    )
    due = renewal_date_str
    if due is None and bia.status == "final":
        due_d = monitoring.renewal_due(bia)
        if due_d is not None:
            due = due_d.isoformat()
    return {
        "ref_no": bia.ref_no or f"BIA #{bia.id}",
        "org_group": bia.org_group or "—",
        "sub_directorate": bia.sub_directorate or "—",
        "directorate": bia.directorate or "—",
        "highest_criticality": cat,
        "shortest_mtd": mtd,
        "functions_count": str(len(bia.functions)),
        "submitted_by": submitted_by,
        "coordinator": bia.bcm_coordinator or submitted_by,
        "pending_step": _step_label(bia, bia.pending_role, cfg),
        "renewal_date": due or "—",
        "status": STATUS_LABELS.get(bia.status, bia.status.replace("_", " ").capitalize()),
    }


def _render_parts(
    template_entry: dict[str, Any],
    variables: dict[str, str],
    field_values: dict[str, str],
) -> tuple[str, str, str]:
    subject = " ".join(_substitute(template_entry["subject"], variables, html_mode=False).split())[
        :255
    ]
    raw_heading = template_entry.get("heading") or template_entry["subject"]
    heading = " ".join(_substitute(raw_heading, variables, html_mode=False).split())[:255]

    body_paragraphs: list[str] = []
    for raw_line in template_entry["body"].splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rendered = _substitute(escape(line), variables, html_mode=True)
        body_paragraphs.append(f"<p>{rendered}</p>")

    summary_lines = []
    for key in template_entry.get("fields", []):
        meta = FIELD_META_BY_KEY.get(key)
        if meta is None:
            continue
        val = escape(field_values.get(key) or "—")
        summary_lines.append(f"<b>{escape(meta.label)}:</b> {val}")
    if summary_lines:
        body_paragraphs.append("<p>" + "<br>".join(summary_lines) + "</p>")
    return subject, heading, "".join(body_paragraphs)


def render_email(
    key: str,
    bia: BiancaAssessment,
    *,
    cfg=None,
    context: dict[str, object] | None = None,
    link: str,
    link_label: str,
    actions: list[tuple[str, str, str]] | None = None,
) -> tuple[str, str]:
    """Render `(subject, html_layout_body)` for `key` using saved template & `bia` data."""
    spec = SPECS_BY_KEY[key]
    templates, _ = _saved_map()
    entry = templates.get(key) or _default_entry(spec)
    ctx = context or {}
    renewal_date_str = str(ctx["renewal_date"]) if ctx.get("renewal_date") else None
    field_values = _assessment_field_values(bia, cfg, renewal_date_str=renewal_date_str)
    variables = {
        "ref_no": field_values["ref_no"],
        "source_ref_no": str(ctx.get("source_ref_no") or field_values["ref_no"]),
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
        "highest_criticality": field_values["highest_criticality"],
        "shortest_mtd": field_values["shortest_mtd"],
        "functions_count": field_values["functions_count"],
        "submitted_by": field_values["submitted_by"],
    }
    subject, heading, body_html = _render_parts(entry, variables, field_values)
    html = mail.layout(heading, body_html, link, link_label, actions=actions)
    return subject, html


def preview(data: dict) -> dict[str, Any]:
    """Render a live HTML preview for one template using realistic BIA sample data."""
    key = str(data.get("key", "")).strip()
    spec = SPECS_BY_KEY.get(key)
    if spec is None:
        raise ValidationFailed({"key": "Choose a valid email template."})
    subject = str(data.get("subject", spec.default_subject)).strip() or spec.default_subject
    raw_heading = data.get("heading")
    heading = (
        str(raw_heading).strip()
        if isinstance(raw_heading, str) and raw_heading.strip()
        else spec.default_heading
    )
    body = str(data.get("body", spec.default_body)).strip() or spec.default_body
    raw_fields = data.get("fields", list(spec.default_fields))
    fields = (
        [k for k in dict.fromkeys(raw_fields) if isinstance(k, str) and k in VALID_FIELD_KEYS]
        if isinstance(raw_fields, list)
        else list(spec.default_fields)
    )
    rendered_subject, rendered_heading, body_html = _render_parts(
        {"subject": subject, "heading": heading, "body": body, "fields": fields},
        SAMPLE_VARS,
        {item.key: item.sample for item in FIELD_CATALOG},
    )
    show_actions = bool(data.get("show_actions", spec.has_email_actions)) and spec.has_email_actions
    sample_actions = (
        [
            ("#preview-approve", "Approve BIA", "approve"),
            ("#preview-return", "Return for Revision", "reject"),
            ("#preview-export", "Download Excel", "neutral"),
        ]
        if show_actions
        else None
    )
    html = mail.layout(
        rendered_heading,
        body_html,
        "https://bcm.cimbniaga.co.id/bianca/approval/22",
        spec.default_link_label,
        actions=sample_actions,
    )
    if logo_uri := _logo_data_uri():
        html = html.replace(f"cid:{LOGO_CID}", logo_uri)
    return {
        "subject": rendered_subject,
        "heading": rendered_heading,
        "has_email_actions": spec.has_email_actions,
        "html": html,
    }
