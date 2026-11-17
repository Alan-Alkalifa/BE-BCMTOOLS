"""BIANCA master MTD (bianca_mtds): the MTD choices of the BIA, kept by BCM in Administration >
Master data > Master MTD.

- Part 2a's Expected MTD offers the active choices `for_it`; its category is the choice's.
- Part 2b's upstream / downstream MTD offers the active choices `for_non_it` (with NA and SLA).
- The calculator reads the hours of a choice from here (calculator.set_mtd_source), so DAAT and
  the MTD comparisons follow the master.
A BIA keeps the chosen name; a choice made inactive stays readable on the BIAs that have it.
"""

from __future__ import annotations

import re
from decimal import Decimal

from flask import g, has_app_context

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaMtd, User
from ...models.bianca import constants as c
from ..admin import audit
from . import calculator as calc

KINDS = {"it": BiancaMtd.for_it, "non_it": BiancaMtd.for_non_it}


def _code(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", name).lower()[:32]


def defaults() -> list[dict]:
    """The workbook's MTD lists (MST_MTD Time, BIA Category) as master rows."""
    rows = [
        {
            "name": name,
            "category": category,
            "hours": Decimal(str(calc.parse_mtd(name))),
            "for_it": True,
            "for_non_it": True,
        }
        for name, category in c.BF_CATEGORY_BY_MTD.items()
    ]
    rows.sort(key=lambda row: row["hours"])
    rows += [
        {"name": "NA", "category": None, "hours": None, "for_it": False, "for_non_it": True,
         "description": "No upstream / downstream, or it has no MTD."},
        {"name": "SLA", "category": None, "hours": None, "for_it": False, "for_non_it": True,
         "description": "Bound by the SLA in the agreement (Part 2b)."},
    ]  # fmt: skip
    for order, row in enumerate(rows, 1):
        row.setdefault("description", None)
        row.update(code=_code(row["name"]), sort_order=order, is_active=True)
    return rows


def seed_defaults() -> int:
    """Fill an empty master with the workbook's lists; returns how many rows were added."""
    if db.session.scalar(db.select(BiancaMtd.id).limit(1)) is not None:
        return 0
    rows = defaults()
    db.session.add_all(BiancaMtd(**row) for row in rows)
    db.session.flush()
    _forget()
    return len(rows)


# --- reading -------------------------------------------------------------------------------


def _forget() -> None:
    if has_app_context():
        g.pop("bianca_mtd_table", None)


def table() -> dict[str, BiancaMtd]:
    """Every choice by name (active or not), read once per request."""
    if not has_app_context():
        return {}
    if "bianca_mtd_table" not in g:
        rows = db.session.scalars(db.select(BiancaMtd)).all()
        g.bianca_mtd_table = {row.name: row for row in rows}
    return g.bianca_mtd_table


def options(kind: str, active_only: bool = True) -> list[BiancaMtd]:
    query = db.select(BiancaMtd).where(KINDS[kind].is_(True))
    if active_only:
        query = query.where(BiancaMtd.is_active.is_(True))
    return list(db.session.scalars(query.order_by(BiancaMtd.sort_order, BiancaMtd.id)))


def names(kind: str) -> list[str]:
    return [row.name for row in options(kind)]


def allowed(name: str | None, kind: str, current: str | None = None) -> bool:
    """An active choice for `kind`, or the value the BIA already has (kept when a choice is
    made inactive later)."""
    if name is None or name == current:
        return True
    row = table().get(name)
    return row is not None and row.is_active and bool(getattr(row, f"for_{kind}"))


def mtd_dict(row: BiancaMtd) -> dict:
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "category": row.category,
        "hours": float(row.hours) if row.hours is not None else None,
        "for_it": row.for_it,
        "for_non_it": row.for_non_it,
        "description": row.description,
        "sort_order": row.sort_order,
        "is_active": row.is_active,
        "updated_at": row.updated_at.isoformat() + "Z" if row.updated_at else None,
        "updated_by": row.updated_by.name if row.updated_by else None,
    }


def _source(name: str) -> tuple[float | None, str | None] | None:
    row = table().get(name)
    if row is None:
        return None
    return (float(row.hours) if row.hours is not None else None, row.category)


calc.set_mtd_source(_source)


# --- changing ------------------------------------------------------------------------------


def save(row: BiancaMtd | None, data, user: User) -> BiancaMtd:
    """Add (row None) or change a choice. `data` is schemas.bianca.mtd.MtdIn."""
    name = data.name.strip()
    code = (data.code or "").strip() or _code(name)
    errors: dict[str, str] = {}
    for field, value in (("name", name), ("code", code)):
        clash = db.session.scalar(
            db.select(BiancaMtd.id).where(
                getattr(BiancaMtd, field) == value, BiancaMtd.id != (row.id if row else 0)
            )
        )
        if clash is not None:
            errors[field] = f"Another MTD already has this {field}."
    if data.category is not None and data.hours is None:
        errors["hours"] = "An MTD with a category needs its length in hours."
    if not (data.for_it or data.for_non_it):
        errors["for_it"] = "Offer it for IT (Part 2a), non-IT (Part 2b) or both."
    if data.for_it and data.category is None:
        errors["category"] = "An Expected MTD (IT) needs a Business Function Category."
    if errors:
        raise ValidationFailed(errors)
    new = row is None
    if row is None:
        row = BiancaMtd(created_by_id=user.id)
        db.session.add(row)
    row.name, row.code = name, code
    row.category = data.category
    row.hours = Decimal(str(data.hours)) if data.hours is not None else None
    row.for_it, row.for_non_it = data.for_it, data.for_non_it
    row.description = (data.description or "").strip() or None
    row.sort_order = data.sort_order
    row.is_active = data.is_active
    row.updated_by_id = user.id
    db.session.flush()
    audit.record(
        "master.mtd.created" if new else "master.mtd.updated",
        user,
        target=row,
        detail={"code": row.code, "name": row.name, "active": row.is_active},
    )
    _forget()
    return row
