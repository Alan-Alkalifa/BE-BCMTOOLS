"""Demo data for Master data > Business functions (`flask bianca seed-function-master-demo`).
Never in production.

For a few active Groups of the organisation it makes the BIAs of three periods: two years ago
and last year final, this year a draft (only where the Group has no BIA this year yet). Each
Group has two business functions whose content changes from one period to the next (the loss
grows, the Expected MTD tightens, an IT system is added, the description and timings change), so
each master row has up to three versions and its history shows what changed. Then:

- this year's draft of the last Group looks a function up from the first Group (name locked,
  "Looked up by 1 function"),
- one row is renamed and one taken off the lookup (the Master data changes in the history),
- "Customer Complaint Handling" is in two Groups (two rows of the same name, both offered by
  the lookup and by Upload Excel).

The demo BIAs are marked by their Group description (`DEMO_MARK`); `--reset` deletes them and
the master rows only they had.
"""

from __future__ import annotations

import copy
from datetime import datetime

from ...extensions import db
from ...models import (
    Application,
    BiancaAssessment,
    BiancaFunctionVersion,
    OrganizationUnit,
    RaLocation,
    User,
)
from ...schemas.bianca.assessment import AssessmentIn, FunctionIn
from ..auth import users as user_service
from ..scca.workdays import local_today, now_utc
from . import assessments, attachments, config, function_master, period
from .demo import DEMO_ORG_PDF, _apply_state, _build_payload

DEMO_MARK = "DEMO MASTER FUNCTION:"
# Two business functions a Group, taking turns down the Groups picked.
FUNCTIONS = (
    ("Payment Settlement", "Customer Complaint Handling"),
    ("Branch Cash Management", "Regulatory Reporting"),
    ("Treasury Reconciliation", "Vendor Payment Processing"),
    ("IT Service Desk", "Customer Complaint Handling"),
    ("Core Banking Batch Monitoring", "Card Dispute Resolution"),
    ("Loan Disbursement", "Collateral Administration"),
)
DESCRIPTIONS = (
    "Processes and settles the {name} items received during the business day.",
    "Processes and settles the {name} items received during the day, including the "
    "BI-FAST cut-off.",
    "Processes, verifies and settles the {name} items received during the day, BI-FAST and "
    "RTGS cut-offs included; exceptions are escalated the same day.",
)
TIMINGS = ("09:00 - 16:00 WIB", "08:00 - 17:00 WIB", "07:30 - 18:00 WIB")


def _groups(limit: int) -> list[OrganizationUnit]:
    return list(
        db.session.scalars(
            db.select(OrganizationUnit)
            .where(OrganizationUnit.is_active.is_(True), OrganizationUnit.org_group != "")
            .order_by(OrganizationUnit.directorate, OrganizationUnit.org_group)
            .limit(limit)
        )
    )


def _owner_of(unit: OrganizationUnit, actor: User) -> User:
    """Who makes the Group's demo BIAs: its owner or a user of the Group, else `actor` (who must
    be able to pick any Group: a BCM Admin)."""
    org = (unit.directorate, unit.sub_directorate, unit.org_group)
    candidates = [db.session.get(User, unit.owner_id) if unit.owner_id else None]
    candidates += db.session.scalars(
        db.select(User)
        .where(User.is_active.is_(True), User.org_group == unit.org_group)
        .order_by(User.id)
    ).all()
    for user in [*candidates, actor]:
        if user is not None and user.is_active and assessments.own_group_problem(org, user) is None:
            return user
    raise ValueError(
        f"Nobody can make {unit.org_group}'s BIAs: give --owner a BCM Admin (who picks any Group)."
    )


def _function(base: dict, name: str, index: int, year: int, cfg) -> dict:
    """The function `name` as it is in its BIA of the `year`-th period (0, 1 or 2)."""
    fn = copy.deepcopy(base)
    fn["name"] = name
    grow = 1 + 0.25 * year + 0.1 * index
    fn["loss"] = [int(value * grow) for value in fn["loss"]]
    mtds = list(cfg.EXPECTED_MTD)
    if mtds:  # tightens a step each period
        start = min(len(mtds) - 1, 3 + index)
        fn["expected_mtd"] = mtds[max(0, start - year)]
        fn["dependencies"] = [
            {**row, "up_mtd": fn["expected_mtd"], "down_mtd": fn["expected_mtd"]}
            if row.get("up_mtd") in cfg.DEPENDENCY_MTD
            else row
            for row in fn.get("dependencies") or []
        ]
        if fn["expected_mtd"] not in cfg.DEPENDENCY_MTD:
            fn["dependencies"] = copy.deepcopy(base.get("dependencies") or [])
    fn["description"] = DESCRIPTIONS[year].format(name=name.lower())
    fn["critical_timings"] = TIMINGS[year]
    fn["critical_activity"] = f"{name}: daily cut-off and reconciliation"
    fn["vital_record"] = f"{name} daily ledger"
    fn["staff_required"] = (fn.get("staff_required") or 2) + year
    fn["seats_required"] = (fn.get("seats_required") or 4) + year
    if year >= 1 and cfg.FREQUENCIES:
        fn["frequency"] = list(cfg.FREQUENCIES)[(index + year) % len(cfg.FREQUENCIES)]
    if year >= 1:  # a reporting tool joins the IT dependencies
        usage = fn["it_dependencies"][0].get("system_usage") if fn["it_dependencies"] else None
        fn["it_dependencies"] = list(fn["it_dependencies"]) + [
            {
                "is_other": True,
                "application_name": f"{name} Reporting Tool",
                "rto": "8 hrs",
                "rpo": "LSB",
                "workaround": fn["it_dependencies"][0].get("workaround")
                if fn["it_dependencies"]
                else None,
                "backlog_hours": 2 + year,
                "system_usage": usage,
            }
        ]
    return fn


def _payload(unit, seq, owner, cfg, locs, apps, names, year) -> AssessmentIn:
    base = _build_payload(unit.org_group, seq, owner, owner.email or "", cfg, locs, apps)
    data = base.model_dump()
    data["group_description"] = f"{DEMO_MARK} {unit.org_group}"
    data["directorate"] = unit.directorate
    data["sub_directorate"] = unit.sub_directorate
    data["org_group"] = unit.org_group
    template = data["functions"][0]
    data["functions"] = [
        _function(template, name, index, year, cfg) for index, name in enumerate(names)
    ]
    return AssessmentIn.model_validate(data)


def _date_versions(bia: BiancaAssessment, when: datetime) -> None:
    """The BIA's versions as of `when` (made and last saved then), in the master's history."""
    for row in db.session.scalars(
        db.select(BiancaFunctionVersion).where(BiancaFunctionVersion.assessment_id == bia.id)
    ):
        row.created_at = row.updated_at = when


def _this_year_bia(unit: OrganizationUnit) -> BiancaAssessment | None:
    org = (unit.directorate, unit.sub_directorate, unit.org_group)
    return period.other_bia(org, period.year(local_today()))


def seed(owner_email: str, groups: int = 4) -> dict:
    """Make the demo BIAs and master changes; `owner_email` makes the Master data changes and
    owns the BIAs of Groups without an owner."""
    actor = user_service.get_by_username(owner_email)
    if actor is None or not actor.is_active:
        raise ValueError(f"No active user {owner_email}.")
    config.seed()
    db.session.flush()
    cfg = config.load()
    units = _groups(max(1, groups))
    if len(units) < 2:
        raise ValueError("The demo needs two active Groups in Master data > Organization.")
    locs = db.session.scalars(db.select(RaLocation).order_by(RaLocation.id)).all()
    apps = db.session.scalars(
        db.select(Application).where(Application.is_active.is_(True)).order_by(Application.id)
    ).all()
    now = now_utc()
    this_year = local_today().year
    made: list[dict] = []
    drafts: dict[int, BiancaAssessment] = {}

    for seq, unit in enumerate(units):
        owner = _owner_of(unit, actor)
        names = FUNCTIONS[seq % len(FUNCTIONS)]
        for year, period_year in enumerate((this_year - 2, this_year - 1, this_year)):
            if period_year == this_year and _this_year_bia(unit) is not None:
                made.append({"group": unit.org_group, "period": str(period_year), "ref_no": None})
                continue
            payload = _payload(unit, seq, owner, cfg, locs, apps, names, year)
            bia = assessments.create(payload, owner, configuration=cfg, check_period=False)
            bia.group_description = payload.group_description
            attachments.store_org_structure(
                bia, owner, "demo-organisation-structure.pdf", DEMO_ORG_PDF
            )
            if period_year == this_year:
                _apply_state(bia, "draft", 2, owner, cfg, now)
                drafts[seq] = bia
            else:  # final in June of its year
                age = (now.replace(tzinfo=None) - datetime(period_year, 6, 20, 3, 0)).days
                _apply_state(bia, "final", max(0, age), owner, cfg, now)
            db.session.flush()
            function_master.sync(bia)  # the period of its made date
            _date_versions(bia, bia.created_at)
            made.append({"group": unit.org_group, "period": str(period_year), "ref_no": bia.ref_no})

    first = units[0]
    masters = {
        (row.org_group, row.name): row
        for row in db.session.scalars(
            db.select(function_master.BiancaFunctionMaster).where(
                function_master.BiancaFunctionMaster.org_group.in_([u.org_group for u in units])
            )
        )
    }

    # The last Group's draft looks a function up from the first Group.
    looked_up = None
    source = masters.get((first.org_group, FUNCTIONS[0][0]))
    last_seq = max(drafts) if drafts else None
    if source is not None and last_seq is not None and last_seq != 0:
        draft = drafts[last_seq]
        content = function_master.content(source, draft.id)
        if content is not None:
            content["loss"] = [int(value * 0.6) for value in content["loss"]]
            sent = [
                FunctionIn.model_validate(function_master.snapshot(fn)) for fn in draft.functions
            ]
            assessments.update(
                draft,
                AssessmentIn.model_validate(
                    {"functions": [*sent, FunctionIn.model_validate(content)]}
                ),
                draft.created_by or actor,
            )
            draft.group_description = f"{DEMO_MARK} {units[last_seq].org_group}"
            db.session.flush()
            _date_versions(draft, draft.created_at)
            looked_up = f"{source.name} ({first.org_group}) into {draft.ref_no}"

    # Master data: one row renamed, one taken off the lookup.
    renamed = off = None
    second = units[1]
    row = masters.get((second.org_group, FUNCTIONS[1][1]))
    if row is not None:
        old = row.name
        function_master.rename(row, f"{old} (OJK and BI)", actor)
        renamed = f"{old} -> {row.name} ({second.org_group})"
    if len(units) > 2:
        third = units[2]
        row = masters.get((third.org_group, FUNCTIONS[2][1]))
        if row is not None:
            function_master.set_active(row, False, actor)
            off = f"{row.name} ({third.org_group})"
    db.session.commit()
    return {"bias": made, "looked_up": looked_up, "renamed": renamed, "off": off}


def reset() -> int:
    """Delete the demo BIAs and the master rows only they had."""
    rows = db.session.scalars(
        db.select(BiancaAssessment).where(BiancaAssessment.group_description.like(f"{DEMO_MARK}%"))
    ).all()
    for row in rows:
        assessments.delete(row)
    db.session.flush()
    function_master.prune()
    db.session.commit()
    return len(rows)


__all__ = ["DEMO_MARK", "reset", "seed"]
