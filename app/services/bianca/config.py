"""Published BIA configuration shared by web, calculation and Excel."""

from copy import deepcopy
from types import SimpleNamespace

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaAssessmentWindow, BiancaConfigVersion, User
from ...models.bianca import BIA_WINDOW_REASONS
from ...models.bianca import constants as c
from ...models.bianca.bcm_role import BcmRoleAssignment
from ...schemas.bianca.config import FIXED_LIST_KEYS, LIST_KEYS, ConfigPayload
from ...schemas.bianca.window import BiancaWindowsIn
from .. import assessment_windows
from ..admin import audit, rbac
from ..scca.workdays import now_utc
from . import email_templates, mtd_master
from .config_diff import parameter_changes
from .defaults import default_payload
from .reference import (
    ATTESTATION,
    REFERENCE_GUIDES,
    item_identity,
    reference_list_items,
    supplementary_payload,
)


class Configuration(SimpleNamespace):
    def __init__(self, payload: dict, version_id: int | None = None, code: str = "V1"):
        self.payload = supplementary_payload(payload)
        self.version_id, self.code = version_id, code
        for name, value in self.payload.items():
            setattr(self, name.upper(), value)
        self.PERIODS = tuple(self.PERIODS)
        self.BF_CATEGORY_BY_MTD = {x["value"]: x["category"] for x in self.EXPECTED_MTD}
        self.EXPECTED_MTD = tuple(self.BF_CATEGORY_BY_MTD)
        self.GRADES = self.STAFF_GRADES
        self.STAFF_GRADES = {x["code"]: grade_label(x) for x in self.GRADES if x["active"]}
        self.SIGNOFF_ROLES = tuple(x["code"] for x in self.SIGNOFF_STEPS)
        self.ROLE_TITLES = {x["code"]: x["title"] for x in self.SIGNOFF_STEPS}
        self.FULL_DEPENDENCY = "Full Dependency"


def default_list_item(code: str) -> dict:
    return {"code": code, "label": code, "text": None, "active": True}


def list_items(payload: dict) -> dict:
    payload = supplementary_payload(payload)
    stored = payload.get("list_items", {})
    rows = {}
    for key in LIST_KEYS:
        if key == "dependency_mtd" and payload.get("mtd_options") is not None:
            rows[key] = [
                {
                    "code": row["value"],
                    "label": row["label"],
                    "text": row["description"],
                    "active": row["active"],
                    **item_identity(key, row["value"]),
                }
                for row in payload["mtd_options"]
                if row["use_non_it"]
            ]
            continue
        source = stored.get(key)
        if source is None:
            source = [default_list_item(code) for code in payload[key]]
        rows[key] = [{**item, **item_identity(key, item["code"])} for item in source]
    return rows


def updated_list_items(before: dict, payload: dict, changes: dict) -> dict:
    before = supplementary_payload(before)
    items = list_items(before)
    for key, updated in changes.items():
        if key in FIXED_LIST_KEYS and (
            [item["code"] for item in updated] != before[key]
            or any(not item["active"] for item in updated)
        ):
            raise ValidationFailed({key: "Keep these semantic codes active and in order."})
        items[key] = updated
    for key in LIST_KEYS:
        if key in changes or payload[key] == before[key]:
            continue
        # Legacy clients still edit the code arrays. Keep metadata for retained codes.
        previous = {item["code"]: item for item in items[key]}
        chosen = set(payload[key])
        items[key] = [
            {**(previous.get(code) or default_list_item(code)), "active": True}
            for code in payload[key]
        ] + [item for code, item in previous.items() if not item["active"] and code not in chosen]
    return items


def grade_label(grade: dict) -> str:
    label = grade["label"]
    if grade["min_level"] is not None:
        label += f" (U{grade['min_level']}–U{grade['max_level']})"
    return label


def active_version(lock: bool = False) -> BiancaConfigVersion | None:
    query = db.select(BiancaConfigVersion).where(BiancaConfigVersion.slot == "active")
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.session.scalar(query)


def seed() -> BiancaConfigVersion:
    """Idempotent baseline; never overwrites administrator changes."""
    row = active_version()
    if row is None:
        row = BiancaConfigVersion(
            code="V1",
            name="BIA workbook baseline",
            status="active",
            slot="active",
            revision=1,
            payload=default_payload(),
            published_at=now_utc(),
        )
        db.session.add(row)
        db.session.flush()
    return row


def load(bia: BiancaAssessment | None = None) -> Configuration:
    row = (
        db.session.get(BiancaConfigVersion, bia.config_version_id)
        if (bia is not None and bia.config_version_id)
        else active_version()
    )
    return Configuration(row.payload, row.id, row.code) if row else Configuration(default_payload())


def signer_problem(user_id: int, bcm_role: str | None = None) -> str | None:
    user = db.session.get(User, user_id)
    if user is None or not user.is_active or "bianca.access" not in rbac.permission_codes(user):
        return "Choose an active user with BIA access."
    if bcm_role and not db.session.scalar(
        db.select(BcmRoleAssignment.id).where(
            BcmRoleAssignment.user_id == user_id,
            BcmRoleAssignment.role == bcm_role,
            BcmRoleAssignment.is_active.is_(True),
        )
    ):
        return f"Choose a user with an active {bcm_role.replace('_', ' ').upper()} assignment."
    return None


def signer_profiles(ids) -> dict:
    found = {value for value in ids if value}
    if not found:
        return {}
    return {
        str(user.id): {
            "id": user.id,
            "display_name": user.display_name,
            "email": user.email,
            "job_title": user.job_title,
            "department": user.department,
        }
        for user in db.session.scalars(db.select(User).where(User.id.in_(found)))
    }


def validate_content(data, cfg: Configuration) -> None:
    errors = {}
    choices = {
        "suggested_mtd": cfg.SUGGESTED_MTD,
        "expected_mtd": cfg.EXPECTED_MTD,
        "planned_capacity": cfg.PERCENTAGES,
        "recovery_level": cfg.EXPECTED_SUPPORT_CAPACITY,
        "alt_site_strategy": cfg.ALT_SITE_STRATEGIES,
        "frequency": cfg.FREQUENCIES,
    }
    # No limit on the number of functions in the web form: `max_functions` is how many the
    # Excel template has rows for.
    functions = data.functions or []
    for i, fn in enumerate(functions):
        prefix = f"functions.{i}"
        for field, allowed in choices.items():
            value = getattr(fn, field)
            if value is not None and value not in allowed:
                errors[f"{prefix}.{field}"] = "Choose a value from this BIA's configuration."
        for field in ("loss", "regulatory_scores", "customer_scores"):
            values = getattr(fn, field)
            if values is not None and len(values) != len(cfg.PERIODS):
                errors[f"{prefix}.{field}"] = f"Give {len(cfg.PERIODS)} period values."
            if (
                field != "loss"
                and values is not None
                and any(v is not None and v not in cfg.SCORES for v in values)
            ):
                errors[f"{prefix}.{field}"] = "Use the configured impact scores."
        # The configuration's slots are the workbook's rows; the web takes more (MoM 7 Dec).
        if len(fn.it_dependencies) > c.MAX_IT_SYSTEMS:
            errors[f"{prefix}.it_dependencies"] = f"Up to {c.MAX_IT_SYSTEMS} IT systems."
        if len(fn.dependencies) > c.MAX_DEPENDENCY_ROWS:
            errors[f"{prefix}.dependencies"] = (
                f"Up to {c.MAX_DEPENDENCY_ROWS} upstreams and {c.MAX_DEPENDENCY_ROWS} downstreams."
            )
        for j, row in enumerate(fn.it_dependencies):
            for field, allowed in (("workaround", cfg.YES_NO), ("system_usage", cfg.SYSTEM_USAGE)):
                value = getattr(row, field)
                if value is not None and value not in allowed:
                    errors[f"{prefix}.it_dependencies.{j}.{field}"] = "Choose a configured value."
        for j, row in enumerate(fn.dependencies):
            for side in ("up", "down"):
                for field, allowed in (
                    (
                        "capacity",
                        cfg.UPSTREAM_CAPACITY if side == "up" else cfg.DOWNSTREAM_CAPACITY,
                    ),
                    ("mtd", cfg.DEPENDENCY_MTD),
                    ("outsourced", cfg.YES_NO),
                    ("material", cfg.YES_NO),
                ):
                    value = getattr(row, f"{side}_{field}")
                    if value is not None and value not in allowed:
                        errors[f"{prefix}.dependencies.{j}.{side}_{field}"] = (
                            "Choose a configured value."
                        )
    if data.personnel_counts is not None:
        known = {x["code"] for x in cfg.GRADES}
        for code, value in data.personnel_counts.items():
            if code not in known:
                errors[f"personnel_counts.{code}"] = "Unknown personnel category."
            elif value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1_000_000
            ):
                errors[f"personnel_counts.{code}"] = "Enter a whole count from 0 to 1000000."
    if data.personnel_notes is not None and set(data.personnel_notes) - {
        x["code"] for x in cfg.GRADES
    }:
        errors["personnel_notes"] = "Unknown personnel category."
    if data.signoff_users is not None:
        step_roles = {s["code"]: s.get("bcm_role") for s in cfg.SIGNOFF_STEPS}
        for code, user_id in data.signoff_users.items():
            if code not in cfg.SIGNOFF_ROLES or code == "bcm_coordinator":
                errors[f"signoff_users.{code}"] = "Unknown or creator-assigned sign-off role."
            elif user_id is not None and (problem := signer_problem(user_id, step_roles[code])):
                errors[f"signoff_users.{code}"] = problem
    if errors:
        raise ValidationFailed(errors)


def window_payload(row: BiancaAssessmentWindow) -> dict:
    return {
        "key": row.key,
        "name": row.name,
        "reasons": list(row.reasons or []),
        "starts_on": row.starts_on.isoformat(),
        "ends_on": row.ends_on.isoformat(),
        "grace_days": row.grace_days or 0,
        "reminder_days": list(row.reminder_days or []),
        "due_by": row.due_by.isoformat() if row.due_by else None,
        "repeat_yearly": bool(row.repeat_yearly),
    }


def view(row: BiancaConfigVersion) -> dict:
    base = db.session.get(BiancaConfigVersion, row.based_on_id) if row.based_on_id else None
    payload = supplementary_payload(row.payload)
    rows = list_items(payload)
    payload.pop("list_items", None)
    windows_after = [window_payload(w) for w in row.windows]
    before = {}
    after = {
        **payload,
        **rows,
        "windows": [{k: v for k, v in w.items() if k != "key"} for w in windows_after],
    }
    if base:
        base_windows = [window_payload(w) for w in base.windows]
        base_payload = supplementary_payload(base.payload)
        if not isinstance((base.payload or {}).get("email_templates"), dict):
            base_payload["email_templates"] = email_templates.legacy_saved_or_default()
        before = {
            **base_payload,
            **list_items(base.payload),
            "windows": [{k: v for k, v in w.items() if k != "key"} for w in base_windows],
        }
        before.pop("list_items", None)
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "notes": row.notes,
        "status": row.status,
        "revision": row.revision,
        "requested_by_id": row.requested_by_id,
        "requested_at": row.requested_at.isoformat() + "Z" if row.requested_at else None,
        "published_at": row.published_at.isoformat() + "Z" if row.published_at else None,
        "payload": payload,
        "windows": windows_after,
        "previous_version": base.code if base else None,
        "current_version": row.code,
        "reference_guides": {**REFERENCE_GUIDES, "attestation": ATTESTATION},
        "list_items": rows,
        "reference_lists": reference_list_items(payload),
        "signer_profiles": signer_profiles(s["user_id"] for s in row.payload["signoff_steps"]),
        "used_by": db.session.scalar(
            db.select(db.func.count(BiancaAssessment.id)).where(
                BiancaAssessment.config_version_id == row.id
            )
        ),
        "changes": parameter_changes(before, after, base.code, row.code) if base else [],
    }


def get(version_id: int, *, lock: bool = False) -> BiancaConfigVersion:
    query = db.select(BiancaConfigVersion).where(BiancaConfigVersion.id == version_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.session.scalar(query)
    if row is None:
        raise NotFound()
    return row


def editable(version_id: int, revision: int) -> BiancaConfigVersion:
    row = get(version_id, lock=True)
    if row.status != "draft":
        raise Conflict("Only a draft configuration can be changed.")
    if row.revision != revision:
        raise Conflict("This configuration changed. Reload it before continuing.")
    return row


def start(actor: User) -> BiancaConfigVersion:
    base = active_version(lock=True) or seed()
    if db.session.scalar(
        db.select(BiancaConfigVersion.id)
        .where(BiancaConfigVersion.slot == "draft")
        .with_for_update()
    ):
        raise Conflict("A draft already exists.")
    # IDs can have gaps after discarded drafts; version codes follow the active code.
    number = int(base.code.removeprefix("V")) + 1
    while (
        db.session.scalar(
            db.select(BiancaConfigVersion.id).where(BiancaConfigVersion.code == f"V{number}")
        )
        is not None
    ):
        number += 1
    draft_payload = mtd_master.apply(base.payload)
    if not isinstance(draft_payload.get("email_templates"), dict):
        draft_payload["email_templates"] = email_templates.legacy_saved_or_default()
    row = BiancaConfigVersion(
        code=f"V{number}",
        name=f"BIA configuration V{number}",
        status="draft",
        slot="draft",
        revision=1,
        # The MTD choices come from Master data > Master MTD, not from the base version.
        payload=draft_payload,
        based_on_id=base.id,
        created_by_id=actor.id,
    )
    for win in base.windows:
        row.windows.append(
            BiancaAssessmentWindow(
                key=win.key,
                name=win.name,
                reasons=list(win.reasons or []),
                starts_on=win.starts_on,
                ends_on=win.ends_on,
                grace_days=win.grace_days,
                reminder_days=list(win.reminder_days or []),
                due_by=win.due_by,
                repeat_yearly=win.repeat_yearly,
                sort_order=win.sort_order,
            )
        )
    db.session.add(row)
    # Preserve inherited text. Workbook replacements are explicit edits in the guide editor.
    db.session.flush()
    audit.record("admin.bianca_config.created", actor, target=row)
    db.session.commit()
    return row


def update(version_id: int, data, actor: User) -> BiancaConfigVersion:
    row = editable(version_id, data.revision)
    payload = data.payload.model_dump()
    # Bounds are optional: an empty one is left out, so Changes doesn't list it as added.
    payload["financial_bands"] = [
        {k: v for k, v in band.items() if v is not None or k not in ("min_idr", "max_idr")}
        for band in payload["financial_bands"]
    ]
    changes = data.model_dump(include={"list_items"})["list_items"]
    if payload.get("mtd_options") is not None:
        changes.pop("dependency_mtd", None)
    payload["list_items"] = updated_list_items(row.payload, payload, changes)
    # The MTD choices are read-only here: they follow Master data > Master MTD.
    payload = mtd_master.apply(payload)
    _check_rule(payload)
    # Categories belong to this version; existing BIAs retain their published configuration.
    for step in payload["signoff_steps"]:
        if step.get("bcm_role") is None:
            step.pop("bcm_role", None)  # keep legacy diffs free of null-only changes
        if step["user_id"] and (problem := signer_problem(step["user_id"], step.get("bcm_role"))):
            raise ValidationFailed({"signoff_steps": problem})
    before = deepcopy(row.payload)
    if payload.get("email_templates") is None:
        if isinstance(before.get("email_templates"), dict):
            payload["email_templates"] = deepcopy(before["email_templates"])
        else:
            payload.pop("email_templates", None)
    else:
        payload["email_templates"] = email_templates.validate_for_version(
            {"templates": payload["email_templates"]},
            before.get("email_templates"),
        )
    row.payload, row.name, row.notes = payload, data.name, data.notes
    row.requested_by_id, row.requested_at = None, None
    row.revision += 1
    audit.record(
        "admin.bianca_config.updated",
        actor,
        target=row,
        detail={
            "before": before,
            "after": payload,
        },
    )
    db.session.commit()
    return row


def set_windows(version_id: int, data: BiancaWindowsIn, actor: User | None) -> BiancaConfigVersion:
    """Replace the draft version's assessment windows and optional per-reason availability."""
    row = get(version_id, lock=True)
    if row.status != "draft":
        raise Conflict("Only a draft configuration can be changed.")
    windows = [w.model_copy() for w in data.windows]
    reasons = dict(BIA_WINDOW_REASONS)
    for window in windows:
        if "annual_review" in window.reasons and window.due_by is None:
            window.due_by = window.ends_on
        window.reminder_days = sorted(set(window.reminder_days), reverse=True)
    errors = assessment_windows.window_errors(windows, reasons, "annual_review")
    keys = [w.key for w in windows if w.key]
    if len(set(keys)) != len(keys):
        errors["windows"] = "Each window once."
    if errors:
        raise ValidationFailed(errors)
    before_windows = [window_payload(w) for w in row.windows]
    before_payload = deepcopy(row.payload)
    if data.window_reasons is not None:
        current_reasons = dict(supplementary_payload(row.payload).get("window_reasons") or {})
        current_reasons.update(data.window_reasons)
        row.payload = {**row.payload, "window_reasons": current_reasons}
    row.windows = []
    db.session.flush()
    ordered = sorted(enumerate(windows), key=lambda pair: (pair[1].starts_on, pair[0]))
    for sort_order, (_index, window) in enumerate(ordered):
        item = BiancaAssessmentWindow(
            name=window.name,
            reasons=list(window.reasons),
            starts_on=window.starts_on,
            ends_on=window.ends_on,
            grace_days=window.grace_days,
            reminder_days=list(window.reminder_days),
            due_by=window.due_by,
            repeat_yearly=window.repeat_yearly,
            sort_order=sort_order,
        )
        if window.key:
            item.key = window.key
        row.windows.append(item)
    db.session.flush()
    after_windows = [window_payload(w) for w in row.windows]
    row.requested_by_id, row.requested_at = None, None
    row.revision += 1
    if before_windows != after_windows or before_payload != row.payload:
        audit.record(
            "admin.bianca_config.updated",
            actor,
            target=row,
            detail={
                "before": {**before_payload, "windows": before_windows},
                "after": {**row.payload, "windows": after_windows},
            },
        )
    db.session.commit()
    return row


def set_email_templates(version_id: int, data: dict, actor: User | None) -> BiancaConfigVersion:
    """Validate and save customizable BIA email templates onto a draft configuration version."""
    row = get(version_id, lock=True)
    if row.status != "draft":
        raise Conflict("Only a draft configuration can be changed.")
    if isinstance(data.get("revision"), int) and row.revision != data["revision"]:
        raise Conflict("This configuration changed. Reload it before continuing.")
    before = deepcopy(row.payload)
    base_templates = (
        before.get("email_templates")
        if isinstance(before.get("email_templates"), dict)
        else email_templates.legacy_saved_or_default()
    )
    cleaned = email_templates.validate_for_version(data, base_templates)
    row.payload = {**row.payload, "email_templates": cleaned}
    row.requested_by_id, row.requested_at = None, None
    row.revision += 1
    if before.get("email_templates") != cleaned:
        audit.record(
            "admin.bianca_config.updated",
            actor,
            target=row,
            detail={"before": before, "after": row.payload},
        )
    db.session.commit()
    return row


def _check_rule(payload: dict) -> None:
    """The Suggested MTD rule may only name a Suggested MTD that Master MTD keeps active."""
    active = set(payload["suggested_mtd"])
    used = [*payload["suggested_mtd_by_period"].values(), payload["suggested_mtd_fallback"]]
    missing = sorted({value for value in used if value and value not in active})
    if missing:
        raise ValidationFailed(
            {
                "suggested_mtd_by_period": "The Suggested MTD rule uses "
                + ", ".join(missing)
                + ", no longer active in Master data > Master MTD. Choose another Suggested"
                " MTD in Impact and MTD > Suggested MTD rule."
            }
        )


def action(version_id: int, revision: int, operation: str, actor: User):
    # Always lock the active row first, including publish, to serialize against start().
    current = active_version(lock=True)
    row = editable(version_id, revision)
    if operation in {"request", "publish"}:
        # Submitted and published with the Master MTD of that moment.
        row.payload = mtd_master.apply(row.payload)
        _check_rule(row.payload)
        ConfigPayload.model_validate({k: v for k, v in row.payload.items() if k != "list_items"})
        win_errors = assessment_windows.window_errors(
            list(row.windows), dict(BIA_WINDOW_REASONS), "annual_review"
        )
        if win_errors:
            raise ValidationFailed(win_errors)
        for step in row.payload["signoff_steps"]:
            if step["user_id"] and (
                problem := signer_problem(step["user_id"], step.get("bcm_role"))
            ):
                raise ValidationFailed({"signoff_steps": problem})
    if operation == "request":
        if row.requested_by_id:
            raise Conflict("Publish is already requested.")
        row.requested_by_id, row.requested_at = actor.id, now_utc()
    elif operation == "withdraw":
        if not row.requested_by_id:
            raise Conflict("No publication is pending.")
        row.requested_by_id, row.requested_at = None, None
    elif operation == "publish":
        if not row.requested_by_id:
            raise Conflict("Request publication first.")
        if row.requested_by_id == actor.id:
            raise Forbidden("A different person must approve this publication.")
        if current:
            current.status, current.slot = "retired", None
            db.session.flush()
        row.status, row.slot = "active", "active"
        row.published_by_id, row.published_at = actor.id, now_utc()
    elif operation == "discard":
        if row.requested_by_id:
            raise Conflict("Withdraw the publication request before discarding.")
        audit.record("admin.bianca_config.discarded", actor, target=row, detail={"code": row.code})
        db.session.delete(row)
        db.session.commit()
        return None
    else:
        raise NotFound()
    row.revision += 1
    audit.record(f"admin.bianca_config.{operation}", actor, target=row, detail={"code": row.code})
    db.session.commit()
    return row
