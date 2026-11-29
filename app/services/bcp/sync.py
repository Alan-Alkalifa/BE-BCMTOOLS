"""BCP > Manage: when a BCP is behind its Group's BIA, and bringing it up to date (D26, D64-D66).

A BCP copies its BIA once and never changes by itself. It falls behind when the Group gets a newer
final BIA that still has a function in a required category, or when the RTO of a copied
application changes in the application master (SCCA). Both are worked out when the BCP is read:
there is no stored flag and no hook in the BIA or SCCA modules (D64).
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden

from ...extensions import db
from ...models import Application, BcpEvent, BcpFunction, BcpPlan, BiancaAssessment, User
from ..admin import audit, rbac
from ..bianca import config as bianca_config
from . import config, copy, plans, signers

CHECKED = ("draft", "in_approval")


def _master_rto(app: dict) -> str | None:
    """The application master's RTO for a copied application, when it has one."""
    if app.get("is_other") or not app.get("application_id"):
        return None
    master = db.session.get(Application, app["application_id"])
    value = (master.rto_hours or "").strip() if master else ""
    return value or None


def rto_drift(plan: BcpPlan) -> int:
    """How many copied applications have an RTO in the master different from the copy."""
    count = 0
    for fn in plan.functions:
        if not fn.in_bia:
            # A function the BIA no longer has is never synced, so it never asks for one.
            continue
        for app in fn.apps or []:
            master = _master_rto(app)
            if master is not None and master != (str(app.get("rto") or "")).strip():
                count += 1
    return count


def _iso(value) -> str | None:
    return value.isoformat() + "Z" if value else None


def _bia_ref(bia) -> dict:
    return {"id": bia.id, "ref_no": bia.ref_no, "finalised_at": _iso(bia.finalised_at)}


def status(plan: BcpPlan) -> dict | None:
    """Why the BCP needs a sync (None when it doesn't): only a draft or one in approval is
    checked. A newer final BIA without a required function is "No longer required" instead."""
    if plan.status not in CHECKED:
        return None
    reasons = []
    target = None
    latest = plans.latest_final_for(plan)
    if latest is not None and latest.id != plan.bia_assessment_id and plans.critical_count(latest):
        reasons.append("newer_bia")
        target = latest
    apps = rto_drift(plan)
    if apps:
        reasons.append("rto_changed")
    if not reasons:
        return None
    target = target or plans.bia_of(plan)
    bia = _bia_ref(target) if target else {"id": None, "ref_no": plan.bia_ref_no}
    return {"reasons": reasons, "bia": bia, "apps": apps}


# --- Preview and sync ----------------------------------------------------------------------------

KEPT = [
    "The procedures of every condition",
    "The condition fields of the functions still in the BIA",
    "The signers picked on the Summary BIA tab",
    "The attachment and the Workflow History",
]
COMPARED = ("name", "seq", "category", "expected_mtd")


def _name(user_id: int | None) -> str | None:
    user = db.session.get(User, user_id) if user_id else None
    return (user.display_name or user.email) if user else None


def _apps_text(apps: list[dict] | None) -> str:
    return "; ".join(f"{app.get('name')}: {app.get('rto') or '—'}" for app in apps or [])


def _changes(plan: BcpPlan, found: dict) -> dict:
    """Everything a sync would do, worked out without changing the BCP."""
    payload = config.load(plan.config_version_id).payload
    categories = payload["scope"]["workaround_categories"]
    newer = "newer_bia" in found["reasons"]
    target = db.session.get(BiancaAssessment, found["bia"]["id"]) if found["bia"]["id"] else None
    if newer:
        cfg = bianca_config.load(target)
        pairs, added, removed = copy.match_functions(plan.functions, target.functions)
        updates = [(fn, copy.function_values(other, cfg)) for fn, other in pairs]
        new_rows = [copy.function_values(other, cfg) for other in added]
    else:
        updates = [(fn, {"apps": copy.refresh_rtos(fn.apps)}) for fn in plan.functions if fn.in_bia]
        new_rows, removed = [], []
    # Every paired function is in the BIA after the sync (one marked gone may come back).
    critical = {
        fn.id for fn, values in updates if values.get("category", fn.category) in categories
    }
    return {
        "payload": payload,
        "target": target,
        "newer": newer,
        "updates": updates,
        "added": new_rows,
        "removed": removed,
        "critical": critical,
        "rows": copy.prune_rows(plan, critical),
    }


def _changed(updates: list) -> list[dict]:
    rows = []
    for fn, values in updates:
        for field in COMPARED:
            if field in values and values[field] != getattr(fn, field):
                rows.append(
                    {
                        "name": fn.name,
                        "field": field,
                        "before": getattr(fn, field),
                        "after": values[field],
                    }
                )
        if "apps" in values and _apps_text(values["apps"]) != _apps_text(fn.apps):
            rows.append(
                {
                    "name": fn.name,
                    "field": "rto",
                    "before": _apps_text(fn.apps),
                    "after": _apps_text(values["apps"]),
                }
            )
    return rows


def _found(plan: BcpPlan) -> dict:
    found = status(plan)
    if found is None:
        raise Conflict("This BCP is already up to date.")
    return found


def preview(plan: BcpPlan, user: User) -> dict:
    found = _found(plan)
    change = _changes(plan, found)
    target = change["target"]
    titles = {c["code"]: c["title"] for c in change["payload"]["workaround"]["conditions"]}
    coordinator = alternate = None
    if change["newer"]:
        if target.bcm_coordinator_id != plan.coordinator_id:
            coordinator = {
                "before": _name(plan.coordinator_id),
                "after": _name(target.bcm_coordinator_id),
            }
        if target.bcm_alternate_id != plan.alternate_id:
            alternate = {
                "before": _name(plan.alternate_id),
                "after": _name(target.bcm_alternate_id),
            }
        editors = (target.bcm_coordinator_id, target.bcm_alternate_id)
    else:
        editors = (plan.coordinator_id, plan.alternate_id)
    blocked = signers.conflicts(change["payload"], plan.signoff_users, *editors)
    # Who may still open it afterwards: as plans.can_view, with the new coordinators.
    keeps_access = user.id in (*editors, plan.created_by_id) or "bcp.view_all" in (
        rbac.permission_codes(user)
    )
    return {
        "reasons": found["reasons"],
        "from_bia": {"ref_no": plan.bia_ref_no, "finalised_at": _iso(plan.bia_finalised_at)},
        "to_bia": found["bia"],
        "functions": {
            "added": [
                {"name": v["name"], "category": v["category"], "expected_mtd": v["expected_mtd"]}
                for v in change["added"]
            ],
            "removed": [{"name": fn.name, "category": fn.category} for fn in change["removed"]],
            "changed": _changed(change["updates"]),
        },
        "coordinator": coordinator,
        "alternate": alternate,
        "rows_affected": [
            {
                "condition": titles.get(item["row"].condition_code, item["row"].condition_code),
                "scenario": item["row"].scenario_name,
                "dropped": item["dropped"],
                "becomes_all": item["becomes_all"],
            }
            for item in change["rows"]
        ],
        "kept": KEPT,
        "you_keep_editing": user.id in editors,
        "you_keep_access": keeps_access,
        # Signers who could no longer sign with the new coordinators (D73): fix before Submit.
        "signers_blocked": blocked,
    }


def run(plan: BcpPlan, revision: int, bia_id: int, actor: User) -> BcpPlan:
    """Copy the BIA again into a draft, keeping what the unit filled in (D66)."""
    if refusal := plans.edit_refusal(plan, actor):
        raise Forbidden(refusal)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    found = _found(plan)
    if found["bia"]["id"] != bia_id:
        raise Conflict("A newer BIA was finalised. Review the changes again.")
    change = _changes(plan, found)
    from_bia = plan.bia_ref_no
    changed = len(_changed(change["updates"]))
    if change["newer"]:
        copy.copy_header(plan, change["target"])
    for fn, values in change["updates"]:
        for field, value in values.items():
            setattr(fn, field, value)
        fn.in_bia = True
    for values in change["added"]:
        plan.functions.append(BcpFunction(**values, in_bia=True, fields={}))
    for fn in change["removed"]:
        fn.in_bia = False
    for item in change["rows"]:
        item["row"].functions = item["keep"]
    plan.revision += 1
    plan.updated_by_id = actor.id
    detail = {
        "from_bia": from_bia,
        "to_bia": plan.bia_ref_no,
        "reasons": found["reasons"],
        "added": len(change["added"]),
        "removed": len(change["removed"]),
        "changed": changed,
    }
    plan.events.append(BcpEvent(action="synced", actor_id=actor.id, detail=detail))
    audit.record("bcp.synced", actor, target=plan, detail={"ref_no": plan.ref_no, **detail})
    db.session.commit()
    return plan
