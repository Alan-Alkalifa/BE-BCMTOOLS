"""BCP > Manage: Move to V{n}, a draft taking the active BCP configuration version (D66).

The unit's rows are kept: a condition new in the version gets its standard procedures, a condition
no longer active keeps its rows hidden (they show again if it comes back), and a condition that
stays keeps its rows as they are (new standard procedures are only counted, since the unit may
have removed them on purpose). Signer picks of steps no longer picked are dropped.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden

from ...extensions import db
from ...models import BcpConfigVersion, BcpEvent, BcpPlan, User
from ..admin import audit
from . import config, copy, plans, signers, ui_names


def _target(plan: BcpPlan) -> BcpConfigVersion:
    active = config.active_version()
    if active is None or active.id == plan.config_version_id:
        raise Conflict("This BCP already uses the active configuration.")
    return active


def _active(payload: dict) -> dict[str, dict]:
    return {c["code"]: c for c in payload["workaround"]["conditions"] if c["active"]}


def _procedures(payload: dict) -> dict[str, set[tuple[str, str]]]:
    """(scenario code, procedure code) of the active procedures of each condition."""
    found: dict[str, set[tuple[str, str]]] = {}
    for scenario in payload.get("scenarios") or []:
        if not scenario["active"]:
            continue
        for procedure in scenario["procedures"]:
            if procedure["active"]:
                found.setdefault(scenario["condition_code"], set()).add(
                    (scenario["code"], procedure["code"])
                )
    return found


def _critical(plan: BcpPlan, payload: dict) -> set[int]:
    categories = payload["scope"]["workaround_categories"]
    return {fn.id for fn in plan.functions if fn.in_bia and fn.category in categories}


def _new_columns(old: dict, new: dict) -> list[dict]:
    rows = []
    for code, condition in new.items():
        if code not in old:
            continue
        before = {col["code"] for col in old[code]["columns"] if col["active"]}
        for col in condition["columns"]:
            if col["active"] and col["code"] not in before:
                rows.append(
                    {"condition": ui_names.english(condition["title"]), "label": col["label"]}
                )
    return rows


def preview(plan: BcpPlan) -> dict:
    target = _target(plan)
    current = config.load(plan.config_version_id)
    old, new = _active(current.payload), _active(target.payload)
    with_rows = {row.condition_code for row in plan.workarounds}
    old_procedures, new_procedures = _procedures(current.payload), _procedures(target.payload)
    pickable = signers.pickable_codes(target.payload)
    titles = {s["code"]: ui_names.english(s["title"]) for s in current.payload["approval_steps"]}
    fresh_procedures = []
    for code, condition in new.items():
        if code in old:
            fresh = new_procedures.get(code, set()) - old_procedures.get(code, set())
            if fresh:
                fresh_procedures.append(
                    {"condition": ui_names.english(condition["title"]), "count": len(fresh)}
                )
    return {
        "from": current.code,
        "to": target.code,
        "to_id": target.id,
        "conditions_added": [
            ui_names.english(c["title"])
            for code, c in new.items()
            if code not in old and code not in with_rows
        ],
        "conditions_hidden": [
            ui_names.english(c["title"]) for code, c in old.items() if code not in new
        ],
        # Active again: the rows the unit kept show again (D66).
        "conditions_returning": [
            ui_names.english(c["title"])
            for code, c in new.items()
            if code not in old and code in with_rows
        ],
        "columns_added": _new_columns(old, new),
        "new_standard_procedures": fresh_procedures,
        "signers_dropped": [
            titles.get(code, code)
            for code, user in (plan.signoff_users or {}).items()
            if user and code not in pickable
        ],
        # Signers of the version who couldn't sign this BCP (D73): fix before Submit.
        "signers_blocked": signers.conflicts(
            target.payload,
            {c: u for c, u in (plan.signoff_users or {}).items() if c in pickable},
            plan.coordinator_id,
            plan.alternate_id,
        ),
        "rows_affected": [
            {
                "condition": ui_names.english(
                    new.get(item["row"].condition_code, {}).get("title", item["row"].condition_code)
                ),
                "scenario": item["row"].scenario_name,
                "dropped": item["dropped"],
                "becomes_all": item["becomes_all"],
            }
            for item in copy.prune_rows(plan, _critical(plan, target.payload))
        ],
    }


def run(plan: BcpPlan, revision: int, version_id: int, actor: User) -> BcpPlan:
    if refusal := plans.edit_refusal(plan, actor):
        raise Forbidden(refusal)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    target = _target(plan)
    if target.id != version_id:
        raise Conflict("The BCP configuration changed. Review the changes again.")
    current = config.load(plan.config_version_id)
    before = current.code
    old = _active(current.payload)
    with_rows = {row.condition_code for row in plan.workarounds}
    # Only conditions new in the version get their standard procedures (as the preview says);
    # a condition the unit left without rows stays as it is.
    fresh = {code for code in _active(target.payload) if code not in old and code not in with_rows}
    if fresh:
        copy.workarounds(plan, target.payload, only=fresh)
    pickable = signers.pickable_codes(target.payload)
    if plan.signoff_users:
        plan.signoff_users = {
            code: user for code, user in plan.signoff_users.items() if code in pickable
        }
    for item in copy.prune_rows(plan, _critical(plan, target.payload)):
        item["row"].functions = item["keep"]
    plan.config_version_id = target.id
    plan.revision += 1
    plan.updated_by_id = actor.id
    detail = {"from": before, "to": target.code}
    plan.events.append(BcpEvent(action="moved_version", actor_id=actor.id, detail=detail))
    audit.record("bcp.moved_version", actor, target=plan, detail={"ref_no": plan.ref_no, **detail})
    db.session.commit()
    return plan
