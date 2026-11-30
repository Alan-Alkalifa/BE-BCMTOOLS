"""Typed, bounded BCP configuration, one schema per part (one tab of BCP configuration).

A version's payload holds every part. A tab saves one part (`validate_part`); the checks that
need other data (BIA categories, codes a published version used) are the version's problems
(services/bcp/config.problems), not schema errors.
"""

import re
from collections.abc import Callable
from typing import Annotated, Any, Literal, get_args

from pydantic import Field, StringConstraints, TypeAdapter, model_validator
from werkzeug.exceptions import NotFound

from ...models.bianca.bcm_role import BcmRole
from ..common import Long, Name, Schema, text

Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]{0,39}$")]

StandardTextKey = Literal[
    "kata_pengantar",
    "tujuan",
    "dasar_penyusunan",
    "ruang_lingkup",
    "penggunaan",
    "uji_coba",
    "pengkinian",
    "asumsi",
    "budget",
    "cmt",
    "cct",
    "imt",
    "rtf",
    "keterkaitan",
    "eskalasi",
    "mekanisme_eskalasi",
    "lokasi_assembly",
    "ccc",
    "prosedur_pemulihan",
    "kembali_normal",
    "uji_coba_dokumen",
    "pengkinian_dokumen",
    "proposal_objective",
    "proposal_reasons",
    "proposal_background",
]
STANDARD_TEXT_KEYS: tuple[str, ...] = get_args(StandardTextKey)
# Filled in on each BCP. Any other `{word}` is a typo; other braces are plain text.
PLACEHOLDERS = ("unit_name", "group", "directorate")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _unique(rows: list, what: str, key: str = "code") -> None:
    seen = set()
    for row in rows:
        value = getattr(row, key)
        if value in seen:
            raise ValueError(f"{what} {value} is listed twice.")
        seen.add(value)


class ChapterCategory(Schema):
    category: Name = Field(min_length=1)
    title: Name = Field(min_length=1)
    definition: Long


class ScopePart(Schema):
    required_categories: list[Name] = Field(min_length=1)
    workaround_categories: list[Name] = Field(min_length=1)
    chapter_categories: list[ChapterCategory] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def categories_are_chapters(self):
        _unique(self.chapter_categories, "Category", "category")
        chapters = {row.category for row in self.chapter_categories}
        for field in ("required_categories", "workaround_categories"):
            values = getattr(self, field)
            if len(set(values)) != len(values):
                raise ValueError(f"{field}: a category is listed twice.")
            missing = [value for value in values if value not in chapters]
            if missing:
                raise ValueError(
                    f"{field}: {', '.join(missing)} is not one of the chapter 4 categories."
                )
        return self


def _check_placeholders(value: dict) -> dict:
    for key, body in value.items():
        unknown = sorted({m for m in _PLACEHOLDER.findall(body) if m not in PLACEHOLDERS})
        if unknown:
            raise ValueError(
                f"{key}: unknown placeholder {', '.join('{' + u + '}' for u in unknown)}."
                " Use {unit_name}, {group} or {directorate}."
            )
    return value


class GlossaryItem(Schema):
    code: Code
    term: Name = Field(min_length=1)
    definition: Long = Field(min_length=1)


class CrisisRole(Schema):
    code: Code
    label: Name = Field(min_length=1)
    min_level: text(32) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    required: bool = False
    min_count: int = Field(default=1, ge=0, le=20)


class CmtMember(Schema):
    code: Code
    title: Name = Field(min_length=1)
    name: Name = ""


class CrisisTeamsPart(Schema):
    imt: list[CrisisRole] = Field(min_length=1, max_length=10)
    rtf: list[CrisisRole] = Field(min_length=1, max_length=10)
    cmt_members: list[CmtMember] = Field(default_factory=list, max_length=20)
    cmt_secretary: CmtMember

    @model_validator(mode="after")
    def each_team_has_a_lead(self):
        for team in ("imt", "rtf"):
            roles = getattr(self, team)
            _unique(roles, f"{team.upper()} role")
            if not any(role.code == "lead" and role.required for role in roles):
                raise ValueError(f"{team.upper()} needs a required role with code lead.")
        _unique(self.cmt_members, "CMT member")
        return self


LodColor = Literal["black", "red", "amber", "yellow", "green", "neutral"]


class LodLevel(Schema):
    code: Code
    label: Name = Field(min_length=1)
    color: LodColor


class LodCriterion(Schema):
    code: Code
    label: Name = Field(min_length=1)
    descriptions: dict[str, Long]


class LodActivationRow(Schema):
    code: Code
    label: Name = Field(min_length=1)
    by_level: dict[str, Long]


class LodPart(Schema):
    levels: list[LodLevel] = Field(min_length=2, max_length=7)
    criteria: list[LodCriterion] = Field(min_length=1, max_length=20)
    activation: list[LodActivationRow] = Field(min_length=1, max_length=10)
    notes: Long = ""

    @model_validator(mode="after")
    def every_row_covers_every_level(self):
        _unique(self.levels, "Level")
        _unique(self.criteria, "Criterion")
        _unique(self.activation, "Activation row")
        levels = [level.code for level in self.levels]
        for kind, rows, field in (
            ("Criterion", self.criteria, "descriptions"),
            ("Activation row", self.activation, "by_level"),
        ):
            for row in rows:
                if set(getattr(row, field)) != set(levels):
                    raise ValueError(
                        f"{kind} {row.code} needs a text for each level: {', '.join(levels)}."
                    )
        return self


class WorkaroundColumn(Schema):
    code: Code
    label: Name = Field(min_length=1)
    example: Long = ""
    active: bool = True
    # Which business functions must fill it in (D69): every business critical one (the
    # default), only those whose RTO exceeds their MTD (template Bab 4: explain it in Kondisi 2),
    # or none (optional).
    required_for: Literal["critical", "rto_over_mtd", "none"] = "critical"


class PriorityOption(Schema):
    """A choice the BCP makes for the condition (D70), e.g. Kondisi 5 for a unit that runs one
    of the 4 priority transactions; `text` is shown (and printed) when it is chosen."""

    label: Name = Field(min_length=1)
    text: Long = Field(min_length=1)


class WorkaroundCondition(Schema):
    code: Code
    title: Name = Field(min_length=1)
    intro: Long = ""
    scope: Literal["per_function", "all_critical"]
    # Extra fields each BCP fills in per business function (Kondisi 2: Core System and Other
    # System). Procedures, forms and PICs come from the scenarios, not from columns.
    columns: list[WorkaroundColumn] = Field(default_factory=list, max_length=8)
    active: bool = True
    show_pandemic_levels: bool = False
    priority_option: PriorityOption | None = None

    @model_validator(mode="after")
    def unique_columns(self):
        _unique(self.columns, f"Column of {self.code}")
        reserved = [c.code for c in self.columns if c.code in RESERVED_COLUMNS]
        if reserved:
            raise ValueError(
                f"Column {reserved[0]} of {self.code}: procedures, forms and PICs come from the"
                " scenarios (Master data › BCP scenario and procedure)."
            )
        return self


RESERVED_COLUMNS = ("procedure", "pic", "form", "activities")


class ProcedureSnapshot(Schema):
    code: Code
    name: Name = Field(min_length=1)
    procedure: Long = Field(min_length=1)
    form: Long = ""
    pic: Name = Field(min_length=1)
    notes: Long = ""
    active: bool = True


class ScenarioSnapshot(Schema):
    """A scenario of Master data › BCP scenario and procedure, as a version keeps it."""

    code: Code
    name: Name = Field(min_length=1)
    condition_code: Code
    description: Long = ""
    active: bool = True
    procedures: list[ProcedureSnapshot] = Field(default_factory=list, max_length=30)


class PandemicLevel(Schema):
    code: Code
    phase: Name = Field(min_length=1)
    level: Name = Field(min_length=1)
    description: Long = ""


class WorkaroundPart(Schema):
    conditions: list[WorkaroundCondition] = Field(min_length=1, max_length=10)
    pandemic_levels: list[PandemicLevel] = Field(default_factory=list, max_length=10)
    split_wfh_text: Long = ""

    @model_validator(mode="after")
    def unique_codes(self):
        _unique(self.conditions, "Condition")
        _unique(self.pandemic_levels, "Pandemic level")
        return self


class InternalContact(Schema):
    code: Code
    name: Name = Field(min_length=1)
    organization: Name = ""
    service: Name = ""
    phone_mobile: Name = ""
    phone_office: Name = ""
    email: Name = ""


class EmergencyContact(Schema):
    code: Code
    name: Name = Field(min_length=1)
    phone: Name = ""
    fax: Name = ""


class NeedCategory(Schema):
    code: Code
    label: Name = Field(min_length=1)
    example: Long = ""


class ChecklistItem(Schema):
    code: Code
    label: Name = Field(min_length=1)


class ContactsPart(Schema):
    internal: list[InternalContact] = Field(default_factory=list, max_length=50)
    emergency: list[EmergencyContact] = Field(default_factory=list, max_length=50)
    needs_categories: list[NeedCategory] = Field(min_length=1, max_length=20)
    checklist: list[ChecklistItem] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_codes(self):
        _unique(self.internal, "Internal contact")
        _unique(self.emergency, "Emergency contact")
        _unique(self.needs_categories, "Need category")
        _unique(self.checklist, "Checklist item")
        return self


class ApprovalStep(Schema):
    code: Code
    group: Literal["prepared", "reviewed", "rcu", "mandatory", "approval"]
    title: Name = Field(min_length=1)
    signer_mode: Literal["plan_role", "fixed", "chosen"]
    plan_role: Literal["rtf_lead", "imt_lead"] | None = None
    name: Name | None = None
    position: Name | None = None
    required: bool = True
    # A fixed step's signer (D71); left empty, the draft can be saved but not published.
    user_id: int | None = Field(default=None, gt=0)
    # Only users with an active assignment of this BCM role sign the step (as BIA, D73).
    bcm_role: BcmRole | None = None

    @model_validator(mode="after")
    def signer_fits_the_mode(self):
        if (self.signer_mode == "plan_role") != (self.plan_role is not None):
            raise ValueError(
                f"Step {self.code}: pick the plan role (Ketua RTF or Ketua IMT) only when the"
                " signer comes from the BCP."
            )
        # A fixed signer is printed by name on the Proposal for Approval page: the name and
        # position given here, or else the user's profile.
        if self.signer_mode == "fixed" and not (self.user_id or (self.name and self.position)):
            raise ValueError(
                f"Step {self.code}: a fixed signer needs a user, or a name and a position."
            )
        if self.signer_mode != "fixed" and self.user_id is not None:
            raise ValueError(f"Step {self.code}: only a fixed step has its signer set here.")
        if self.signer_mode == "plan_role" and self.bcm_role is not None:
            raise ValueError(f"Step {self.code}: Ketua RTF and Ketua IMT come from the BCP.")
        return self


def _check_steps(steps: list[ApprovalStep]) -> list[ApprovalStep]:
    _unique(steps, "Step")
    if steps[0].group != "prepared":
        raise ValueError("The first step is the one who prepares the BCP (Disiapkan oleh).")
    if not steps[-1].required:
        raise ValueError("The last step must be required.")
    return steps


class DocumentPart(Schema):
    review_period_months: int = Field(ge=1, le=36)
    test_period_months: int = Field(ge=1, le=36)
    template_label: text(32) = Field(min_length=1)  # type: ignore[valid-type]  # pydantic constrained type


ApprovalPart = Annotated[list[ApprovalStep], Field(min_length=2, max_length=20)]
GlossaryPart = Annotated[list[GlossaryItem], Field(min_length=1, max_length=100)]


class BcpConfigPayload(Schema):
    scope: ScopePart
    standard_text: dict[StandardTextKey, Long]
    glossary: GlossaryPart
    crisis_teams: CrisisTeamsPart
    lod: LodPart
    workaround: WorkaroundPart
    contacts: ContactsPart
    approval_steps: ApprovalPart
    document: DocumentPart
    # Copied from Master data › BCP scenario and procedure (read-only here; not in PARTS).
    scenarios: list[ScenarioSnapshot] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def cross_checks(self):
        _check_text(self.standard_text)
        _unique(self.glossary, "Glossary term")
        _check_steps(self.approval_steps)
        return self


def _check_text(value: dict) -> dict:
    missing = [key for key in STANDARD_TEXT_KEYS if key not in value]
    if missing:
        raise ValueError(f"Standard text is missing: {', '.join(missing)}.")
    return _check_placeholders(value)


PARTS: dict[str, Any] = {
    "scope": ScopePart,
    "standard_text": dict[StandardTextKey, Long],
    "glossary": GlossaryPart,
    "crisis_teams": CrisisTeamsPart,
    "lod": LodPart,
    "workaround": WorkaroundPart,
    "contacts": ContactsPart,
    "approval_steps": ApprovalPart,
    "document": DocumentPart,
}
_CHECKS: dict[str, Callable[[Any], object]] = {
    "standard_text": _check_text,
    "glossary": lambda rows: _unique(rows, "Glossary term"),
    "approval_steps": _check_steps,
}
_ADAPTERS = {name: TypeAdapter(kind) for name, kind in PARTS.items()}


def validate_part(part: str, value: Any) -> Any:
    """The part, checked and as plain JSON. An unknown part is a 404."""
    adapter = _ADAPTERS.get(part)
    if adapter is None:
        raise NotFound()

    parsed = adapter.validate_python(value)
    if check := _CHECKS.get(part):
        try:
            check(parsed)
        except ValueError as error:
            # A part-level check (a list or a dict, not a model) becomes a 422 on that part.
            raise _as_validation_error(part, str(error)) from error
    return adapter.dump_python(parsed, mode="json")


def _as_validation_error(part: str, message: str):
    from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError

    return ValidationError.from_exception_data(
        title=part,
        line_errors=[
            InitErrorDetails(
                type=PydanticCustomError("value_error", message),
                loc=(part,),
                input=None,
            )
        ],
    )


class PartUpdate(Schema):
    revision: int = Field(ge=1)
    value: Any


class MetaUpdate(Schema):
    revision: int = Field(ge=1)
    name: Name = Field(min_length=1)
    notes: Long | None = None


class RevisionIn(Schema):
    revision: int = Field(ge=1)
