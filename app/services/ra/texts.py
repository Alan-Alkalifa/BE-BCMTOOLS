"""The texts of an RA configuration version, with their defaults.

A version stores the texts BCM edited in RA configuration; a text left empty (NULL) uses the
default below, so versions seeded before a text existed still show one.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...extensions import db
from ...models import RaFormulaVersion
from ...models.ra import BUILDING_PENDING_STEP, KIND_SIGNOFF_ROLES, SIGNER_MODES, STEP_CONDITIONS

# Each default sign-off step's title (`label`: the heading of the sign-off box) and short name
# (`title`: who signs it), as SCCA's steps have a title and a short name.
DEFAULT_ROLES: dict[str, dict[str, tuple[str, str]]] = {
    "head_office": {
        "prepared_by": ("Prepared by Location Incident Coordinator (LIC)", "LIC"),
        "acknowledged_by_unit": (
            "Acknowledged by Unit Critical Business Function",
            "Unit Critical Business Function",
        ),
        "reviewed_by": ("Reviewed by Alternate Location Incident Commander (LICOM)", "LICOM"),
        "acknowledged_by_bcm": ("Acknowledged by Business Continuity Management Head", "BCM Head"),
    },
    "branch": {
        "prepared_by": ("Prepared by BOSM", "BOSM"),
        "approved_by": ("Approved by Branch Manager (BM)", "Branch Manager"),
        "reviewed_by": ("Reviewed by NRSOH", "NRSOH"),
    },
}

# The help line under Existing mitigation measures. The rule itself is in code
# (calculator.hazard_issues): only a risk of 2 or more for both probability and impact needs it.
MITIGATION_NOTE = (
    "Every gross risk with a probability or impact of 1 doesn't need existing mitigation measures."
)


def how_ra_works(place: str, licom: str) -> str:
    """The Details tab's side card, one step per line (shown as a numbered list), as SCCA's
    "How SCCA works". `place`: "head office" or "branch"; `licom`: LICOM or NRSOH."""
    return "\n".join(
        (
            f"Details: pick the reason first, then the {place}, the assessment date and the"
            f" {licom}.",
            f"Location and contacts: check the pin and the emergency contacts near the {place}.",
            f"Occupants: add the divisions that work in the {place} and how each continues work.",
            "Recovery: the recovery team and the call tree.",
            "Hazards: rate every hazard. Those with a historical of occurrence must be rated.",
            "Result and sign-off: check the risk summary, pick the signers and submit.",
            "The assessor reviews the RA every year.",
        )
    )


HAZARD_INTRO = (
    "Identify all threats relevant to the location. Threats that are not relevant to the"
    " workplace do not need to be filled in and may be marked as Not Applicable (NA). Threats"
    ' classified as "Historical of Occurrence" must be assessed.'
)

DEFAULTS: dict[str, dict[str, str]] = {
    "head_office": {
        "type_description": "The building or work location that is assessed each RA cycle.",
        "hazard_intro": HAZARD_INTRO,
        "mitigation_note_en": MITIGATION_NOTE,
        "how_ra_works_en": how_ra_works("head office", "LICOM"),
        "signoff_statement_en": (
            "I declare that the Risk Assessment carried out on the business functions is ACCURATE"
            " and CORRECT, as is the implementation of the mitigation efforts, both existing ones"
            " and other actions, as a strategy to lower or reduce the impact of the risks. We"
            " will keep reviewing and updating this Risk Assessment worksheet to reflect the"
            " changes at the work location.\n\nI am responsible for making sure this RA worksheet"
            " is updated on schedule and for informing the BCM Work Unit of the changes made."
        ),
        "risk_summary_note_en": (
            'All threats with a Residual Risk above "Medium" must be followed up through Control'
            " Issue Management (CIM) by the unit concerned, in the form of:\n"
            "1. A follow-up / Recovery Plan after a disaster occurs.\n"
            "2. Any preventive actions being planned.\n"
            "3. Insurance coverage for possible losses."
        ),
        "building_pending_note_en": (
            "This building is waiting for approval, so this assessment must be signed by the"
            " Building approver first, before the other signers. Their signature also approves"
            " the building, which then becomes active."
        ),
    },
    "branch": {
        "type_description": "The branch that is assessed each RA cycle.",
        "hazard_intro": HAZARD_INTRO,
        "mitigation_note_en": MITIGATION_NOTE,
        "how_ra_works_en": how_ra_works("branch", "NRSOH"),
        "signoff_statement_en": (
            "I declare that the Risk Assessment carried out on the business functions is ACCURATE"
            " and CORRECT, as is the implementation of the mitigation efforts, both existing ones"
            " and other actions, as a strategy to lower or reduce the impact of the risks. We"
            " will keep reviewing and updating this Risk Assessment worksheet to reflect the"
            " changes at the work location.\n\nI am responsible for making sure this RA worksheet"
            " is updated on schedule and for informing the related Branch Regional PIC of the"
            " changes made or of the RA results that have been approved."
        ),
        "risk_summary_note_en": (
            'All threats with a "HIGH" Residual Risk must be followed up through Control Issue'
            " Management (CIM) by the unit concerned, in the form of:\n"
            "1. A follow-up / Recovery Plan after a disaster occurs.\n"
            "2. Any preventive actions being planned.\n"
            "3. Insurance coverage for possible losses."
        ),
        "building_pending_note_en": (
            "This branch is waiting for approval, so this assessment must be signed by the"
            " Building approver first, before the other signers. Their signature also approves"
            " the branch, which then becomes active."
        ),
    },
}
# The texts BCM edits on the Statements and notes tab, in the order shown there. All English:
# the workbook's Indonesian instructions, statement and CIM note (the instructions,
# signoff_statement and risk_summary_note columns) are no longer edited or shown.
TEXT_FIELDS = (
    "type_description",
    "hazard_intro",
    "signoff_statement_en",
    "risk_summary_note_en",
    "building_pending_note_en",
    "mitigation_note_en",
    "how_ra_works_en",
)

TEAM_NAMES = {
    "head_office": {"lic": "LIC", "licom": "LICOM"},
    "branch": {"lic": "BOSM", "licom": "NRSOH"},
}


def team_name(kind: str, member: str) -> str:
    """The location team role name shown for an RA kind."""
    return TEAM_NAMES.get(kind, TEAM_NAMES["head_office"])[member]


def text(version: RaFormulaVersion, field: str) -> str | None:
    """The version's text, or its default when it was left empty."""
    value = getattr(version, field)
    if value and value.strip():
        return value
    return DEFAULTS.get(version.kind, {}).get(field)


def texts(version: RaFormulaVersion) -> dict[str, str | None]:
    return {field: text(version, field) for field in TEXT_FIELDS}


# The LIC prepares the RA and the LICOM reviews it (both picked on the Details tab).
DEFAULT_MODES = {"prepared_by": "lic", "reviewed_by": "licom"}
# The extra step of an RA on a new building waiting for approval: before the workbook's steps,
# signed by BCM's default signer (or whoever the assessor picks). Not on the Excel report.
PENDING_STEP = ("Building approved by BCM Administrator", "Building Approver")


@dataclass(frozen=True)
class Step:
    """A sign-off step of a configuration version, in approval order. `label` is its title (the
    heading of the sign-off box) and `title` its short name (who signs it), as RA configuration
    shows them."""

    code: str
    label: str
    title: str
    mandatory: bool = True
    signer_mode: str = "chosen"
    signer_roles: tuple[str, ...] = ()
    report_box: int | None = None
    # always, or building_pending: only on an RA whose building is new and waiting for approval.
    condition: str = "always"
    # The signer of this step comments on every tab, not only Sign-off (as SCCA's). The live
    # setting of RA configuration > Sign-off steps overrides it (signers.comments_all_tabs).
    comments_all_tabs: bool = False

    def view(self) -> dict:
        return {
            "code": self.code,
            # `role` is the code under its older name (assessments' sign-off rows use it).
            "role": self.code,
            "label": self.label,
            "title": self.title,
            "mandatory": self.mandatory,
            "signer_mode": self.signer_mode,
            "signer_roles": list(self.signer_roles),
            "report_box": self.report_box,
            "condition": self.condition,
            "comments_all_tabs": self.comments_all_tabs,
        }


def default_steps(kind: str) -> list[Step]:
    """The building approver, who signs first and only while the building is new and waiting
    for approval, then the workbook's steps: every step required, one per sign-off box in
    order."""
    return [
        pending_step(),
        *(
            Step(
                code=code,
                label=DEFAULT_ROLES[kind][code][0],
                title=DEFAULT_ROLES[kind][code][1],
                signer_mode=DEFAULT_MODES.get(code, "chosen"),
                report_box=index,
            )
            for index, code in enumerate(KIND_SIGNOFF_ROLES[kind], start=1)
        ),
    ]


def pending_step() -> Step:
    return Step(
        code=BUILDING_PENDING_STEP,
        label=PENDING_STEP[0],
        title=PENDING_STEP[1],
        signer_mode="default",
        condition="building_pending",
    )


def _step(row: dict) -> Step:
    mode = row.get("signer_mode")
    box = row.get("report_box")
    return Step(
        code=str(row["code"]),
        label=(row.get("label") or "").strip() or str(row["code"]),
        title=(row.get("title") or "").strip(),
        mandatory=bool(row.get("mandatory", True)),
        signer_mode=mode if mode in SIGNER_MODES else "chosen",
        signer_roles=tuple(row.get("signer_roles") or ()),
        report_box=int(box) if box else None,
        condition=row.get("condition") if row.get("condition") in STEP_CONDITIONS else "always",
        comments_all_tabs=bool(row.get("comments_all_tabs")),
    )


def pending_first(rows: list) -> list:
    """The building_pending steps always sign first, before the steps that always sign; each
    group keeps its order."""
    return sorted(rows, key=lambda row: row.condition != "building_pending")


def steps(version: RaFormulaVersion) -> list[Step]:
    """The version's sign-off steps in approval order (the defaults when none are stored)."""
    stored = version.signoff_steps
    if not stored:
        return default_steps(version.kind)
    return pending_first([_step(row) for row in stored if row.get("code")])


def steps_when(version: RaFormulaVersion, building_pending: bool) -> list[Step]:
    """The steps that sign an RA: the building_pending steps only when its building is new and
    waiting for approval."""
    return [row for row in steps(version) if row.condition == "always" or building_pending]


def has_pending_step(version: RaFormulaVersion) -> bool:
    """An RA on a building waiting for approval can be submitted: a step signs for it."""
    return any(row.condition == "building_pending" for row in steps(version))


def step(version: RaFormulaVersion, code: str | None) -> Step | None:
    return next((row for row in steps(version) if row.code == code), None)


def step_codes(kind: str) -> set[str]:
    """Every step code of the kind's versions (to filter the approval lists by step)."""
    codes = {step.code for step in default_steps(kind)}
    for version in db.session.scalars(db.select(RaFormulaVersion).filter_by(kind=kind)):
        codes.update(step.code for step in steps(version))
    return codes


def is_reopen(event) -> bool:
    """A sign-off event that is BCM's Reopen of a final RA: a return with no step waiting. A
    return while the RA is in approval names the step it was at (Reject). The history, My
    history, the emails, the activity log and the exports say Reopened / Rejected by this."""
    return event.action == "returned" and not event.role


def roles(version: RaFormulaVersion) -> list[dict]:
    """The version's sign-off steps as the API shows them."""
    return [row.view() for row in steps(version)]


def _fallback(kind: str, role: str) -> tuple[str, str]:
    if role in DEFAULT_ROLES.get(kind, {}):
        return DEFAULT_ROLES[kind][role]
    return role.replace("_", " ").capitalize(), ""


def role_title(version: RaFormulaVersion, role: str | None) -> str | None:
    """The step's title (e.g. "Prepared by Location Incident Coordinator (LIC)"), as monitoring
    shows it, like SCCA's."""
    if role is None:
        return None
    found = step(version, role)
    if found is not None:
        return found.label
    return _fallback(version.kind, role)[0]


def role_short(version: RaFormulaVersion, role: str | None) -> str | None:
    """The step's short name (e.g. "LIC"), as the tables show the step, like SCCA's."""
    if role is None:
        return None
    return role_label(version, role)[1] or role_title(version, role)


def role_label(version: RaFormulaVersion, role: str) -> tuple[str, str]:
    """(title, short name) of a step, e.g. ("Prepared by Location Incident Coordinator (LIC)",
    "LIC")."""
    found = step(version, role)
    if found is not None:
        return found.label, found.title
    if role == "admin":  # a review comment BCM wrote without signing a step
        return "BCM", "BCM"
    return _fallback(version.kind, role)
