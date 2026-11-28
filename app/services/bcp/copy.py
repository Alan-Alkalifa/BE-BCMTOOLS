"""What a new BCP copies: the BIA's summary (once, never live) and the scenario procedures of
its BCP configuration version."""

from __future__ import annotations

from ...extensions import db
from ...models import Application, BcpFunction, BcpPlan, BcpWorkaround, BiancaAssessment
from ..bianca import calculator
from ..bianca import config as bianca_config


def _app(dep, master: Application | None) -> dict:
    rto = (master.rto_hours if master and master.rto_hours else None) or dep.rto
    return {
        "application_id": dep.application_id,
        "name": master.application_name if master else dep.application_name,
        "rto": rto,
        "rto_hours": calculator.parse_hours(rto).value,
        "is_other": bool(dep.is_other or dep.application_id is None),
    }


def from_bia(plan: BcpPlan, bia: BiancaAssessment) -> None:
    plan.bia_assessment_id, plan.bia_ref_no = bia.id, bia.ref_no
    plan.bia_finalised_at = bia.finalised_at
    # The Group path is stored normalised (no NULL) so "one running BCP per Group" holds.
    plan.directorate, plan.sub_directorate, plan.org_group = (
        (getattr(bia, field) or "").strip()
        for field in ("directorate", "sub_directorate", "org_group")
    )
    plan.group_description = bia.group_description
    plan.coordinator_id, plan.alternate_id = bia.bcm_coordinator_id, bia.bcm_alternate_id
    cfg = bianca_config.load(bia)
    for fn in bia.functions:
        apps = []
        for dep in fn.it_dependencies:
            if not (dep.application_id or dep.application_name):
                continue
            master = db.session.get(Application, dep.application_id) if dep.application_id else None
            apps.append(_app(dep, master))
        hours = calculator.mtd_hours(fn.expected_mtd, cfg)
        plan.functions.append(
            BcpFunction(
                seq=fn.seq,
                source_function_id=fn.id,
                name=fn.name,
                category=fn.category,
                expected_mtd=fn.expected_mtd,
                mtd_hours=hours,
                apps=apps,
                in_bia=True,
                fields={},
            )
        )


def workarounds(plan: BcpPlan, payload: dict) -> None:
    """Every active procedure of every active scenario of every active condition, in order."""
    scenarios = payload.get("scenarios") or []
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"]:
            continue
        seq = 0
        for scenario in scenarios:
            if not scenario["active"] or scenario["condition_code"] != condition["code"]:
                continue
            for procedure in scenario["procedures"]:
                if not procedure["active"]:
                    continue
                seq += 1
                plan.workarounds.append(
                    BcpWorkaround(
                        condition_code=condition["code"],
                        seq=seq,
                        scenario_code=scenario["code"],
                        scenario_name=scenario["name"],
                        procedure_code=procedure["code"],
                        procedure=procedure["procedure"],
                        form=procedure.get("form") or "",
                        pic=procedure["pic"],
                        functions="all",
                    )
                )


def rto_over_mtd(function: BcpFunction) -> bool | None:
    """Is the longest RTO of the function's applications above its MTD? None when either is
    missing (no application, an RTO that can't be read, or an MTD such as NA)."""
    hours = [app["rto_hours"] for app in function.apps or [] if app.get("rto_hours") is not None]
    if function.mtd_hours is None or not hours:
        return None
    return max(hours) > float(function.mtd_hours)
