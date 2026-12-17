"""Everything an RA report shows, read once from the saved assessment.

Both downloads (the workbook and the PDF) are built from one `ReportData`, so they always agree.
The location profile (emergency contacts, occupants, recovery team, call tree) is the location's
current profile, as on screen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from ....models import RaAssessment, RaFormulaVersion
from ....models.ra import KIND_INPUTS, LEVELS, NOT_APPLICABLE, REASONS
from ...scca.workdays import now_utc
from .. import diagrams as team_diagrams
from ..assessments import evaluate
from ..calculator import HazardResult, Issue
from ..formula import load_config
from ..locations import snapshot_rows
from ..texts import is_reopen, role_label, steps_when, text

WIB_OFFSET = timedelta(hours=7)

# The sign-off boxes of LRP (front): heading, and who signs (the workbook's designation).
HISTORY_ACTIONS = {
    "submitted": "Submitted",
    "approved": "Approved",
    "returned": "Rejected",
    "reopened": "Reopened",
}
# As SCCA says them (the app uses the same words).
STATUS_LABELS = {"draft": "Draft", "in_signoff": "In approval", "approved": "Final"}
RECOVERY_TEAM_LABELS = {
    "location_recovery_team": ("Location Recovery Team", 1),
    "damage_assessment_team": ("Damage Assessment Team (DAT)", 2),
    "emergency_response_team": ("Emergency Response Team (ERT)", 2),
    "core_support_team": ("Core Support Team", 2),
}
CALL_TREE_LABELS = {
    1: "Level 1 (LICOM contact to LIC, Head of Div or BCM Fasilitator)",
    2: (
        "Level 2 (LIC, Head of Div dan BCM Fasilitator contact to ERT, DAT, Core, Head of dept, "
        "CMC, impacted IMT)"
    ),
    3: "Level 3 (Pic lvl 2 menghubungi PIC lvl 3)",
}
CONTACT_LABELS = {
    "floor_warden": "Floor Warden",
    "hospital": "Rumah Sakit",
    "police": "Polisi",
    "fire_brigade": "Damkar",
    "other": "Kontak lain",
}


@dataclass(frozen=True)
class Signoff:
    role: str
    heading: str
    role_title: str
    name: str | None
    designation: str | None
    signed_on: date | None
    approved_at: datetime | None
    approved_by: str | None
    comment: str | None
    is_current: bool
    has_evidence: bool = False
    # The signer's Sub Directorate, from their profile when picked (as SCCA's).
    sub_directorate: str | None = None
    # Its box on the Excel report (1-4), or None when it is not on the form.
    box: int | None = None
    # The signer's email (RA HO / RA Branch Details, C21-C24).
    email: str | None = None
    # An optional step without a signer is skipped: "Not required" on the reports.
    skipped: bool = False

    @property
    def on_behalf(self) -> bool:
        return bool(self.approved_by and self.name and self.approved_by != self.name)

    @property
    def stamp_lines(self) -> list[str]:
        """The approval as short lines for a narrow sign-off box."""
        if self.approved_at is None:
            return []
        lines = ["Approved in BCM Tools", f"{wib(self.approved_at):%d-%b-%Y %H:%M} WIB"]
        if self.on_behalf:
            lines.append(f"by {self.approved_by} on their behalf")
            if self.has_evidence:
                lines.append("evidence attached")
        return lines

    @property
    def stamp(self) -> str:
        """e.g. "Approved 19-Oct-2026 13:32 WIB (BCM Tools)"; empty until the step is approved."""
        if self.approved_at is None:
            return ""
        stamp = f"Approved {wib(self.approved_at):%d-%b-%Y %H:%M} WIB (BCM Tools)"
        if self.on_behalf:
            stamp += f", by {self.approved_by} on their behalf"
            if self.has_evidence:
                stamp += ". Evidence attached"
        return stamp


@dataclass(frozen=True)
class HazardRow:
    code: str
    no: int
    category: str
    short_name: str
    name: str
    inputs: dict[str, int | None]
    mitigation: str | None
    action_plan: str | None
    result: HazardResult
    issues: list[Issue]

    def value(self, name: str) -> int | str | None:
        """An input as the workbook shows it: 1-5, "N/A", or None when empty."""
        value = self.inputs.get(name)
        return "N/A" if value == NOT_APPLICABLE else value

    @property
    def action_text(self) -> str | None:
        return self.action_plan or None


@dataclass(frozen=True)
class Contact:
    kind: str
    name: str
    phone: str | None
    group_name: str | None
    floor: str | None
    address: str | None


@dataclass
class ReportData:
    kind: str
    ref_no: str
    period_year: int
    assessment_date: date | None
    due_date: date | None
    reason: str | None
    status: str
    formula_code: str
    formula_name: str
    location_name: str
    location_address: str | None
    region: str | None
    lic_name: str | None
    lic_phone: str | None
    licom_name: str | None
    licom_phone: str | None
    signoff_statement: str | None
    risk_summary_note: str | None
    signoffs: list[Signoff]
    hazards: list[HazardRow]
    categories: list[tuple[str, list[HazardRow]]]
    rated: int
    total: int
    complete: bool
    counts: dict[str, dict[str, int]]
    heat_maps: dict[str, dict[tuple[int, int], list[str]]]
    matrix: dict[tuple[int, int], str]
    contacts: list[Contact]
    occupants: list
    recovery_team: list
    call_tree: list
    generated_at: datetime
    returned_comment: str | None = None
    short_names: dict[str, str] = field(default_factory=dict)
    # (when, action, step, by, comment) from the sign-off history, oldest first.
    history: list[tuple[datetime, str, str, str, str | None]] = field(default_factory=list)
    # When the building profile shown was kept (an approved RA's final approval), else None.
    profile_as_of: datetime | None = None
    # The recovery team structure and call tree charts (RA configuration > Team diagrams).
    diagrams: dict[str, team_diagrams.Picture] = field(default_factory=dict)
    # The empty workbook offered as the import template: no building, ratings or approvals.
    template: bool = False
    # The building ID BCM Tools gave it (RA HO / RA Branch Details; empty on the template).
    location_code: str | None = None
    # The building's profile and the team's emails, for RA HO / RA Branch Details (the cells the
    # workbook has no room for). A branch's Sub Directorate is its region and its Group its area.
    province: str | None = None
    city: str | None = None
    district: str | None = None
    zip_code: str | None = None
    directorate: str | None = None
    sub_directorate: str | None = None
    org_group: str | None = None
    org_level: str | None = None
    latitude: object = None
    longitude: object = None
    lic_email: str | None = None
    licom_email: str | None = None

    @property
    def single_risk(self) -> bool:
        return self.kind == "branch"

    @property
    def status_label(self) -> str:
        if self.status == "draft" and self.returned_comment:
            return "Returned for changes"
        return STATUS_LABELS.get(self.status, self.status)

    def contacts_of(self, kind: str) -> list[Contact]:
        return [contact for contact in self.contacts if contact.kind == kind]

    def residual_names(self, level: str) -> list[str]:
        return [
            self.short_names[row.code] for row in self.hazards if row.result.residual_level == level
        ]

    def risk_summary(self) -> str:
        """High / Medium / Low with the hazards at each residual level (LRP(rating) G54)."""
        parts = []
        for level in reversed(LEVELS):
            names = self.residual_names(level)
            parts.append(f"{level}: {', '.join(names) if names else 'N/A'}")
        return "\n\n".join(parts)


def wib(moment: datetime) -> datetime:
    return moment + WIB_OFFSET  # stored in UTC


def day_text(value: date | datetime | None) -> str:
    return f"{value:%d-%b-%Y}" if value else ""


def _building_pending(assessment) -> bool:
    """The building approver signs this RA (as signoff.building_pending): kept from Submit, or
    for a draft while its building is new and waiting for approval."""
    if assessment.status != "draft":
        return bool(getattr(assessment, "building_pending", False))
    location = assessment.location
    return (
        getattr(location, "approval_status", None) == "pending"
        and getattr(location, "approval_action", None) != "deactivate"
    )


def build_report_data(assessment: RaAssessment, now: datetime | None = None) -> ReportData:
    version = assessment.formula_version
    kind = version.kind
    location = assessment.location
    evaluation = evaluate(assessment)
    config = load_config(version)
    ratings = {row.hazard.code: row for row in assessment.ratings}
    inputs_of_kind = KIND_INPUTS[kind]

    hazards: list[HazardRow] = []
    categories: list[tuple[str, list[HazardRow]]] = []
    for category in sorted(version.categories, key=lambda c: c.sort_order):
        rows = []
        for hazard in sorted(category.hazards, key=lambda h: h.no):
            rating = ratings.get(hazard.code)
            values = {name: getattr(rating, name) if rating else None for name in inputs_of_kind}
            result = evaluation.results.get(hazard.code) or _blank_result(kind)
            row = HazardRow(
                code=hazard.code,
                no=hazard.no,
                category=category.name,
                short_name=hazard.short_name,
                name=hazard.name,
                inputs=values,
                mitigation=rating.mitigation if rating else None,
                action_plan=rating.action_plan if rating else None,
                result=result,
                issues=evaluation.issues.get(hazard.code, []),
            )
            rows.append(row)
            hazards.append(row)
        categories.append((category.name, rows))

    current = assessment.current_signoff_role if assessment.status == "in_signoff" else None
    rows_by_role = {signed.role: signed for signed in assessment.signoffs}
    signoffs = []
    for step in steps_when(version, _building_pending(assessment)):
        role, heading, title = step.code, step.label, step.title
        signed = rows_by_role.get(role)
        signoffs.append(
            Signoff(
                role=role,
                heading=heading,
                role_title=title,
                box=step.report_box,
                skipped=not step.mandatory and (signed is None or signed.signer_id is None),
                name=signed.name if signed else None,
                designation=(signed.designation if signed else None) or None,
                sub_directorate=(signed.sub_directorate if signed else None) or None,
                signed_on=signed.signed_on if signed else None,
                approved_at=signed.approved_at if signed else None,
                approved_by=signed.approved_by.name if signed and signed.approved_by else None,
                comment=signed.comment if signed else None,
                is_current=role == current,
                has_evidence=bool(signed and signed.evidence_id),
                email=signed.signer.email if signed and signed.signer else None,
            )
        )

    summary = evaluation.summary
    # An approved RA shows the building's profile as it was at the final approval.
    kept = assessment.profile_snapshot if assessment.status == "approved" else None

    def profile(part: str) -> list:
        rows = snapshot_rows(kept, part)
        return rows if rows is not None else list(getattr(location, part))

    contacts = [
        Contact(c.kind, c.name, c.phone, c.group_name, c.floor, c.address)
        for c in sorted(profile("contacts"), key=lambda c: (c.kind, c.seq))
    ]
    return ReportData(
        kind=kind,
        ref_no=assessment.ref_no or f"#{assessment.id}",
        period_year=assessment.period_year,
        assessment_date=assessment.assessment_date,
        due_date=assessment.due_date,
        reason=REASONS.get(assessment.reason) if assessment.reason else None,
        status=assessment.status,
        formula_code=version.code,
        formula_name=version.name,
        location_name=location.name,
        location_code=getattr(location, "code", None),
        province=getattr(location, "province", None),
        city=getattr(location, "city", None),
        district=getattr(location, "district", None),
        zip_code=getattr(location, "zip_code", None),
        directorate=getattr(location, "directorate", None),
        sub_directorate=getattr(
            location, "region" if kind == "branch" else "sub_directorate", None
        ),
        org_group=getattr(location, "area" if kind == "branch" else "org_group", None),
        org_level=getattr(location, "org_level", None),
        latitude=getattr(location, "latitude", None),
        longitude=getattr(location, "longitude", None),
        lic_email=_email(getattr(assessment, "lic_user", None)),
        licom_email=_email(getattr(assessment, "licom_user", None)),
        location_address=location.address,
        region=location.region,
        lic_name=assessment.lic_name,
        lic_phone=assessment.lic_phone,
        licom_name=assessment.licom_name,
        licom_phone=assessment.licom_phone,
        signoff_statement=text(version, "signoff_statement_en"),
        risk_summary_note=text(version, "risk_summary_note_en"),
        signoffs=signoffs,
        hazards=hazards,
        categories=categories,
        rated=summary.rated,
        total=summary.total,
        complete=summary.complete,
        counts=summary.counts,
        heat_maps=summary.heat_maps,
        matrix=dict(config.matrix),
        contacts=contacts,
        occupants=sorted(profile("occupants"), key=lambda o: o.seq),
        recovery_team=sorted(
            profile("recovery_team"),
            key=lambda m: (list(RECOVERY_TEAM_LABELS).index(m.team), m.seq),
        ),
        call_tree=sorted(profile("call_tree"), key=lambda e: (e.level, e.seq)),
        profile_as_of=_snapshot_time(kept),
        generated_at=now or now_utc(),
        returned_comment=assessment.returned_comment if assessment.status == "draft" else None,
        short_names={row.code: row.short_name for row in hazards},
        diagrams={
            name: team_diagrams.picture(kind, name, assessment.formula_version)
            for name in team_diagrams.DIAGRAMS
        },
        history=[
            (
                event.created_at,
                HISTORY_ACTIONS.get("reopened" if is_reopen(event) else event.action, event.action),
                _role_text(version, event.role),
                event.user.name if event.user else "",
                event.comment,
            )
            for event in sorted(assessment.signoff_events, key=lambda e: (e.created_at, e.id))
        ],
    )


def blank_report_data(version: RaFormulaVersion, now: datetime | None = None) -> ReportData:
    """An RA with nothing filled in, on `version`: the import template. Its hazards, sign-off
    boxes and statement follow the version; every value BCM fills in by hand is empty."""
    location = SimpleNamespace(
        name="", address=None, region=None, contacts=[], occupants=[], recovery_team=[],
        call_tree=[],
    )  # fmt: skip
    assessment = SimpleNamespace(
        id=0, ref_no="Template", formula_version=version, location=location, ratings=[],
        signoffs=[], signoff_events=[], status="draft", current_signoff_role=None,
        profile_snapshot=None, period_year=(now or now_utc()).year, assessment_date=None,
        due_date=None, reason=None, lic_name=None, lic_phone=None, licom_name=None,
        licom_phone=None, returned_comment=None,
    )  # fmt: skip
    data = build_report_data(assessment, now)  # type: ignore[arg-type]
    # Every box is left to fill in, the optional ones too.
    data.signoffs = [replace(signoff, skipped=False) for signoff in data.signoffs]
    data.template = True
    return data


def _email(user) -> str | None:
    return getattr(user, "email", None) if user else None


def _snapshot_time(snapshot: dict | None) -> datetime | None:
    try:
        return datetime.fromisoformat(snapshot["taken_at"]) if snapshot else None
    except (KeyError, TypeError, ValueError):
        return None


def _role_text(version, role: str | None) -> str:
    if role is None:
        return ""
    return role_label(version, role)[0]


def _blank_result(kind: str) -> HazardResult:
    return HazardResult(None, None, None, None, None, None, single_risk=kind == "branch")


def report_filename(data: ReportData, extension: str) -> str:
    """e.g. RA_RA-2025-0001_Griya-CIMB-Niaga-2.xlsx"""
    name = re.sub(r"[^A-Za-z0-9]+", "-", data.location_name).strip("-")[:60] or "location"
    ref = re.sub(r"[^A-Za-z0-9-]+", "", data.ref_no) or "draft"
    prefix = "RAB" if data.kind == "branch" else "RA"
    return f"{prefix}_{ref}_{name}.{extension}"
