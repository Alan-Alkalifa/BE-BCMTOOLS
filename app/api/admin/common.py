"""Helpers shared by the Administration endpoints."""

from __future__ import annotations

import re

from flask import request

from ...extensions import db


def _body(schema):
    return schema.model_validate(request.get_json(silent=True) or {})


def _iso(value):
    return value.isoformat() + "Z" if value else None


def _page(query, default: int = 25):
    page = db.paginate(
        query,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", default, type=int),
        max_per_page=100,
        error_out=False,
    )
    return page, {
        "page": page.page,
        "per_page": page.per_page,
        "total": page.total,
        "pages": page.pages,
    }


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:60] or "role"
