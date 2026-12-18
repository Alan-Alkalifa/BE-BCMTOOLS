"""Typed, bounded BIA configuration; no executable formulas from user input."""

import math
import re
from typing import Annotated, Literal, get_args

from pydantic import Field, StringConstraints, TypeAdapter, model_validator

from ...models.bianca import constants as c
from ...models.bianca.bcm_role import BcmRole
from ...services.bianca.reference import item_identity, supplementary_payload
from ..common import Name, Schema, text

Code = text(64)
ListKey = Literal[
    "periods",
    "suggested_mtd",
    "dependency_mtd",
    "percentages",
    "upstream_capacity",
    "yes_no",
    "system_usage",
    "alt_site_strategies",
    "frequencies",
    "generic_values",
    "downstream_capacity",
    "expected_support_capacity",
]
LIST_KEYS = get_args(ListKey)
FIXED_LIST_KEYS = ("yes_no", "system_usage")
WindowReasonKey = Literal["new_group", "annual_review"]
WindowAvailabilityKey = Literal["all_year", "windows"]


def _default_window_reasons() -> dict[WindowReasonKey, WindowAvailabilityKey]:
    return {"new_group": "all_year", "annual_review": "all_year"}


class ListItem(Schema):
    code: Name = Field(min_length=1)
    label: Name = Field(min_length=1)
    text: Name | None = None
    active: bool = True
    id: Name | None = None
    value: Name | None = None
    data_type: Literal["string"] = "string"


ListItems = dict[ListKey, Annotated[list[ListItem], Field(max_length=256)]]


class GradeIn(Schema):
    code: Code
    label: Name
    min_level: int | None = Field(default=None, ge=1, le=99)
    max_level: int | None = Field(default=None, ge=1, le=99)
    active: bool = True
    requires_note: bool = False


class MtdCategoryIn(Schema):
    value: text(16)
    category: Literal["Business Critical", "Important", "Others"]


class MtdOption(Schema):
    code: Code = Field(min_length=1)
    value: text(16) = Field(min_length=1)
    label: Name = Field(min_length=1)
    description: text(2000) | None = None
    category: Literal["Business Critical", "Important", "Others"] | None = None
    use_it: bool = True
    use_non_it: bool = True
    active: bool = True


MtdOptions = Annotated[list[MtdOption], Field(max_length=66)]
_mtd_options = TypeAdapter(MtdOptions)


class StepIn(Schema):
    code: text(40) = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$")
    title: Name
    required: bool = True
    signer_mode: Literal["creator", "chosen", "default", "fixed"]
    bcm_role: BcmRole | None = None
    user_id: int | None = Field(default=None, gt=0)


StepCode = Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]


class SharedBiaApprovalConfig(Schema):
    require_approval: bool = True
    origin_steps: list[StepCode] = Field(default_factory=list, max_length=20)
    target_steps: list[StepCode] = Field(
        default_factory=lambda: ["group_head", "bcm_head"], max_length=20
    )


class FinancialBand(Schema):
    code: Code
    label: Name
    description: text(2000)
    # Optional numeric bounds (as BIANCA's Risk Matrix Potential Cumulative): a loss belongs to
    # the band between `min_idr` and `max_idr`. Very High has no maximum (every loss above it) and
    # its minimum is the financial loss alert.
    min_idr: float | None = Field(default=None, ge=0, le=1e15, allow_inf_nan=False)
    max_idr: float | None = Field(default=None, ge=0, le=1e15, allow_inf_nan=False)


class ImpactScore(Schema):
    score: int = Field(ge=1, le=3)
    regulatory: text(2000)
    customer: text(2000)


TemplateCode = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
TemplateSubject = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
TemplateBody = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


class EmailTemplateEntryIn(Schema):
    subject: TemplateSubject
    heading: TemplateSubject | None = None
    body: TemplateBody
    fields: list[str] = Field(default_factory=list)


class ConfigPayload(Schema):
    @model_validator(mode="before")
    @classmethod
    def legacy_reference_defaults(cls, value):
        if not isinstance(value, dict):
            return value
        data = supplementary_payload(value)
        if data.get("mtd_options") is not None:
            options = _mtd_options.validate_python(data["mtd_options"])
            data["expected_mtd"] = [
                {"value": option.value, "category": option.category}
                for option in options
                if option.active and option.use_it
            ]
            data["dependency_mtd"] = [
                option.value for option in options if option.active and option.use_non_it
            ]
        return data

    periods: list[Name] = Field(min_length=1, max_length=24)
    suggested_mtd: list[text(16)] = Field(min_length=1, max_length=64)
    expected_mtd: list[MtdCategoryIn] = Field(min_length=1, max_length=64)
    dependency_mtd: list[text(16)] = Field(min_length=1, max_length=66)
    mtd_options: MtdOptions | None = None
    suggested_mtd_by_period: dict[Name, text(16)] = Field(default_factory=dict, max_length=24)
    suggested_mtd_fallback: text(16) | None = None
    office_location_labels: dict[Literal["work_from_home", "hyspace"], Name]
    percentages: list[text(8)] = Field(min_length=1, max_length=101)
    upstream_capacity: list[text(8)] = Field(min_length=1, max_length=103)
    generic_values: list[text(8)] = Field(min_length=1, max_length=103)
    downstream_capacity: list[text(8)] = Field(min_length=1, max_length=103)
    expected_support_capacity: list[text(8)] = Field(min_length=1, max_length=103)
    financial_bands: list[FinancialBand] = Field(min_length=5, max_length=5)
    impact_matrix: list[ImpactScore] = Field(min_length=3, max_length=3)
    yes_no: list[str]
    system_usage: list[text(32)] = Field(min_length=1, max_length=3)
    alternate_site_by_category: dict[
        Literal["Business Critical", "Important", "Others"], list[text(128)]
    ]
    alt_site_strategies: list[text(128)] = Field(min_length=1, max_length=50)
    frequencies: list[text(64)] = Field(min_length=1, max_length=64)
    scores: list[int] = Field(min_length=1, max_length=3)
    loss_alert_idr: float = Field(ge=0, le=1e15, allow_inf_nan=False)
    score_alert: int = Field(ge=1, le=3)
    hours_per_day: float = Field(gt=0, le=24, allow_inf_nan=False)
    days_per_week: float = Field(gt=0, le=7, allow_inf_nan=False)
    max_functions: int = Field(ge=1, le=30)
    it_slots: int = Field(ge=1, le=4)
    dependency_slots: int = Field(ge=1, le=4)
    # How long a final BIA stays valid before it is due for review (renewal), in months.
    review_period_months: int = Field(default=12, ge=1, le=60)
    window_reasons: dict[WindowReasonKey, WindowAvailabilityKey] = Field(
        default_factory=_default_window_reasons
    )
    staff_grades: list[GradeIn] = Field(min_length=1, max_length=50)
    signoff_steps: list[StepIn] = Field(min_length=2, max_length=20)
    shared_bia_approval: SharedBiaApprovalConfig = Field(default_factory=SharedBiaApprovalConfig)
    guides: dict[Code, text(20_000)] = Field(max_length=256)
    email_templates: dict[TemplateCode, EmailTemplateEntryIn] | None = None

    @model_validator(mode="after")
    def valid_relationships(self):
        labels = self.office_location_labels
        if (
            set(labels) != {"work_from_home", "hyspace"}
            or len({value.casefold() for value in labels.values()}) != 2
            or any(not value or ":" in value for value in labels.values())
            or labels["work_from_home"].casefold() == "hyspace"
            or labels["hyspace"].casefold() == "work from home"
        ):
            raise ValueError("Use distinct labels for Work From Home and Hyspace, without colons.")
        if self.mtd_options is not None:
            if len({row.code.casefold() for row in self.mtd_options}) != len(self.mtd_options):
                raise ValueError("MTD option codes must be unique.")
            if len({row.value for row in self.mtd_options}) != len(self.mtd_options):
                raise ValueError("MTD workbook values must be unique.")
            for option in self.mtd_options:
                if option.value in {"NA", "SLA"}:
                    if option.category is not None or option.use_it:
                        raise ValueError("NA and SLA cannot be used as categorized IT durations.")
                elif not re.fullmatch(r"[1-9]\d*(?:\.\d+)? (?:hour|day|week)s?", option.value):
                    raise ValueError(
                        f"Use a positive MTD duration such as '4 hours': {option.value}."
                    )
                elif option.use_it and option.category is None:
                    raise ValueError(f"Choose an IT category for {option.value}.")
        if (
            not set(self.suggested_mtd_by_period) <= set(self.periods)
            or not set(self.suggested_mtd_by_period.values()) <= set(self.suggested_mtd)
            or (
                self.suggested_mtd_fallback is not None
                and self.suggested_mtd_fallback not in self.suggested_mtd
            )
        ):
            raise ValueError(
                "Map active impact periods to active Suggested MTD choices, including the fallback."
            )
        if set(self.alternate_site_by_category) != set(c.BF_CATEGORIES):
            raise ValueError("Define alternate site recommendations for each business category.")
        for choices in self.alternate_site_by_category.values():
            active = set(self.alt_site_strategies)
            if len(set(choices)) != len(choices) or not set(choices) <= active:
                raise ValueError(
                    "Choose unique, active alternate sites for each business category."
                )
        lists = [
            self.periods,
            self.suggested_mtd,
            self.dependency_mtd,
            self.percentages,
            self.upstream_capacity,
            self.generic_values,
            self.downstream_capacity,
            self.expected_support_capacity,
            self.system_usage,
            self.alt_site_strategies,
            self.frequencies,
            self.scores,
            [x.value for x in self.expected_mtd],
        ]
        for items in lists:
            if len(set(items)) != len(items) or any(x == "" for x in items):
                raise ValueError("Choice lists need non-empty, unique values.")
        if self.yes_no != ["Yes", "No"] or any(x not in c.SYSTEM_USAGE for x in self.system_usage):
            raise ValueError("Keep the semantic Yes/No and dependency codes; edit guides instead.")
        if any(x not in c.SCORES for x in self.scores) or self.score_alert not in self.scores:
            raise ValueError("Scores must be 1–3 and include the alert score.")
        for value in [
            *self.suggested_mtd,
            *(x.value for x in self.expected_mtd),
            *(x for x in self.dependency_mtd if x not in {"NA", "SLA"}),
        ]:
            if not re.fullmatch(r"[1-9]\d*(?:\.\d+)? (?:hour|day|week)s?", value):
                raise ValueError(f"Use a positive duration such as '4 hours': {value}.")
        if any(not re.fullmatch(r"(?:100|[0-9]{1,2})%", x) for x in self.percentages):
            raise ValueError("Percentages must be between 0% and 100%.")
        for values in (
            self.upstream_capacity,
            self.downstream_capacity,
            self.expected_support_capacity,
            self.generic_values,
        ):
            if not set(values) <= set(self.percentages) | {"NA", "SLA"}:
                raise ValueError("Capacity must be a configured percent, NA or SLA.")
        if {x.code for x in self.financial_bands} != {
            "very_high",
            "high",
            "medium",
            "low",
            "very_low",
        }:
            raise ValueError("Keep the five financial risk band codes.")
        bands = {band.code: band for band in self.financial_bands}
        if bands["very_high"].max_idr is not None:
            raise ValueError("Very High has no maximum: it is every loss above its minimum.")
        for band in self.financial_bands:
            if None not in (band.min_idr, band.max_idr) and band.min_idr >= band.max_idr:
                raise ValueError(f"{band.label}: the minimum must be below the maximum.")
        order = ("very_high", "high", "medium", "low", "very_low")
        for upper, lower in zip(order, order[1:], strict=False):
            top, bottom = bands[upper].min_idr, bands[lower].max_idr
            if None not in (top, bottom) and bottom > top:
                raise ValueError(
                    f"{bands[lower].label} must end at or below where {bands[upper].label} starts."
                )
        very_high = bands["very_high"].min_idr
        if very_high is not None and very_high != self.loss_alert_idr:
            raise ValueError(
                "The financial loss alert is the minimum of the Very High band: keep them equal."
            )
        if {x.score for x in self.impact_matrix} != {1, 2, 3}:
            raise ValueError("Define regulatory and customer guidance for scores 1, 2 and 3.")
        grades = self.staff_grades
        if len({g.code for g in grades}) != len(grades) or not any(g.active for g in grades):
            raise ValueError("Grade codes must be unique and at least one grade active.")
        occupied = set()
        for grade in grades:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", grade.code) or not grade.label:
                raise ValueError("Use a stable lowercase grade code and a non-empty label.")
            if (grade.min_level is None) != (grade.max_level is None):
                raise ValueError("Set both U-level bounds, or leave both empty.")
            if grade.min_level is not None:
                if grade.min_level > grade.max_level:
                    raise ValueError("The first U level must not exceed the last.")
                levels = set(range(grade.min_level, grade.max_level + 1))
                if grade.active and occupied & levels:
                    raise ValueError("Active personnel categories cannot overlap U levels.")
                if grade.active:
                    occupied |= levels
        steps = self.signoff_steps
        if len({s.code for s in steps}) != len(steps):
            raise ValueError("Sign-off step codes must be unique.")
        if steps[0].code != "bcm_coordinator" or steps[0].signer_mode != "creator":
            raise ValueError("The coordinator prepares/submits and must be the first step.")
        if steps[0].bcm_role is not None:
            raise ValueError("The creator step cannot restrict approvers by BCM role.")
        if not steps[0].required or any(s.signer_mode == "creator" for s in steps[1:]):
            raise ValueError("Only the first, required coordinator step uses the creator.")
        if not steps[-1].required:
            raise ValueError("The final approval step must be required.")
        if any(
            not s.title or (s.signer_mode in {"default", "fixed"} and not s.user_id) for s in steps
        ):
            raise ValueError("Give each step a title and assign its default/fixed signer.")
        step_codes = {s.code for s in steps}
        shared_cfg = self.shared_bia_approval
        raw_has_steps = bool(shared_cfg.origin_steps or shared_cfg.target_steps)
        shared_cfg.origin_steps = [
            code for code in dict.fromkeys(shared_cfg.origin_steps) if code in step_codes
        ]
        shared_cfg.target_steps = [
            code for code in dict.fromkeys(shared_cfg.target_steps) if code in step_codes
        ]
        if (
            shared_cfg.require_approval
            and not shared_cfg.origin_steps
            and not shared_cfg.target_steps
        ):
            if raw_has_steps:
                shared_cfg.target_steps = [steps[-1].code]
            else:
                raise ValueError(
                    "Select at least one Origin or Target step when Shared BIA approval is on."
                )
        if not math.isfinite(self.loss_alert_idr):
            raise ValueError("The loss threshold must be finite.")
        return self


class ConfigUpdate(Schema):
    revision: int = Field(ge=1)
    name: Name = Field(min_length=1)
    notes: text(20_000) | None = None
    payload: ConfigPayload
    list_items: ListItems = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_list_items(self):
        for key, items in self.list_items.items():
            if key == "dependency_mtd" and self.payload.mtd_options is not None:
                continue  # derived from the unified master, including its metadata
            codes = [item.code for item in items]
            if len(set(codes)) != len(codes):
                raise ValueError(f"{key}: each list item must have a unique code.")
            if [item.code for item in items if item.active] != getattr(self.payload, key):
                raise ValueError(f"{key}: active codes must match the choice list in order.")
            for item in items:
                identity = item_identity(key, item.code)
                if item.id is not None and item.id != identity["id"]:
                    raise ValueError(f"{key}: item ID must match its code.")
                if item.value is not None and item.value != item.code:
                    raise ValueError(f"{key}: value must match the stored code.")
        return self


class RevisionIn(Schema):
    revision: int = Field(ge=1)
