"""The texts of an RA configuration version, with their defaults.

A version stores the texts BCM edited in RA configuration; a text left empty (NULL) uses the
default below, so versions seeded before a text existed still show one.
"""

from __future__ import annotations

from ...models import RaFormulaVersion
from ...models.ra import KIND_SIGNOFF_ROLES

# Each sign-off role's label (the heading of the sign-off box) and title (who signs it).
DEFAULT_ROLES: dict[str, dict[str, tuple[str, str]]] = {
    "head_office": {
        "prepared_by": ("Prepared by", "Location Incident Coordinator (LIC)"),
        "acknowledged_by_unit": ("Acknowledged by", "Unit Critical Business Function"),
        "reviewed_by": ("Reviewed by", "Alternate Location Incident Commander"),
        "acknowledged_by_bcm": ("Acknowledged by", "Business Continuity Management Head"),
    },
    "branch": {
        "prepared_by": ("Prepared by", "BOSM"),
        "approved_by": ("Approved by", "Branch Manager (BM)"),
        "reviewed_by": ("Reviewed by", "NRSOH"),
    },
}

HAZARD_INTRO = (
    "Identify all threats relevant to the location. Threats that are not relevant to the"
    " workplace do not need to be filled in and may be marked as Not Applicable (NA). Threats"
    ' classified as "Historical of Occurrence" must be assessed.'
)

DEFAULTS: dict[str, dict[str, str]] = {
    "head_office": {
        "type_description": "The building or work location that is assessed each RA cycle.",
        "hazard_intro": HAZARD_INTRO,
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
    },
    "branch": {
        "type_description": "The branch that is assessed each RA cycle.",
        "hazard_intro": HAZARD_INTRO,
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
)


def text(version: RaFormulaVersion, field: str) -> str | None:
    """The version's text, or its default when it was left empty."""
    value = getattr(version, field)
    if value and value.strip():
        return value
    return DEFAULTS.get(version.kind, {}).get(field)


def texts(version: RaFormulaVersion) -> dict[str, str | None]:
    return {field: text(version, field) for field in TEXT_FIELDS}


def roles(version: RaFormulaVersion) -> list[dict]:
    """The version's sign-off roles in order, each with its label and title."""
    stored = version.signoff_roles or {}
    rows = []
    for role in KIND_SIGNOFF_ROLES[version.kind]:
        label, title = DEFAULT_ROLES[version.kind][role]
        saved = stored.get(role) or {}
        rows.append(
            {
                "role": role,
                "label": (saved.get("label") or "").strip() or label,
                "title": (saved.get("title") or "").strip() or title,
            }
        )
    return rows


def role_title(version: RaFormulaVersion, role: str | None) -> str | None:
    """Who signs the role (e.g. "Location Incident Coordinator (LIC)"), as monitoring shows it."""
    if role is None:
        return None
    for row in roles(version):
        if row["role"] == role:
            return row["title"]
    return role.replace("_", " ").capitalize()


def role_label(version: RaFormulaVersion, role: str) -> tuple[str, str]:
    """(label, title) of a role, e.g. ("Prepared by", "Location Incident Coordinator (LIC)")."""
    for row in roles(version):
        if row["role"] == role:
            return row["label"], row["title"]
    return role.replace("_", " ").capitalize(), ""
