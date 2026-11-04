"""SCCA configuration > Access scope: the rules (scca_access_rules) behind services/scca/scope.py.

Live settings: saved at once for every configuration version, and each change is logged as
`scca.access_rule_changed` with what changed.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaAccessRule, User
from ...models.scca import CATEGORIES, RENEWAL_STATUSES
from ..admin import applications, audit
from . import config as scca_config
from .formula import active_version

FIELDS = (
    "name",
    "levels",
    "directorates",
    "reasons",
    "categories",
    "renewal_statuses",
    "can_generate",
    "contributor_levels",
    "user_ids",
    "valid_from",
    "valid_until",
    "is_active",
)


def _date(value):
    return value.isoformat() if value else None


def view(rule: SccaAccessRule) -> dict:
    users = {}
    if rule.user_ids:
        users = {
            user.id: user.name
            for user in db.session.scalars(db.select(User).where(User.id.in_(rule.user_ids)))
        }
    return {
        "id": rule.id,
        **{field: getattr(rule, field) for field in FIELDS if not field.startswith("valid_")},
        "valid_from": _date(rule.valid_from),
        "valid_until": _date(rule.valid_until),
        "users": [{"id": uid, "name": users.get(uid, f"#{uid}")} for uid in rule.user_ids or []],
        "sort_order": rule.sort_order,
        "updated_by": rule.updated_by.name if rule.updated_by else None,
        "updated_at": rule.updated_at.isoformat() + "Z" if rule.updated_at else None,
    }


def all_rules() -> list[SccaAccessRule]:
    return list(
        db.session.scalars(
            db.select(SccaAccessRule).order_by(SccaAccessRule.sort_order, SccaAccessRule.id)
        )
    )


def lookup_reasons() -> list[dict]:
    version = active_version()
    if version is None:
        return []
    cfg = scca_config.for_version(version)
    return [
        {"code": item.code, "label": item.label}
        for item in cfg.items("assessment_reason")
        if applications.looks_up(cfg, item.code)
    ]


def _check(values: dict, rule: SccaAccessRule | None) -> None:
    errors = {}
    reasons = {item["code"] for item in lookup_reasons()}
    if not values["levels"] and not values["user_ids"]:
        errors["levels"] = "Pick the organization levels, or name the users."
    if bad := [code for code in values["reasons"] if code not in reasons]:
        errors["reasons"] = f"Not a reason that picks an application: {', '.join(bad)}."
    if bad := [code for code in values["categories"] if code not in CATEGORIES]:
        errors["categories"] = f"Unknown categories: {', '.join(bad)}."
    if bad := [code for code in values["renewal_statuses"] if code not in RENEWAL_STATUSES]:
        errors["renewal_statuses"] = f"Unknown renewal statuses: {', '.join(bad)}."
    if not values["contributor_levels"]:
        errors["contributor_levels"] = "Pick at least one level."
    if values["user_ids"]:
        found = set(db.session.scalars(db.select(User.id).where(User.id.in_(values["user_ids"]))))
        if missing := [uid for uid in values["user_ids"] if uid not in found]:
            errors["user_ids"] = f"Unknown users: {missing}."
        if values["valid_until"] is None:
            errors["valid_until"] = "A rule for named users needs a Valid until date."
    if (
        values["valid_from"]
        and values["valid_until"]
        and values["valid_until"] < values["valid_from"]
    ):
        errors["valid_until"] = "End on or after the start date."
    if rule is not None and rule.is_active and not values["is_active"] and _last_active(rule):
        errors["is_active"] = "Keep at least one active rule."
    if errors:
        raise ValidationFailed(errors)


def _last_active(rule: SccaAccessRule) -> bool:
    others = db.session.scalar(
        db.select(db.func.count(SccaAccessRule.id)).where(
            SccaAccessRule.is_active.is_(True), SccaAccessRule.id != rule.id
        )
    )
    return not others


def _snapshot(rule: SccaAccessRule) -> dict:
    data = view(rule)
    return {field: data[field] for field in FIELDS}


def create(values: dict, actor: User | None) -> SccaAccessRule:
    _check(values, None)
    order = db.session.scalar(db.select(db.func.max(SccaAccessRule.sort_order))) or 0
    rule = SccaAccessRule(**values, sort_order=order + 1, updated_by=actor)
    db.session.add(rule)
    db.session.flush()
    audit.record(
        "scca.access_rule_changed",
        actor,
        target=rule,
        detail={"action": "created", "after": _snapshot(rule)},
    )
    db.session.commit()
    return rule


def update(rule: SccaAccessRule, values: dict, actor: User | None) -> SccaAccessRule:
    _check(values, rule)
    before = _snapshot(rule)
    for field in FIELDS:
        setattr(rule, field, values[field])
    rule.updated_by = actor
    db.session.flush()
    after = _snapshot(rule)
    changed = {key: [before[key], after[key]] for key in FIELDS if before[key] != after[key]}
    if changed:
        audit.record(
            "scca.access_rule_changed",
            actor,
            target=rule,
            detail={"action": "updated", "name": rule.name, "changes": changed},
        )
    db.session.commit()
    return rule


def delete(rule: SccaAccessRule, actor: User | None) -> None:
    if rule.is_active and _last_active(rule):
        raise ValidationFailed({"rule": "Keep at least one active rule."})
    audit.record(
        "scca.access_rule_changed",
        actor,
        target=rule,
        detail={"action": "deleted", "before": _snapshot(rule)},
    )
    db.session.delete(rule)
    db.session.commit()
