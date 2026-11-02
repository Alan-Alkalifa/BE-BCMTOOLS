"""RA configuration > Access scope rules, as SCCA's."""

from datetime import date

from pydantic import Field

from .types import Schema, text


class AccessRuleIn(Schema):
    name: text(120) = Field(min_length=1)
    levels: list[text(16)] = Field(default_factory=list, max_length=20)
    directorates: list[text(255)] = Field(default_factory=list, max_length=50)
    kinds: list[text(16)] = Field(default_factory=list, max_length=2)
    reasons: list[text(32)] = Field(min_length=1, max_length=2)
    renewal_statuses: list[text(16)] = Field(default_factory=list, max_length=4)
    can_generate: bool = False
    user_ids: list[int] = Field(default_factory=list, max_length=100)
    valid_from: date | None = None
    valid_until: date | None = None
    is_active: bool = True


class GenerateIn(Schema):
    """Monitoring > Renewals > Generate annual review: the last final RAs to renew."""

    assessment_ids: list[int] = Field(min_length=1, max_length=100)
