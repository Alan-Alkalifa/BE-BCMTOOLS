"""Administration > Menus."""

from typing import Annotated

from pydantic import StringConstraints

from ..common import Schema, text
from .roles import Code


class MenuIn(Schema):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    code: Code | None = None
    icon: text(64) | None = None
    route: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=255, pattern=r"^/")]
        | None
    ) = None
    parent_id: int | None = None
    sort_order: int = 0
    permission: str | None = None
    is_active: bool = True


class MenuOrderItem(Schema):
    id: int
    parent_id: int | None = None
    sort_order: int


class MenuOrderIn(Schema):
    items: list[MenuOrderItem]
