"""Master data > BCP scenario and procedure, edited live (no draft).

The master is filled on its first read from the active BCP configuration (whose V1 carries the
scenarios of Template BCP ver.23). A BCP configuration version keeps a copy (`apply`): the draft
follows every save of the master, a published version keeps what it was published with.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpConfigVersion, BcpProcedure, BcpScenario, User
from ...schemas.bcp.config import Code
from ...schemas.common import Long, Name, Schema
from ..admin import audit
from .defaults import default_payload


class ProcedureIn(Schema):
    code: Code
    name: Name = Field(min_length=1)
    procedure: Long = Field(min_length=1)
    form: Long = ""
    pic: Name = Field(min_length=1)
    notes: Long = ""
    active: bool = True


class ScenarioIn(Schema):
    code: Code
    name: Name = Field(min_length=1)
    condition_code: Code
    description: Long = ""
    active: bool = True
    procedures: list[ProcedureIn] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_procedures(self):
        codes = [row.code for row in self.procedures]
        if len(set(codes)) != len(codes):
            raise ValueError(f"Scenario {self.code}: a procedure code is listed twice.")
        return self


class ScenarioList(Schema):
    scenarios: list[ScenarioIn] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_scenarios(self):
        codes = [row.code for row in self.scenarios]
        if len(set(codes)) != len(codes):
            raise ValueError("A scenario code is listed twice.")
        return self


def _view(row: BcpScenario) -> dict:
    return {
        "code": row.code,
        "name": row.name,
        "condition_code": row.condition_code,
        "description": row.description or "",
        "active": row.is_active,
        "procedures": [
            {
                "code": p.code,
                "name": p.name,
                "procedure": p.procedure,
                "form": p.form or "",
                "pic": p.pic,
                "notes": p.notes or "",
                "active": p.is_active,
            }
            for p in row.procedures
        ],
    }


def _rows() -> list[BcpScenario]:
    return list(db.session.scalars(db.select(BcpScenario).order_by(BcpScenario.sort_order)))


def _scenario_row(data: dict, order: int, actor: User | None = None) -> BcpScenario:
    return BcpScenario(
        code=data["code"],
        name=data["name"],
        condition_code=data["condition_code"],
        description=data.get("description") or "",
        sort_order=order,
        is_active=data.get("active", True),
        updated_by_id=actor.id if actor else None,
        procedures=[
            BcpProcedure(
                code=p["code"],
                name=p["name"],
                procedure=p["procedure"],
                form=p.get("form") or "",
                pic=p["pic"],
                notes=p.get("notes") or "",
                sort_order=index,
                is_active=p.get("active", True),
            )
            for index, p in enumerate(data["procedures"])
        ],
    )


def _seed() -> None:
    """Fill an empty master from the active BCP configuration (the template when none)."""
    from .config import active_version

    if db.session.scalar(db.select(BcpScenario.id).limit(1)) is not None:
        return
    version = active_version(lock=True)  # serializes two first reads
    if db.session.scalar(db.select(BcpScenario.id).limit(1)) is not None:
        return
    payload = version.payload if version else default_payload()
    for order, row in enumerate(payload.get("scenarios") or default_payload()["scenarios"]):
        db.session.add(_scenario_row(row, order))
    db.session.flush()


def current() -> list[dict]:
    _seed()
    return [_view(row) for row in _rows()]


def apply(payload: dict) -> dict:
    """`payload` with the master's scenarios: what a BCP configuration version stores."""
    return {**payload, "scenarios": current()}


def _target_version() -> BcpConfigVersion | None:
    """The version whose conditions the master follows: the draft, else the active one."""
    from .config import active_version

    draft = db.session.scalar(db.select(BcpConfigVersion).where(BcpConfigVersion.slot == "draft"))
    return draft or active_version()


def conditions() -> tuple[list[dict], str | None]:
    version = _target_version()
    if version is None:
        return [], None
    rows = version.payload["workaround"]["conditions"]
    return [{"code": c["code"], "title": c["title"], "active": c["active"]} for c in rows], (
        version.code
    )


def published_codes() -> dict[str, str]:
    """Scenario code -> the first published version that had it."""
    found: dict[str, str] = {}
    for version in db.session.scalars(
        db.select(BcpConfigVersion)
        .where(BcpConfigVersion.status.in_(("active", "retired")))
        .order_by(BcpConfigVersion.id)
    ):
        for row in version.payload.get("scenarios") or []:
            found.setdefault(row["code"], version.code)
    return found


def save(data: ScenarioList, actor: User) -> list[dict]:
    before = current()
    known, code = conditions()
    known_codes = {row["code"] for row in known}
    for row in data.scenarios:
        if row.condition_code not in known_codes:
            raise ValidationFailed(
                {
                    "scenarios": f"{row.code}: condition {row.condition_code} is not a workaround"
                    f" condition of BCP configuration {code}."
                }
            )
    kept = {row.code for row in data.scenarios}
    for scenario, version in published_codes().items():
        if scenario not in kept:
            raise ValidationFailed(
                {
                    "scenarios": f"{scenario} was published in {version} and can't be removed."
                    " Make it inactive instead."
                }
            )
    for row in _rows():
        db.session.delete(row)
    db.session.flush()
    db.session.add_all(
        _scenario_row(row.model_dump(), order, actor) for order, row in enumerate(data.scenarios)
    )
    db.session.flush()
    after = [_view(row) for row in _rows()]
    draft = db.session.scalar(
        db.select(BcpConfigVersion).where(BcpConfigVersion.slot == "draft").with_for_update()
    )
    if draft is not None:
        draft.payload = {**draft.payload, "scenarios": after}
        if draft.requested_by_id is not None:
            # As any draft edit (config._saved): the approver must see the new procedures.
            draft.requested_by_id, draft.requested_at = None, None
            draft.revision += 1
    audit.record(
        "masterdata.bcp_scenarios.updated", actor, detail={"before": before, "after": after}
    )
    db.session.commit()
    return after
