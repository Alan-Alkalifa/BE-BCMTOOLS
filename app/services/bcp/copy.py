"""What a new BCP copies: the BIA's summary (once, never live) and the scenario procedures of
its BCP configuration version."""

from __future__ import annotations

from ...extensions import db
from ...models import (
    Application,
    BcpFunction,
    BcpPlan,
    BcpWorkaround,
    BiancaAssessment,
    BiancaFunction,
)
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


def function_values(fn: BiancaFunction, cfg) -> dict:
    """What a BCP copies of one BIA function (on create and on sync)."""
    apps = []
    for dep in fn.it_dependencies:
        if not (dep.application_id or dep.application_name):
            continue
        master = db.session.get(Application, dep.application_id) if dep.application_id else None
        apps.append(_app(dep, master))
    return {
        "seq": fn.seq,
        "source_function_id": fn.id,
        "name": fn.name,
        "category": fn.category,
        "expected_mtd": fn.expected_mtd,
        "mtd_hours": calculator.mtd_hours(fn.expected_mtd, cfg),
        "apps": apps,
        "staff_required": fn.staff_required,
    }


def from_bia(plan: BcpPlan, bia: BiancaAssessment) -> None:
    copy_header(plan, bia)
    # The Group path is stored normalised (no NULL) so "one running BCP per Group" holds.
    plan.directorate, plan.sub_directorate, plan.org_group = (
        (getattr(bia, field) or "").strip()
        for field in ("directorate", "sub_directorate", "org_group")
    )
    cfg = bianca_config.load(bia)
    for fn in bia.functions:
        plan.functions.append(BcpFunction(**function_values(fn, cfg), in_bia=True, fields={}))


def copy_header(plan: BcpPlan, bia: BiancaAssessment) -> None:
    """The BIA reference, the Group description and who coordinates (on create and on sync)."""
    plan.bia_assessment_id, plan.bia_ref_no = bia.id, bia.ref_no
    plan.bia_finalised_at = bia.finalised_at
    plan.group_description = bia.group_description
    plan.coordinator_id, plan.alternate_id = bia.bcm_coordinator_id, bia.bcm_alternate_id


def refresh_rtos(apps: list[dict] | None) -> list[dict]:
    """The copied applications with the RTO the application master has now, where it has one."""
    fresh = []
    for app in apps or []:
        app = dict(app)
        master = (
            db.session.get(Application, app["application_id"])
            if app.get("application_id") and not app.get("is_other")
            else None
        )
        value = (master.rto_hours or "").strip() if master else ""
        if value:
            app["rto"] = value
            app["rto_hours"] = calculator.parse_hours(value).value
        fresh.append(app)
    return fresh


def _key(name: str | None) -> str:
    return (name or "").strip().casefold()


def match_functions(current: list[BcpFunction], incoming: list[BiancaFunction]):
    """Pair the BCP's functions with the BIA's, one to one, in three passes:

    1. by name, the functions still in the BIA (in seq order);
    2. by name, the functions an earlier sync marked as gone, so one that comes back to the BIA
       gets its row and the unit's entries back;
    3. by seq among the rest, only for a pure rename (same category and Expected MTD), so a
       function that left and another that took its place are not merged.

    Returns (pairs, added, removed); removed holds only functions that were still in the BIA."""
    right = sorted(incoming, key=lambda fn: fn.seq)
    live = sorted((fn for fn in current if fn.in_bia), key=lambda fn: fn.seq)
    gone = sorted((fn for fn in current if not fn.in_bia), key=lambda fn: fn.seq)
    pairs = []

    def take(left, same):
        for fn in list(left):
            match = next((other for other in right if same(fn, other)), None)
            if match is not None:
                pairs.append((fn, match))
                left.remove(fn)
                right.remove(match)

    # Same name at the same seq first, so duplicate names pair with their own row.
    take(live, lambda fn, other: _key(other.name) == _key(fn.name) and other.seq == fn.seq)
    take(live, lambda fn, other: _key(other.name) == _key(fn.name))
    take(gone, lambda fn, other: _key(other.name) == _key(fn.name))
    take(
        live,
        lambda fn, other: (
            other.seq == fn.seq
            and other.category == fn.category
            and other.expected_mtd == fn.expected_mtd
        ),
    )
    pairs.sort(key=lambda pair: pair[1].seq)
    return pairs, right, live


def prune_rows(plan: BcpPlan, critical: set[int]) -> list[dict]:
    """The procedure rows naming functions outside `critical`, and what they keep (nothing is
    changed here). A row left with no function covers every business critical function."""
    names: dict = {fn.id: fn.name for fn in plan.functions}
    affected = []
    for row in plan.workarounds:
        if row.functions in (None, "all"):
            continue
        dropped = [fid for fid in row.functions if fid not in critical]
        if not dropped:
            continue
        keep = [fid for fid in row.functions if fid in critical]
        affected.append(
            {
                "row": row,
                "keep": keep or "all",
                "dropped": [names.get(fid, str(fid)) for fid in dropped],
                "becomes_all": not keep,
            }
        )
    return affected


def workarounds(plan: BcpPlan, payload: dict, only: set[str] | None = None) -> None:
    """Every active procedure of every active scenario of every active condition, in order (only
    the conditions in `only` when it is given)."""
    scenarios = payload.get("scenarios") or []
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"] or (only is not None and condition["code"] not in only):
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
