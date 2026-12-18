"""Shared parameterized email template engine for BIA and BCP configuration."""

from __future__ import annotations

import base64
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from typing import Any

from ...errors import ValidationFailed
from ...extensions import db
from ...models import AuditEvent, User
from ..admin import audit, mail
from .mail_layout import LOGO_CID, LOGO_PATH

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


@dataclass(frozen=True, slots=True)
class VariableMeta:
    key: str
    tag: str
    label: str
    sample: str
    bold_in_body: bool = False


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
    default_link_label: str = "Open Assessment"


@lru_cache(maxsize=1)
def logo_data_uri() -> str | None:
    if not LOGO_PATH.exists():
        return None
    encoded = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def default_entry(spec: TemplateSpec) -> dict[str, Any]:
    return {
        "subject": spec.default_subject,
        "heading": spec.default_heading,
        "body": spec.default_body,
        "fields": list(spec.default_fields),
    }


def normalize_templates(
    raw_templates: Any,
    specs: Sequence[TemplateSpec],
    valid_field_keys: set[str],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for spec in specs:
        entry = default_entry(spec)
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
                    if isinstance(k, str) and k in valid_field_keys
                ]
        out[spec.key] = entry
    return out


def saved_map(
    event_code: str,
    specs: Sequence[TemplateSpec],
    valid_field_keys: set[str],
) -> tuple[dict[str, dict[str, Any]], AuditEvent | None]:
    latest = db.session.scalars(
        db.select(AuditEvent)
        .where(AuditEvent.event == event_code)
        .order_by(AuditEvent.id.desc())
        .limit(1)
    ).first()
    raw_templates = (
        latest.detail.get("templates") if latest and isinstance(latest.detail, dict) else None
    )
    return normalize_templates(raw_templates, specs, valid_field_keys), latest


def get_config(
    event_code: str,
    specs: Sequence[TemplateSpec],
    fields: Sequence[FieldMeta],
    var_by_key: dict[str, VariableMeta],
    valid_field_keys: set[str],
) -> dict[str, Any]:
    values, latest = saved_map(event_code, specs, valid_field_keys)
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
                        "token": var_by_key[var].tag,
                        "label": var_by_key[var].label,
                        "sample": var_by_key[var].sample,
                    }
                    for var in spec.variables
                    if var in var_by_key
                ],
            }
            for spec in specs
        ],
        "fields": [{"key": f.key, "label": f.label, "sample": f.sample} for f in fields],
        "updated_at": latest.created_at.isoformat() + "Z" if latest and latest.created_at else None,
        "updated_by": (
            (latest.actor.display_name if latest.actor else latest.username) if latest else None
        ),
    }


def validate_templates(
    data: dict,
    event_code: str,
    specs: Sequence[TemplateSpec],
    valid_field_keys: set[str],
    field_error_msg: str,
    *,
    base_templates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    raw_templates = data.get("templates")
    if not isinstance(raw_templates, dict):
        raise ValidationFailed({"templates": "Provide the email templates object."})
    errors: dict[str, str] = {}
    if base_templates is not None:
        current = normalize_templates(base_templates, specs, valid_field_keys)
    else:
        current, _ = saved_map(event_code, specs, valid_field_keys)
    cleaned: dict[str, dict[str, Any]] = {}

    for spec in specs:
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
            errors[f"{spec.key}.fields"] = field_error_msg
            fields: list[str] = []
        else:
            unknown = [k for k in raw_fields if k not in valid_field_keys]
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


def save_templates(
    event_code: str,
    data: dict,
    actor: User | None,
    specs: Sequence[TemplateSpec],
    fields: Sequence[FieldMeta],
    var_by_key: dict[str, VariableMeta],
    valid_field_keys: set[str],
    field_error_msg: str,
) -> dict[str, Any]:
    before, _ = saved_map(event_code, specs, valid_field_keys)
    cleaned = validate_templates(data, event_code, specs, valid_field_keys, field_error_msg)
    changed = [spec.key for spec in specs if before[spec.key] != cleaned[spec.key]]
    audit.record(
        event_code,
        actor,
        detail={"templates": cleaned, "changed": changed},
    )
    db.session.commit()
    return get_config(event_code, specs, fields, var_by_key, valid_field_keys)


def substitute_tokens(
    template: str,
    variables: dict[str, str],
    var_by_key: dict[str, VariableMeta],
    var_key_by_tag_inner: dict[str, str],
    *,
    html_mode: bool,
) -> str:
    """Replace both friendly `[Group]` tags and `{group}` tokens safely."""

    def render_var(var_key: str) -> str:
        val = variables.get(var_key, "")
        if not html_mode:
            return val
        escaped = escape(val)
        meta = var_by_key.get(var_key)
        if meta and meta.bold_in_body:
            return f"<b>{escaped}</b>"
        return escaped

    def replace_bracket(match: re.Match[str]) -> str:
        inner = match.group(1).strip().lower()
        var_key = var_key_by_tag_inner.get(inner)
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


def render_parts(
    template_entry: dict[str, Any],
    variables: dict[str, str],
    field_values: dict[str, str],
    field_meta_by_key: dict[str, FieldMeta],
    var_by_key: dict[str, VariableMeta],
    var_key_by_tag_inner: dict[str, str],
) -> tuple[str, str, str]:
    subject = " ".join(
        substitute_tokens(
            template_entry["subject"],
            variables,
            var_by_key,
            var_key_by_tag_inner,
            html_mode=False,
        ).split()
    )[:255]
    raw_heading = template_entry.get("heading") or template_entry["subject"]
    heading = " ".join(
        substitute_tokens(
            raw_heading,
            variables,
            var_by_key,
            var_key_by_tag_inner,
            html_mode=False,
        ).split()
    )[:255]

    body_paragraphs: list[str] = []
    for raw_line in template_entry["body"].splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rendered = substitute_tokens(
            escape(line),
            variables,
            var_by_key,
            var_key_by_tag_inner,
            html_mode=True,
        )
        body_paragraphs.append(f"<p>{rendered}</p>")

    summary_lines = []
    for key in template_entry.get("fields", []):
        meta = field_meta_by_key.get(key)
        if meta is None:
            continue
        val = escape(field_values.get(key) or "—")
        summary_lines.append(f"<b>{escape(meta.label)}:</b> {val}")
    if summary_lines:
        body_paragraphs.append("<p>" + "<br>".join(summary_lines) + "</p>")
    return subject, heading, "".join(body_paragraphs)


def render_preview(
    data: dict,
    specs_by_key: dict[str, TemplateSpec],
    field_catalog: Sequence[FieldMeta],
    field_meta_by_key: dict[str, FieldMeta],
    sample_vars: dict[str, str],
    var_by_key: dict[str, VariableMeta],
    var_key_by_tag_inner: dict[str, str],
    sample_portal_url: str,
    *,
    action_labels: tuple[str, str, str] = ("Approve", "Return for Revision", "Download Excel"),
) -> dict[str, Any]:
    key = str(data.get("key", "")).strip()
    spec = specs_by_key.get(key)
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
    valid_field_keys = set(field_meta_by_key)
    fields = (
        [k for k in dict.fromkeys(raw_fields) if isinstance(k, str) and k in valid_field_keys]
        if isinstance(raw_fields, list)
        else list(spec.default_fields)
    )
    rendered_subject, rendered_heading, body_html = render_parts(
        {"subject": subject, "heading": heading, "body": body, "fields": fields},
        sample_vars,
        {item.key: item.sample for item in field_catalog},
        field_meta_by_key,
        var_by_key,
        var_key_by_tag_inner,
    )
    show_actions = bool(data.get("show_actions", spec.has_email_actions)) and spec.has_email_actions
    sample_actions = (
        [
            ("#preview-approve", action_labels[0], "approve"),
            ("#preview-return", action_labels[1], "reject"),
            ("#preview-export", action_labels[2], "neutral"),
        ]
        if show_actions
        else None
    )
    html = mail.layout(
        rendered_heading,
        body_html,
        sample_portal_url,
        spec.default_link_label,
        actions=sample_actions,
    )
    if uri := logo_data_uri():
        html = html.replace(f"cid:{LOGO_CID}", uri)
    return {
        "subject": rendered_subject,
        "heading": rendered_heading,
        "has_email_actions": spec.has_email_actions,
        "html": html,
    }
