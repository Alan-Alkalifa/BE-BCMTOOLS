"""RA configuration > Access scope: the rules (ra_access_rules) behind services/ra/scope.py, as
SCCA's (services/scca/access_rules.py).

Live settings: saved at once for both sides and every configuration version, and each change is
logged as `ra.access_rule_changed` with what changed.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAccessRule, User
from ...models.ra import KINDS, LEVELS, RENEWAL_STATUSES, SCOPED_REASONS
from ..admin import audit

FIELDS = (
    "name",
    "levels",
    "directorates",
    "kinds",
    "reasons",
    "renewal_statuses",
    "risk_levels",
    "can_generate",
    "contributor_levels",
    "user_ids",
    "valid_from",
    "valid_until",
    "is_active",
)


def _date(value):
    return value.isoformat() if value else None


def view(rule: RaAccessRule) -> dict:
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


def all_rules() -> list[RaAccessRule]:
    return list(
        db.session.scalars(
            db.select(RaAccessRule).order_by(RaAccessRule.sort_order, RaAccessRule.id)
        )
    )


def _check(values: dict, rule: RaAccessRule | None) -> None:
    errors = {}
    if not values["levels"] and not values["user_ids"]:
        errors["levels"] = "Pick the organization levels, or name the users."
    if bad := [code for code in values["kinds"] if code not in KINDS]:
        errors["kinds"] = f"Unknown kinds: {', '.join(bad)}."
    if bad := [code for code in values["reasons"] if code not in SCOPED_REASONS]:
        errors["reasons"] = f"Not a reason that picks a location with a final RA: {', '.join(bad)}."
    if bad := [code for code in values["renewal_statuses"] if code not in RENEWAL_STATUSES]:
        errors["renewal_statuses"] = f"Unknown renewal statuses: {', '.join(bad)}."
    if bad := [code for code in values["risk_levels"] if code not in LEVELS]:
        errors["risk_levels"] = f"Unknown risk levels: {', '.join(bad)}."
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


def _last_active(rule: RaAccessRule) -> bool:
    others = db.session.scalar(
        db.select(db.func.count(RaAccessRule.id)).where(
            RaAccessRule.is_active.is_(True), RaAccessRule.id != rule.id
        )
    )
    return not others


def _snapshot(rule: RaAccessRule) -> dict:
    data = view(rule)
    return {field: data[field] for field in FIELDS}


def create(values: dict, actor: User | None) -> RaAccessRule:
    _check(values, None)
    order = db.session.scalar(db.select(db.func.max(RaAccessRule.sort_order))) or 0
    rule = RaAccessRule(**values, sort_order=order + 1, updated_by=actor)
    db.session.add(rule)
    db.session.flush()
    audit.record(
        "ra.access_rule_changed",
        actor,
        target=rule,
        detail={"action": "created", "after": _snapshot(rule)},
    )
    db.session.commit()
    return rule


def update(rule: RaAccessRule, values: dict, actor: User | None) -> RaAccessRule:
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
            "ra.access_rule_changed",
            actor,
            target=rule,
            detail={"action": "updated", "name": rule.name, "changes": changed},
        )
    db.session.commit()
    return rule


def delete(rule: RaAccessRule, actor: User | None) -> None:
    if rule.is_active and _last_active(rule):
        raise ValidationFailed({"rule": "Keep at least one active rule."})
    audit.record(
        "ra.access_rule_changed",
        actor,
        target=rule,
        detail={"action": "deleted", "before": _snapshot(rule)},
    )
    db.session.delete(rule)
    db.session.commit()
