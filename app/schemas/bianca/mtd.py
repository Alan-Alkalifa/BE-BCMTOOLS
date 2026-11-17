"""Master MTD: a choice of the BIA's MTD lists (Administration > Master data > Master MTD)."""

from typing import Literal

from pydantic import Field

from ...models.bianca import constants as c
from ..common import Schema, text


class MtdIn(Schema):
    name: text(64)
    # Left out: made from the name ("2 days" -> "2days").
    code: text(32) | None = None
    category: Literal[c.BF_CATEGORIES] | None = None
    hours: float | None = Field(default=None, ge=0, le=100_000)
    # Offered in Part 2a (Expected MTD of a function) and / or Part 2b (upstream / downstream).
    for_it: bool = True
    for_non_it: bool = True
    description: text(2_000) | None = None
    sort_order: int = Field(default=0, ge=0, le=10_000)
    is_active: bool = True
