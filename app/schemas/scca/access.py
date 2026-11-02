"""SCCA configuration > Access scope rules."""

from datetime import date

from pydantic import Field

from ..common import Schema, text


class AccessRuleIn(Schema):
    name: text(120) = Field(min_length=1)
    levels: list[text(16)] = Field(default_factory=list, max_length=20)
    directorates: list[text(255)] = Field(default_factory=list, max_length=50)
    reasons: list[text(32)] = Field(min_length=1, max_length=10)
    categories: list[text(32)] = Field(default_factory=list, max_length=10)
    renewal_statuses: list[text(16)] = Field(default_factory=list, max_length=4)
    can_generate: bool = False
    contributor_levels: list[text(16)] = Field(default_factory=lambda: ["D-2"], max_length=20)
    user_ids: list[int] = Field(default_factory=list, max_length=100)
    valid_from: date | None = None
    valid_until: date | None = None
    is_active: bool = True
