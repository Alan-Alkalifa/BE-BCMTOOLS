"""Saving a BCP one tab at a time: the summary (the BCP name) and each workaround condition
(its procedure rows and its extra fields per business function). Every save checks the
revision, so two people can't overwrite each other."""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpEvent, BcpPlan, BcpWorkaround, User
from ..admin import audit
from . import config, plans, signers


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
        allowed = signers.pickable_codes(payload)
        for code, user_id in body.signoff_users.items():
            if code not in allowed:
                raise ValidationFailed(
                    {f"signoff_users.{code}": "Not a sign-off step whose signer is picked."}
                )
            if user_id is not None and db.session.get(User, user_id) is None:
                raise ValidationFailed({f"signoff_users.{code}": "Pick an existing user."})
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
                procedure_code=before.procedure_code if keep_code else None,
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
    return {fn.id for fn in plan.functions if fn.category in categories}
