"""SCCA configuration > Access scope: the rules, and Check a user."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import SccaAccessRule, User
from ...models.scca import CATEGORIES, RENEWAL_STATUSES
from ...schemas.scca.access import AccessRuleIn
from ...services.scca import access_rules, scope
from .. import api_bp

BASE = "/admin/settings/scca/access-rules"


def _values() -> dict:
    return AccessRuleIn.model_validate(request.get_json(silent=True) or {}).model_dump()


@api_bp.get(BASE)
@require_permission("scca.config.view", "scca.settings.manage")
def scca_access_rules_list():
    levels = sorted(
        value
        for value in db.session.scalars(
            db.select(User.org_level).where(User.org_level.is_not(None)).distinct()
        )
        if value
    )
    directorates = sorted(
        value
        for value in db.session.scalars(
            db.select(User.directorate).where(User.directorate.is_not(None)).distinct()
        )
        if value
    )
    return jsonify(
        items=[access_rules.view(rule) for rule in access_rules.all_rules()],
        options={
            "levels": sorted(set(levels) | {"D-1", "D-2", "D-3"}),
            "directorates": directorates,
            "reasons": access_rules.lookup_reasons(),
            "categories": list(CATEGORIES),
            "renewal_statuses": [
                {"code": code, "label": scope.STATUS_LABELS[code]} for code in RENEWAL_STATUSES
            ],
        },
    )


@api_bp.post(BASE)
@require_permission("scca.settings.manage")
def scca_access_rule_create():
    rule = access_rules.create(_values(), current_user())
    return jsonify(access_rules.view(rule)), 201


@api_bp.put(f"{BASE}/<int:rule_id>")
@require_permission("scca.settings.manage")
def scca_access_rule_update(rule_id: int):
    rule = db.get_or_404(SccaAccessRule, rule_id)
    return jsonify(access_rules.view(access_rules.update(rule, _values(), current_user())))


@api_bp.delete(f"{BASE}/<int:rule_id>")
@require_permission("scca.settings.manage")
def scca_access_rule_delete(rule_id: int):
    access_rules.delete(db.get_or_404(SccaAccessRule, rule_id), current_user())
    return "", 204


@api_bp.get(f"{BASE}/check")
@require_permission("scca.config.view", "scca.settings.manage")
def scca_access_rule_check():
    user = db.get_or_404(User, request.args.get("user_id", type=int) or 0)
    return jsonify(scope.check_user(user))
