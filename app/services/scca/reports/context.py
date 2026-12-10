"""Report data shared by the Excel and PDF exports, read from a saved assessment."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from ....models import SccaAssessment
from ....models.scca import RECOVERY_KINDS
from .. import config as scca_config
from .. import dr
from ..assessments import person_label
from ..gaps import gap_lines

DIMENSION_TITLES = {
    "C": "CONFIDENTIALITY RATING",
    "I": "INTEGRITY RATING",
    "A": "AVAILABILITY RATING",
    "P": "POTENTIAL LOSS IMPACT RATING",
}
DIMENSION_NAMES = {
    "C": "Confidentiality",
    "I": "Integrity",
    "A": "Availability",
    "P": "Potential Loss Impact",
}
RATING_NAMES = {5: "Critical", 4: "High", 3: "Medium", 2: "Low", 1: "Insignificant"}
# Choice values print as their item's report text in the SCCA's version (config.py).
RECOVERY_LISTS = {
    "rto": "hours",
    "mtd": "hours",
    "rpo": "rpo",
    "ha": "ha",
    "instance_type": "instance_type",
    "dr_type": "dr_type",
}
NOT_REQUIRED = "Not required"
WIB_OFFSET = timedelta(hours=7)
FORM_VERSION = "Ver3.0 (Non-MY)"
PLEASE_SELECT = "<Please select>"


@dataclass(frozen=True)
class QuestionRow:
    code: str
    dimension: str
    component: str
    label: str
    question: str
    guides: dict[int, str]
    rating: int | None
    rating_label: str
    justification: str


@dataclass(frozen=True)
class Signoff:
    role: str
    title: str
    name: str
    designation: str
    sub_dir: str
    status: str | None = None
    decided_at: datetime | None = None
    on_behalf_by: str | None = None
    excel_box: int | None = None
    skipped: bool = False
    # A migrated SCCA: the day it was approved on paper, outside BCM Tools.
    outside_on: date | None = None

    @property
    def stamp(self) -> str:
        """e.g. "Approved 19-Oct-2026 13:32 WIB (BCM Tools)"; empty until the step is decided.
        A step BCM approved for the approver adds "on behalf, by <name>; evidence attached".
        An optional step nobody signs reads "Not required"."""
        if self.skipped:
            return NOT_REQUIRED
        if self.status not in {"approved", "rejected"} or self.decided_at is None:
            return ""
        if self.outside_on is not None:
            return f"Approved outside BCM Tools {self.outside_on:%d-%b-%Y} (signed workbook)"
        local = self.decided_at + WIB_OFFSET  # stored in UTC
        stamp = f"{self.status.capitalize()} {local:%d-%b-%Y %H:%M} WIB (BCM Tools)"
        if self.on_behalf_by:
            stamp += f"; on behalf, by {self.on_behalf_by}; evidence attached"
        return stamp


@dataclass
class ReportData:
    ref_no: str
    formula_version: str
    application_code: str
    application_name: str
    application_description: str
    assessment_date: date | None
    assessment_reason: str
    due_date: date | None
    application_owner: str
    it_support: str
    business_stakeholders: str
    assessor: str
    contributor: str

    country: str
    vendor_name: str
    deployment_model: str
    customer_facing: str
    business_days: str
    business_hours: str

    questions: list[QuestionRow]
    scores: dict[str, float | None]
    cia_score: float | None
    cia_level: int | None
    poloss_score: float | None
    poloss_level: int | None
    computed_category: str | None
    final_category: str | None
    matrix: dict[tuple[int, int], str]

    status: str
    override_type: str | None
    override_category: str | None
    justification: str
    cim_ref_no: str

    recovery: dict[str, dict[str, str | None]]
    upstream: list[dict[str, str]] = field(default_factory=list)
    downstream: list[dict[str, str]] = field(default_factory=list)
    signoffs: list[Signoff] = field(default_factory=list)
    # The gap summary of Manage ("Recovery: IT committed RTO is longer than ..."), never notes
    # from reviewers or approvers.
    gaps: list[str] = field(default_factory=list)
    # The DR decision block (services/scca/dr.py report_block).
    dr: dict = field(default_factory=dict)
    # The two DR questions as the version words them ("alt", "accepts").
    dr_questions: dict[str, str] = field(default_factory=dict)

    @property
    def is_complete(self) -> bool:
        return self.computed_category is not None

    def questions_for(self, dimension: str) -> list[QuestionRow]:
        return [q for q in self.questions if q.dimension == dimension]


def build_report_data(assessment: SccaAssessment) -> ReportData:
    version = assessment.formula_version
    cfg = scca_config.for_version(version)
    answers = {row.question.code: row for row in assessment.answers}
    questions = []
    for question in version.questions:
        answer = answers.get(question.code)
        labels = {option.rating: option.label for option in question.options}
        rating = answer.rating if answer else None
        questions.append(
            QuestionRow(
                code=question.code,
                dimension=question.dimension,
                component=question.component,
                label=question.label,
                question=question.question,
                guides={option.rating: option.guidance or "" for option in question.options},
                rating=rating,
                rating_label=labels.get(rating, PLEASE_SELECT) if rating else PLEASE_SELECT,
                justification=(answer.justification or "") if answer else "",
            )
        )

    recovery = {kind: {} for kind in RECOVERY_KINDS}
    for row in assessment.recovery_values:
        values = {
            "availability_sla": row.availability_sla,
            "mtd": row.mtd,
            "rto": row.rto,
            "rpo": row.rpo,
            "ha": row.ha,
            "dr_capacity": row.dr_capacity,
            "instance_type": row.instance_type,
            "dr_type": row.dr_type,
        }
        for key, name in RECOVERY_LISTS.items():
            if values[key]:
                values[key] = cfg.report(name, values[key])
        if row.kind == "final" and values["dr_capacity"]:
            values["dr_capacity"] = cfg.report("dr_capacity", values["dr_capacity"])
        recovery[row.kind] = values

    upstream, downstream = [], []
    for row in assessment.interdependencies:
        code = row.application.application_code if row.application else ""
        name = row.system_name or ""
        item = {
            "seq": str(row.seq),
            "name": name,
            "code": code,
            "scca_ref": (row.source.ref_no or "") if row.source is not None else "",
            "scca_final_date": (
                format_date(row.source.finalised_at) if row.source is not None else ""
            ),
            # The linked application's code with the name, so the row can be traced back.
            "system_name": f"{name} ({code})" if code and code not in name else name,
            "criticality_category": row.criticality_category or "",
            "rto": cfg.report("hours", row.rto) if row.rto else "",
            "rpo": cfg.report("rpo", row.rpo) if row.rpo else "",
            "dr_capacity": row.dr_capacity or "",
            "processing_mode": (
                cfg.report("processing_mode", row.processing_mode) if row.processing_mode else ""
            ),
            "dependency": cfg.report("dependency", row.dependency) if row.dependency else "",
            "workaround": row.workaround or "",
            # The assessor's own notes, then the automatic gaps under them.
            "gaps": "\n".join(part for part in (row.gaps_note, row.gaps) if part),
        }
        (upstream if row.direction == "upstream" else downstream).append(item)

    saved_signoffs = {row.role: row for row in assessment.signoffs}
    signoffs = []
    for step in cfg.steps:
        row = saved_signoffs.get(step.code)
        signoffs.append(
            Signoff(
                role=step.code,
                title=step.title,
                excel_box=step.excel_box,
                skipped=bool(row.skipped) if row else False,
                name=(row.name or "") if row else "",
                designation=(row.designation or "") if row else "",
                sub_dir=(row.sub_dir or "") if row else "",
                status=row.status if row else None,
                decided_at=row.decided_at if row else None,
                outside_on=assessment.approved_outside_on if row else None,
                on_behalf_by=(
                    (row.on_behalf_by.display_name or row.on_behalf_by.email)
                    if row and row.on_behalf_by
                    else None
                ),
            )
        )

    return ReportData(
        ref_no=assessment.ref_no or "",
        formula_version=version.code,
        application_code=assessment.application_code or "",
        application_name=assessment.application_name or "",
        application_description=assessment.application_description or "",
        assessment_date=assessment.assessment_date,
        assessment_reason=(
            cfg.report("assessment_reason", assessment.assessment_reason)
            if assessment.assessment_reason
            else ""
        ),
        due_date=assessment.due_date,
        application_owner=assessment.application_owner or "",
        it_support=assessment.it_support or "",
        business_stakeholders=assessment.business_stakeholders or "",
        assessor=assessment.assessor or "",
        contributor=person_label(assessment.contributor) or "",
        country=assessment.country or "",
        vendor_name=assessment.vendor_name or "",
        deployment_model=(
            cfg.report("deployment_model", assessment.deployment_model)
            if assessment.deployment_model
            else ""
        ),
        customer_facing=_yes_no(assessment.customer_facing),
        business_days=(
            cfg.report("business_days", assessment.business_days)
            if assessment.business_days
            else ""
        ),
        business_hours=(
            cfg.report("business_hours", assessment.business_hours)
            if assessment.business_hours
            else ""
        ),
        questions=questions,
        scores={
            "C": _float(assessment.confidentiality_score),
            "I": _float(assessment.integrity_score),
            "A": _float(assessment.availability_score),
            "P": _float(assessment.poloss_score),
        },
        cia_score=_float(assessment.cia_score),
        cia_level=assessment.cia_level,
        poloss_score=_float(assessment.poloss_score),
        poloss_level=assessment.poloss_level,
        computed_category=assessment.computed_category,
        final_category=assessment.final_category,
        matrix={(m.cia_level, m.poloss_level): m.category for m in version.matrix},
        status=assessment.status or "draft",
        override_type=assessment.override_type,
        override_category=assessment.override_category,
        justification=assessment.justification or "",
        cim_ref_no=assessment.cim_ref_no or "",
        recovery=recovery,
        upstream=upstream,
        downstream=downstream,
        signoffs=signoffs,
        gaps=gap_lines(assessment),
        dr=dr.report_block(assessment),
        dr_questions=_dr_questions(version),
    )


def report_filename(data: ReportData, extension: str) -> str:
    """e.g. SCCA_SCCA-2026-0001_New-CC-Omni-Channel.pdf"""
    name = re.sub(r"[^A-Za-z0-9]+", "-", data.application_name).strip("-")[:60] or "assessment"
    ref = re.sub(r"[^A-Za-z0-9-]+", "", data.ref_no) or "draft"
    return f"SCCA_{ref}_{name}.{extension}"


# --- display helpers (the workbook's wording) -------------------------------------------------


def _float(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def _yes_no(value: bool | None) -> str:
    if value is None:
        return ""
    return "Yes" if value else "No"


def hours_text(value: str | None) -> str:
    """'2' -> '2 hours', '1' -> '1 hour'. NA and free text are kept."""
    if not value:
        return ""
    if re.fullmatch(r"\d+(?:\.\d+)?", value.strip()):
        number = float(value)
        shown = int(number) if number.is_integer() else number
        return f"{shown} hour" if number == 1 else f"{shown} hours"
    return value


def percent_number(value: str | None) -> float | str | None:
    """'99.5' or '99.5%' -> 0.995 for a percent-formatted cell. Other text is kept."""
    if value is None or str(value).strip() == "":
        return None
    text = str(value).replace("%", "").strip()
    try:
        return float(text) / 100
    except ValueError:
        return str(value)


def percent_text(value: str | None, places: int = 1) -> str:
    number = percent_number(value)
    if number is None:
        return ""
    if isinstance(number, str):
        return number
    return format_percent(number, places)


def format_percent(value: float | None, places: int = 0) -> str:
    if value is None:
        return "—"
    shown = Decimal(str(value * 100)).quantize(Decimal(1).scaleb(-places))
    return f"{shown}%"


def level_text(level: int | None, kind: str) -> str:
    if not level:
        return ""
    return f"{level}-CIA" if kind == "CIA" else f"{level}-PoLoss"


def format_date(value: date | datetime | None) -> str:
    if value is None:
        return ""
    return value.strftime("%d-%b-%Y")


def _dr_questions(version) -> dict[str, str]:
    settings = dr.config_of(version)["settings"]
    return {
        "alt": settings.get("question_alt_process") or "",
        "accepts": settings.get("question_accept") or "",
    }
