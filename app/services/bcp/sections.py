"""Saving a BCP one tab at a time: the summary (the BCP name) and each workaround condition
(its procedure rows and its extra fields per business function). Every save checks the
revision, so two people can't overwrite each other."""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpEvent, BcpPlan, BcpWorkaround, User
from ..admin import audit
from . import config, copy, plans, signers, ui_names


def _editable(plan: BcpPlan, revision: int, actor: User) -> None:
    if refusal := plans.edit_refusal(plan, actor):
        raise Forbidden(refusal)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")


def _saved(plan: BcpPlan, actor: User, section: str) -> BcpPlan:
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(BcpEvent(action="saved", actor_id=actor.id, detail={"section": section}))
    audit.record(
        "bcp.saved", actor, target=plan, detail={"ref_no": plan.ref_no, "section": section}
    )
    db.session.commit()
    return plan


def save_summary(plan: BcpPlan, body, actor: User) -> BcpPlan:
    _editable(plan, body.revision, actor)
    if body.signoff_users is not None:
        payload = config.load(plan.config_version_id).payload
        by_code = {s["code"]: s for s in payload["approval_steps"]}
        allowed = signers.pickable_codes(payload)
        before = plan.signoff_users or {}
        for code, user_id in body.signoff_users.items():
            if code not in allowed:
                raise ValidationFailed(
                    {f"signoff_users.{code}": "Not a sign-off step whose signer is picked."}
                )
            # Only a new pick is checked; a pick that no longer qualifies (after a sync or a
            # role change) stays listed in what the BCP misses instead of blocking every save.
            if user_id is None or before.get(code) == user_id:
                continue
            if db.session.get(User, user_id) is None:
                raise ValidationFailed({f"signoff_users.{code}": "Pick an existing user."})
            if problem := signers.user_problem(user_id, by_code[code], plan, editing=actor.id):
                title = ui_names.english(by_code[code]["title"])
                raise ValidationFailed({f"signoff_users.{code}": f"{title}: {problem}."})
        plan.signoff_users = {
            code: user_id for code, user_id in body.signoff_users.items() if user_id
        }
    plan.name = body.name
    return _saved(plan, actor, "summary")


def save_condition(plan: BcpPlan, code: str, body, actor: User) -> BcpPlan:
    payload = config.load(plan.config_version_id).payload
    condition = next(
        (c for c in payload["workaround"]["conditions"] if c["code"] == code and c["active"]),
        None,
    )
    if condition is None:
        raise NotFound()
    _editable(plan, body.revision, actor)
    critical = critical_ids(plan, payload)
    for index, row in enumerate(body.rows):
        if row.functions != "all" and not set(row.functions) <= critical:
            raise ValidationFailed(
                {f"rows.{index}.functions": "Pick business critical functions of this BCP."}
            )
    columns = {c["code"] for c in condition["columns"] if c["active"]}
    functions = {fn.id: fn for fn in plan.functions}
    for index, item in enumerate(body.fields):
        unknown = sorted(set(item.values) - columns)
        if item.function_id not in functions or unknown:
            raise ValidationFailed(
                {
                    f"fields.{index}": f"{', '.join(unknown)} is not a field of this condition."
                    if unknown
                    else "Not a business function of this BCP."
                }
            )
    if body.priority_unit is not None:
        if not condition.get("priority_option"):
            raise ValidationFailed({"priority_unit": "This condition has no priority-unit option."})
        options = dict(plan.condition_options or {})
        options[code] = {**options.get(code, {}), "priority_unit": body.priority_unit}
        plan.condition_options = options
    old = {w.id: w for w in plan.workarounds if w.condition_code == code}
    for row in old.values():
        plan.workarounds.remove(row)
    db.session.flush()
    for seq, row in enumerate(body.rows, 1):
        # Each old row hands its procedure code to one row at most.
        before = old.pop(row.id, None) if row.id else None
        keep_code = before is not None and before.scenario_code == row.scenario_code
        plan.workarounds.append(
            BcpWorkaround(
                condition_code=code,
                seq=seq,
                scenario_code=row.scenario_code,
                scenario_name=row.scenario_name,
                procedure_code=before.procedure_code if before is not None and keep_code else None,
                procedure=row.procedure,
                form=row.form,
                pic=row.pic,
                functions=row.functions
                if row.functions == "all"
                else list(dict.fromkeys(row.functions)),
            )
        )
    for item in body.fields:
        fn = functions[item.function_id]
        # Values of columns made inactive since are kept; the posted columns are replaced.
        kept = {
            key: value
            for key, value in (fn.fields or {}).get(code, {}).items()
            if key not in columns
        }
        values = {key: value for key, value in item.values.items() if value}
        fn.fields = {**(fn.fields or {}), code: {**kept, **values}}
    return _saved(plan, actor, code)


def critical_ids(plan: BcpPlan, payload: dict) -> set[int]:
    categories = payload["scope"]["workaround_categories"]
    return {fn.id for fn in plan.functions if fn.in_bia and fn.category in categories}


def remove_function(plan: BcpPlan, function_id: int, revision: int, actor: User) -> BcpPlan:
    """Remove a function the latest BIA no longer has, with its condition fields; the procedure
    rows naming it drop it (a row left with none covers every business critical function)."""
    _editable(plan, revision, actor)
    fn = next((row for row in plan.functions if row.id == function_id), None)
    if fn is None:
        raise NotFound()
    if fn.in_bia:
        raise Conflict("Only a function that is no longer in the BIA can be removed.")
    payload = config.load(plan.config_version_id).payload
    for item in copy.prune_rows(plan, critical_ids(plan, payload) - {fn.id}):
        item["row"].functions = item["keep"]
    plan.functions.remove(fn)
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(
        BcpEvent(action="function_removed", actor_id=actor.id, detail={"name": fn.name})
    )
    audit.record(
        "bcp.function_removed", actor, target=plan, detail={"ref_no": plan.ref_no, "name": fn.name}
    )
    db.session.commit()
    return plan
