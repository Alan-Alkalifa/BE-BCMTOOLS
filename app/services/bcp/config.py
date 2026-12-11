"""BCP configuration versions: one active, at most one draft, the rest retired.

The draft is edited one part at a time (one tab of Administration > BCP configuration); every
save checks the revision, so two people can't overwrite each other. Publishing takes two
people: one requests, another publishes. A BCP keeps the version it was made with (`load`).
"""

from copy import deepcopy
from types import SimpleNamespace

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpConfigVersion, BcpPlan, User
from ...schemas.bcp.config import validate_part
from ..admin import audit, rbac
from ..bianca import config as bianca_config
from ..bianca.config_diff import parameter_changes
from ..scca.workdays import now_utc
from . import scenario_master, signers
from .defaults import default_payload


class BcpConfiguration(SimpleNamespace):
    def __init__(self, payload: dict, version_id: int | None = None, code: str = "V1"):
        super().__init__(payload=payload, version_id=version_id, code=code)


def active_version(lock: bool = False) -> BcpConfigVersion | None:
    query = db.select(BcpConfigVersion).where(BcpConfigVersion.slot == "active")
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.session.scalar(query)


def seed() -> BcpConfigVersion:
    """Idempotent baseline; never overwrites administrator changes."""
    row = active_version()
    if row is None:
        row = BcpConfigVersion(
            code="V1",
            name="BCP template ver.23 baseline",
            status="active",
            slot="active",
            revision=1,
            payload=default_payload(),
            published_at=now_utc(),
        )
        db.session.add(row)
        db.session.flush()
    return row


def load(version_id: int | None = None) -> BcpConfiguration:
    """The configuration a BCP uses: its own version, else the active one, else the baseline."""
    row = db.session.get(BcpConfigVersion, version_id) if version_id else active_version()
    if row is None:
        return BcpConfiguration(default_payload())
    return BcpConfiguration(row.payload, row.id, row.code)


def get(code: str, *, lock: bool = False) -> BcpConfigVersion:
    query = db.select(BcpConfigVersion).where(BcpConfigVersion.code == code)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.session.scalar(query)
    if row is None:
        raise NotFound()
    return row


def _published() -> list[BcpConfigVersion]:
    return list(
        db.session.scalars(
            db.select(BcpConfigVersion)
            .where(BcpConfigVersion.status.in_(("active", "retired")))
            .order_by(BcpConfigVersion.id)
        ).all()
    )


def locked_codes() -> dict:
    """The codes a published version used: the editor can't remove or rename them (BCPs store
    them). Anything added in the draft and not published yet stays free to change."""
    levels: set = set()
    conditions: set = set()
    columns: dict = {}
    for version in _published():
        levels |= {x["code"] for x in version.payload["lod"]["levels"]}
        for condition in version.payload["workaround"]["conditions"]:
            conditions.add(condition["code"])
            columns.setdefault(condition["code"], set()).update(
                c["code"] for c in condition["columns"]
            )
    return {
        "levels": sorted(levels),
        "conditions": sorted(conditions),
        "columns": {code: sorted(values) for code, values in columns.items()},
        "scenarios": sorted(scenario_master.published_codes()),
    }


def problems(row: BcpConfigVersion) -> list[str]:
    """What stops a draft from being published, beyond its schema: categories BIA doesn't have,
    and codes a published version used (BCPs store them) that the draft dropped."""
    if row.status != "draft":
        return []
    found = _category_problems(row.payload["scope"])
    published = _published()
    levels = {x["code"] for x in row.payload["lod"]["levels"]}
    conditions = {c["code"]: c for c in row.payload["workaround"]["conditions"]}
    seen: set[tuple[str, str]] = set()
    lost_levels, lost_conditions, lost_columns = [], [], []
    for version in published:
        for level in version.payload["lod"]["levels"]:
            if level["code"] not in levels and ("level", level["code"]) not in seen:
                seen.add(("level", level["code"]))
                lost_levels.append(
                    f"Level of disruption: level {level['code']} was published in"
                    f" {version.code} and can't be removed."
                )
        for condition in version.payload["workaround"]["conditions"]:
            code = condition["code"]
            current = conditions.get(code)
            if current is None:
                if ("condition", code) not in seen:
                    seen.add(("condition", code))
                    lost_conditions.append(
                        f"Workaround conditions: condition {code} was published in"
                        f" {version.code} and can't be removed. Make it inactive instead."
                    )
                continue
            columns = {c["code"] for c in current["columns"]}
            for column in condition["columns"]:
                key = ("column", f"{code}.{column['code']}")
                if column["code"] not in columns and key not in seen:
                    seen.add(key)
                    lost_columns.append(
                        f"Workaround conditions: column {code}.{column['code']} was published in"
                        f" {version.code} and can't be removed. Make it inactive instead."
                    )
    return [
        *found,
        *lost_levels,
        *lost_conditions,
        *lost_columns,
        *_scenario_problems(row.payload),
        *_signer_problems(row.payload),
    ]


def _signer_problems(payload: dict) -> list[str]:
    """Each fixed step needs an active user (D71), holding the step's BCM role if it has one."""
    found = []
    for step in payload["approval_steps"]:
        if step["signer_mode"] != "fixed":
            continue
        if not step.get("user_id"):
            found.append(f"Approval template: pick the user who signs {step['title']}.")
        elif problem := signers.user_problem(step["user_id"], step):
            found.append(f"Approval template: {step['title']} {problem}.")
    return found


def signer_profiles(payload: dict) -> dict:
    """The users the fixed steps name, for the editor's pickers."""
    ids = {step.get("user_id") for step in payload["approval_steps"] if step.get("user_id")}
    profiles = {}
    for user_id in ids:
        user = db.session.get(User, user_id)
        if user is not None:
            profiles[str(user.id)] = {
                "id": user.id,
                "display_name": user.display_name or user.email,
                "email": user.email,
                "job_title": user.job_title,
                "department": user.department,
            }
    return profiles


def _scenario_problems(payload: dict) -> list[str]:
    conditions = payload["workaround"]["conditions"]
    codes = {c["code"] for c in conditions}
    scenarios = payload.get("scenarios") or []
    found = [
        f"Workaround conditions: condition {c['code']} has no active scenario. Add one in"
        " Master data › BCP scenario and procedure."
        for c in conditions
        if c["active"]
        and not any(s["active"] and s["condition_code"] == c["code"] for s in scenarios)
    ]
    found += [
        f"Workaround conditions: scenario {s['code']} uses condition {s['condition_code']},"
        " which this version doesn't have."
        for s in scenarios
        if s["condition_code"] not in codes
    ]
    return found


def _category_problems(scope: dict) -> list[str]:
    """Every category the scope names must be a BIA category (the active BIA configuration's
    Expected MTD categories, which Master MTD keeps)."""
    bia = sorted(
        {row["category"] for row in bianca_config.load().payload["expected_mtd"] if row["category"]}
    )
    named = [
        *(row["category"] for row in scope["chapter_categories"]),
        *scope["required_categories"],
        *scope["workaround_categories"],
    ]
    return [
        f"Scope and triggers: {category} is not a BIA category ({', '.join(bia)})."
        for category in dict.fromkeys(named)
        if category not in bia
    ]


def _name(user_id: int | None) -> str | None:
    user = db.session.get(User, user_id) if user_id else None
    return (user.display_name or user.email) if user else None


def _iso(value) -> str | None:
    return value.isoformat() + "Z" if value else None


def _usage() -> dict[int, int]:
    """How many BCPs each configuration version holds (`config_version_id`), every status
    included, as the BIA configuration counts its assessments."""
    rows = db.session.execute(
        db.select(BcpPlan.config_version_id, db.func.count(BcpPlan.id))
        .where(BcpPlan.config_version_id.is_not(None))
        .group_by(BcpPlan.config_version_id)
    )
    return {version_id: count for version_id, count in rows}


def meta(row: BcpConfigVersion, used_by: int | None = None) -> dict:
    """A version's list row; `used_by` is passed when the caller counted every version at once."""
    if used_by is None:
        used_by = _usage().get(row.id, 0)
    base = db.session.get(BcpConfigVersion, row.based_on_id) if row.based_on_id else None
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "notes": row.notes,
        "status": row.status,
        "revision": row.revision,
        "based_on": base.code if base else None,
        "created_by": _name(row.created_by_id),
        "created_at": _iso(row.created_at),
        "requested_by": _name(row.requested_by_id),
        "requested_by_id": row.requested_by_id,
        "requested_at": _iso(row.requested_at),
        "published_by": _name(row.published_by_id),
        "published_at": _iso(row.published_at),
        # BCPs made on this version or moved to it (K4: this was a fixed 0).
        "used_by": used_by,
    }


def versions_view(actor: User) -> dict:
    rows = db.session.scalars(db.select(BcpConfigVersion).order_by(BcpConfigVersion.id.desc()))
    usage = _usage()
    items = [meta(row, usage.get(row.id, 0)) for row in rows]
    can_manage = "bcp.config.manage" in rbac.permission_codes(actor)
    return {
        "items": items,
        "can_start_draft": can_manage and not any(i["status"] == "draft" for i in items),
    }


def view(row: BcpConfigVersion, actor: User) -> dict:
    base = db.session.get(BcpConfigVersion, row.based_on_id) if row.based_on_id else None
    found = problems(row)
    held = set(rbac.permission_codes(actor))
    draft = row.status == "draft"
    manage = draft and "bcp.config.manage" in held
    requested = row.requested_by_id is not None
    return {
        **meta(row),
        "payload": row.payload,
        "problems": found,
        "signers": signer_profiles(row.payload),
        "locked": locked_codes(),
        "can": {
            "edit": manage,
            "request_publish": manage and not requested and not found,
            "withdraw_request": manage and requested,
            "publish": draft
            and requested
            and "bcp.config.publish" in held
            and row.requested_by_id != actor.id
            and not found,
            "discard": manage and not requested,
        },
        "changes": parameter_changes(base.payload, row.payload, base.code, row.code)
        if base
        else [],
    }


def editable(code: str, revision: int) -> BcpConfigVersion:
    row = get(code, lock=True)
    if row.status != "draft":
        raise Conflict("Only a draft configuration can be changed.")
    if row.revision != revision:
        raise Conflict("This configuration changed. Reload it before continuing.")
    return row


def start(actor: User) -> BcpConfigVersion:
    base = active_version(lock=True) or seed()
    if db.session.scalar(
        db.select(BcpConfigVersion.id).where(BcpConfigVersion.slot == "draft").with_for_update()
    ):
        raise Conflict("A draft already exists.")
    # Codes follow the active code; a discarded draft's code is not reused.
    number = int(base.code.removeprefix("V")) + 1
    while db.session.scalar(
        db.select(BcpConfigVersion.id).where(BcpConfigVersion.code == f"V{number}")
    ):
        number += 1
    row = BcpConfigVersion(
        code=f"V{number}",
        name=f"BCP configuration V{number}",
        status="draft",
        slot="draft",
        revision=1,
        # The scenarios come from Master data > BCP scenario and procedure, not the base.
        payload=scenario_master.apply(deepcopy(base.payload)),
        based_on_id=base.id,
        created_by_id=actor.id,
    )
    db.session.add(row)
    db.session.flush()
    audit.record("admin.bcp_config.created", actor, target=row, detail={"code": row.code})
    db.session.commit()
    return row


def _saved(row: BcpConfigVersion, actor: User, detail: dict) -> BcpConfigVersion:
    # Any edit withdraws a pending publication request.
    row.requested_by_id, row.requested_at = None, None
    row.revision += 1
    audit.record("admin.bcp_config.updated", actor, target=row, detail=detail)
    db.session.commit()
    return row


def update_meta(code: str, data, actor: User) -> BcpConfigVersion:
    row = editable(code, data.revision)
    row.name, row.notes = data.name, data.notes
    row.payload = scenario_master.apply(row.payload)
    return _saved(row, actor, {"code": row.code, "part": "meta"})


def update_part(code: str, part: str, data, actor: User) -> BcpConfigVersion:
    value = validate_part(part, data.value)
    row = editable(code, data.revision)
    row.payload = scenario_master.apply({**row.payload, part: value})
    return _saved(row, actor, {"code": row.code, "part": part})


def action(code: str, revision: int, operation: str, actor: User) -> BcpConfigVersion | None:
    # Always lock the active row first, to serialize against start() and another publish.
    current = active_version(lock=True)
    row = editable(code, revision)
    if operation in {"request", "publish"}:
        # Submitted and published with the master's scenarios of that moment.
        row.payload = scenario_master.apply(row.payload)
    if operation in {"request", "publish"} and (found := problems(row)):
        raise ValidationFailed({"problems": " ".join(found)})
    if operation == "request":
        if row.requested_by_id:
            raise Conflict("Publish is already requested.")
        row.requested_by_id, row.requested_at = actor.id, now_utc()
    elif operation == "withdraw":
        if not row.requested_by_id:
            raise Conflict("No publication is pending.")
        row.requested_by_id, row.requested_at = None, None
    elif operation == "publish":
        if not row.requested_by_id:
            raise Conflict("Request publication first.")
        if row.requested_by_id == actor.id:
            raise Forbidden("A different person must approve this publication.")
        if current:
            current.status, current.slot = "retired", None
            db.session.flush()
        row.status, row.slot = "active", "active"
        row.published_by_id, row.published_at = actor.id, now_utc()
    elif operation == "discard":
        if row.requested_by_id:
            raise Conflict("Withdraw the publication request before discarding.")
        audit.record("admin.bcp_config.discarded", actor, target=row, detail={"code": row.code})
        db.session.delete(row)
        db.session.commit()
        return None
    else:
        raise NotFound()
    row.revision += 1
    audit.record(f"admin.bcp_config.{operation}", actor, target=row, detail={"code": row.code})
    db.session.commit()
    return row
