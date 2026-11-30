"""Master data > Master MTD: the MTD choices of the BIA, edited live like the other masters.

The master has no draft. A BIA configuration version takes a copy of it (`apply`) when the
version is drafted, saved, submitted and published, so:
- a change here reaches new BIAs once the next BIA configuration version is published;
- a published version, and every BIA that uses it, keep the MTD choices they were made with.

Saving the master also refreshes the open draft (if any), so its Changes tab shows the change.
The draft keeps its revision: whoever edits the draft is not interrupted, and the next save of
the draft copies the master again anyway.

The master is filled from the active BIA configuration the first time it is read, so moving
the MTD choices here changed nothing for users.
"""

import re
from copy import deepcopy

from pydantic import Field, model_validator

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaConfigVersion, BiancaMtd, User
from ...schemas.bianca.config import MtdOption
from ...schemas.common import Name, Schema, text
from ..admin import audit
from .defaults import default_payload
from .reference import supplementary_payload

SUGGESTED, OPTION = "suggested", "option"
DURATION = re.compile(r"[1-9]\d*(?:\.\d+)? (?:hour|day|week)s?")
NO_DURATION = ("NA", "SLA")
# The limits of the BIA configuration (schemas/bianca/config.py).
MAX_SUGGESTED, MAX_OPTIONS = 64, 66


class SuggestedIn(Schema):
    value: text(16) = Field(min_length=1)
    label: Name = Field(min_length=1)
    description: Name | None = None
    active: bool = True


class SuggestedList(Schema):
    items: list[SuggestedIn] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def valid(self):
        values = [row.value for row in self.items]
        if len(set(values)) != len(values):
            raise ValueError("Each Suggested MTD needs its own duration.")
        for value in values:
            if not DURATION.fullmatch(value):
                raise ValueError(f"Use a positive duration such as '4 hours': {value}.")
        active = sum(row.active for row in self.items)
        if not 1 <= active <= MAX_SUGGESTED:
            raise ValueError(f"Keep between 1 and {MAX_SUGGESTED} Suggested MTD active.")
        return self


class OptionList(Schema):
    items: list[MtdOption] = Field(min_length=1, max_length=MAX_OPTIONS)

    @model_validator(mode="after")
    def valid(self):
        rows = self.items
        if len({row.code.casefold() for row in rows}) != len(rows):
            raise ValueError("MTD codes must be unique.")
        if len({row.value for row in rows}) != len(rows):
            raise ValueError("Each MTD needs its own workbook value.")
        for row in rows:
            if row.value in NO_DURATION:
                if row.category is not None or row.use_it:
                    raise ValueError(f"{row.value} has no category and is non-IT only.")
            elif not DURATION.fullmatch(row.value):
                raise ValueError(f"Use a positive MTD duration such as '4 hours': {row.value}.")
            elif row.use_it and row.category is None:
                raise ValueError(f"Choose a business function category for {row.value}.")
            if not row.use_it and not row.use_non_it:
                raise ValueError(f"Use {row.value} for MTD IT, MTD Non IT or both.")
        if not any(row.active and row.use_it for row in rows):
            raise ValueError("Keep at least one active MTD for IT (Expected MTD).")
        if not any(row.active and row.use_non_it for row in rows):
            raise ValueError("Keep at least one active MTD for non-IT (dependency MTD).")
        return self


def _view(row: BiancaMtd) -> dict:
    if row.kind == SUGGESTED:
        return {
            "value": row.value,
            "label": row.label,
            "description": row.description,
            "active": row.is_active,
        }
    return {
        "code": row.code,
        "value": row.value,
        "label": row.label,
        "description": row.description,
        "category": row.category,
        "use_it": row.use_it,
        "use_non_it": row.use_non_it,
        "active": row.is_active,
    }


def _rows(kind: str) -> list[BiancaMtd]:
    return list(
        db.session.scalars(
            db.select(BiancaMtd)
            .where(BiancaMtd.kind == kind)
            .order_by(BiancaMtd.sort_order, BiancaMtd.id)
        )
    )


def options_of(payload: dict) -> list[dict]:
    """The Expected / dependency MTD choices of a configuration payload. Versions saved before
    the unified list (mtd_options) have two lists; they are merged the way the BIA
    configuration screen showed them."""
    from .config import list_items  # config imports this module

    payload = supplementary_payload(payload)
    if payload["mtd_options"] is not None:
        return deepcopy(payload["mtd_options"])
    expected = {row["value"]: row["category"] for row in payload["expected_mtd"]}
    dependency = {row["code"]: row for row in list_items(payload)["dependency_mtd"]}
    rows = []
    for value in dict.fromkeys([*expected, *dependency]):
        item = dependency.get(value)
        rows.append(
            {
                "code": value.replace(" ", ""),
                "value": value,
                "label": item["label"] if item else value,
                "description": item["text"] if item else None,
                "category": expected.get(value),
                "use_it": value in expected,
                "use_non_it": item is not None,
                "active": value in expected or bool(item and item["active"]),
            }
        )
    return rows


def _seed() -> None:
    """Fill an empty master from the active BIA configuration (the workbook when none)."""
    from .config import active_version, list_items

    if db.session.scalar(db.select(BiancaMtd.id).limit(1)) is not None:
        return
    # The active row's lock serializes two first reads.
    version = active_version(lock=True)
    if db.session.scalar(db.select(BiancaMtd.id).limit(1)) is not None:
        return
    payload = supplementary_payload(version.payload if version else default_payload())
    for order, item in enumerate(list_items(payload)["suggested_mtd"]):
        db.session.add(
            BiancaMtd(
                kind=SUGGESTED,
                sort_order=order,
                value=item["code"],
                label=item["label"],
                description=item["text"],
                is_active=item["active"],
            )
        )
    for order, row in enumerate(options_of(payload)):
        db.session.add(_option_row(row, order))
    db.session.flush()


def _option_row(row: dict, order: int, actor: User | None = None) -> BiancaMtd:
    return BiancaMtd(
        kind=OPTION,
        sort_order=order,
        code=row["code"],
        value=row["value"],
        label=row["label"],
        description=row.get("description"),
        category=row.get("category"),
        use_it=row.get("use_it", True),
        use_non_it=row.get("use_non_it", True),
        is_active=row.get("active", True),
        updated_by_id=actor.id if actor else None,
    )


def current() -> dict:
    """The master: {'suggested': [...], 'options': [...]}, each in its order."""
    _seed()
    return {
        "suggested": [_view(row) for row in _rows(SUGGESTED)],
        "options": [_view(row) for row in _rows(OPTION)],
    }


def apply(payload: dict) -> dict:
    """`payload` with the master's MTD choices: what a BIA configuration version stores."""
    from .config import list_items

    master = current()
    result = supplementary_payload(payload)
    result["suggested_mtd"] = [row["value"] for row in master["suggested"] if row["active"]]
    # A version from before the unified list keeps its own form while the choices are the
    # same, so its next draft shows no change it did not make.
    if result["mtd_options"] is not None or options_of(result) != master["options"]:
        result["mtd_options"] = master["options"]
    result["expected_mtd"] = [
        {"value": row["value"], "category": row["category"]}
        for row in master["options"]
        if row["active"] and row["use_it"]
    ]
    result["dependency_mtd"] = [
        row["value"] for row in master["options"] if row["active"] and row["use_non_it"]
    ]
    items = list_items(result)
    items["suggested_mtd"] = [
        {
            "code": row["value"],
            "label": row["label"],
            "text": row["description"],
            "active": row["active"],
        }
        for row in master["suggested"]
    ]
    result["list_items"] = items
    return result


def rule_users() -> dict[str, str]:
    """Suggested MTD the Suggested MTD rule maps to -> the version whose rule does it: the draft
    when there is one, else the active version (which the next draft starts from)."""
    from .config import active_version

    version = (
        db.session.scalar(db.select(BiancaConfigVersion).where(BiancaConfigVersion.slot == "draft"))
        or active_version()
    )
    if version is None:
        return {}
    payload = supplementary_payload(version.payload)
    used = [*payload["suggested_mtd_by_period"].values(), payload["suggested_mtd_fallback"]]
    return {value: version.code for value in used if value}


def save_suggested(data: SuggestedList, actor: User) -> dict:
    before = current()
    active = {row.value for row in data.items if row.active}
    for value, code in rule_users().items():
        if value not in active:
            raise ValidationFailed(
                {
                    "items": f"{value} is used by the Suggested MTD rule of BIA configuration "
                    f"{code}. Change that rule in a draft BIA configuration first."
                }
            )
    _replace(
        SUGGESTED,
        [
            BiancaMtd(
                kind=SUGGESTED,
                sort_order=order,
                value=row.value,
                label=row.label,
                description=row.description,
                is_active=row.active,
                updated_by_id=actor.id,
            )
            for order, row in enumerate(data.items)
        ],
    )
    return _saved("suggested", before, actor)


def save_options(data: OptionList, actor: User) -> dict:
    before = current()
    _replace(
        OPTION,
        [_option_row(row.model_dump(), order, actor) for order, row in enumerate(data.items)],
    )
    return _saved("options", before, actor)


def _replace(kind: str, rows: list[BiancaMtd]) -> None:
    db.session.execute(db.delete(BiancaMtd).where(BiancaMtd.kind == kind))
    db.session.flush()
    db.session.add_all(rows)
    db.session.flush()


def _saved(part: str, before: dict, actor: User) -> dict:
    after = current()
    draft = db.session.scalar(
        db.select(BiancaConfigVersion).where(BiancaConfigVersion.slot == "draft").with_for_update()
    )
    if draft is not None:
        draft.payload = apply(draft.payload)
    audit.record(
        "masterdata.mtd.updated",
        actor,
        detail={"part": part, "before": before[part], "after": after[part]},
    )
    db.session.commit()
    return after
