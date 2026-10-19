"""Report data shared by the Excel and PDF exports, read from a saved assessment."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from ....models import SccaAssessment
from ....models.scca import RECOVERY_KINDS, SIGNOFF_ROLES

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
REASON_LABELS = {
    "new_application": "New application",
    "annual_review": "Annual review",
    "system_change": "System change",
}
DEPLOYMENT_LABELS = {"On-premise": "On Premises"}
BUSINESS_HOURS_LABELS = {"08-18": "08.00-18.00", "08-21": "08.00-21.00", "00-24": "00.00-24.00"}
SIGNOFF_TITLES = {
    "system_user_lead": "Assessment by System User/ User Lead",
    "it_support_pic": "Assessment by IT Support PIC",
    "enterprise_architecture": "Reviewed by Enterprise Architecture",
    "service_level_mgmt": "Reviewed by Service Level Mgt.",
    "app_owner_d2": "Approved by Application Owner/ Business Unit D-2",
    "app_owner_d1": "Approved by Application Owner/ Business Unit D-1",
    "it_support_approval": "Approved by IT Support",
    "bcm_acknowledgement": "Acknowledged by BCM",
}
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

    override_type: str | None
    override_category: str | None
    justification: str
    cim_ref_no: str

    recovery: dict[str, dict[str, str | None]]
    upstream: list[dict[str, str]] = field(default_factory=list)
    downstream: list[dict[str, str]] = field(default_factory=list)
    signoffs: list[Signoff] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return self.computed_category is not None

    def questions_for(self, dimension: str) -> list[QuestionRow]:
        return [q for q in self.questions if q.dimension == dimension]


def build_report_data(assessment: SccaAssessment) -> ReportData:
    version = assessment.formula_version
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
        recovery[row.kind] = {
            "availability_sla": row.availability_sla,
            "mtd": row.mtd,
            "rto": row.rto,
            "rpo": row.rpo,
            "ha": row.ha,
            "dr_capacity": row.dr_capacity,
            "instance_type": row.instance_type,
            "dr_type": row.dr_type,
        }

    upstream, downstream = [], []
    for row in assessment.interdependencies:
        item = {
            "seq": str(row.seq),
            "system_name": row.system_name or "",
            "criticality_category": row.criticality_category or "",
            "rto": row.rto or "",
            "rpo": row.rpo or "",
            "dr_capacity": row.dr_capacity or "",
            "processing_mode": row.processing_mode or "",
            "dependency": row.dependency or "",
            "workaround": row.workaround or "",
            "gaps": row.gaps or "",
        }
        (upstream if row.direction == "upstream" else downstream).append(item)

    saved_signoffs = {row.role: row for row in assessment.signoffs}
    signoffs = []
    for role in SIGNOFF_ROLES:
        row = saved_signoffs.get(role)
        signoffs.append(
            Signoff(
                role=role,
                title=SIGNOFF_TITLES[role],
                name=(row.name or "") if row else "",
                designation=(row.designation or "") if row else "",
                sub_dir=(row.sub_dir or "") if row else "",
            )
        )

    return ReportData(
        ref_no=assessment.ref_no or "",
        formula_version=version.code,
        application_code=assessment.application_code or "",
        application_name=assessment.application_name or "",
        application_description=assessment.application_description or "",
        assessment_date=assessment.assessment_date,
        assessment_reason=REASON_LABELS.get(assessment.assessment_reason or "", ""),
        due_date=assessment.due_date,
        application_owner=assessment.application_owner or "",
        it_support=assessment.it_support or "",
        business_stakeholders=assessment.business_stakeholders or "",
        assessor=assessment.assessor or "",
        country=assessment.country or "",
        vendor_name=assessment.vendor_name or "",
        deployment_model=DEPLOYMENT_LABELS.get(
            assessment.deployment_model or "", assessment.deployment_model or ""
        ),
        customer_facing=_yes_no(assessment.customer_facing),
        business_days=assessment.business_days or "",
        business_hours=BUSINESS_HOURS_LABELS.get(
            assessment.business_hours or "", assessment.business_hours or ""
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
        override_type=assessment.override_type,
        override_category=assessment.override_category,
        justification=assessment.justification or "",
        cim_ref_no=assessment.cim_ref_no or "",
        recovery=recovery,
        upstream=upstream,
        downstream=downstream,
        signoffs=signoffs,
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
