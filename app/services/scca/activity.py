"""SCCA activity in the audit log (`audit_events`, events `scca.*`).

Every write to an assessment is recorded with who did it and when, next to the sign-in and
admin events, so administrators see it under Audit log > SCCA activity:

  scca.created, scca.updated (the sections and fields that changed), scca.ratings_saved,
  scca.interdependencies_saved, scca.submitted, scca.approved, scca.rejected, scca.recalled,
  scca.finalised, scca.comment_added, scca.report_downloaded.

Each row's detail keeps the reference number and application name as they were at the time.
The caller commits: the event is written in the same transaction as the change.
"""

from __future__ import annotations

from typing import Any

from ...models import SccaAssessment, User
from ..admin import audit

# Columns that the app works out itself or that track the workflow: not "edits".
IGNORED_COLUMNS = {
    "id",
    "dr_decision",
    "formula_version_id",
    "ref_no",
    "created_by_id",
    "updated_by_id",
    "created_at",
    "updated_at",
    "confidentiality_score",
    "confidentiality_weight_set",
    "integrity_score",
    "availability_score",
    "cia_score",
    "cia_level",
    "poloss_score",
    "poloss_weight_set",
    "poloss_level",
    "computed_category",
    "final_category",
    "calculated_at",
    "status",
    "pending_role",
    "submitted_at",
    "finalised_at",
}

# The editor tab each field belongs to (frontend tab values).
RESULT_FIELDS = {"override_type", "override_category", "justification", "cim_ref_no", "signoffs"}
SECTION_OF = {
    "answers": "rating",
    "interdependencies": "interdependencies",
    "recovery_values": "recovery",
    "customer_facing": "recovery",
    **dict.fromkeys(
        (
            "dr_alt_process",
            "dr_alt_process_note",
            "dr_business_accepts",
            "dr_accept_note",
            "dr_accepted_by",
        ),
        "recovery",
    ),
    **dict.fromkeys(RESULT_FIELDS, "result"),
}
SECTION_ORDER = ("details", "rating", "interdependencies", "recovery", "result")
NOTE_LIMIT = 300


def snapshot(assessment: SccaAssessment) -> dict[str, Any]:
    """What a user can edit, to compare before and after a save."""
    values: dict[str, Any] = {
        column.key: getattr(assessment, column.key)
        for column in SccaAssessment.__table__.columns
        if column.key not in IGNORED_COLUMNS
    }
    values["answers"] = sorted(
        (row.question.code, row.rating, row.justification or "") for row in assessment.answers
    )
    values["interdependencies"] = sorted(_row(row) for row in assessment.interdependencies)
    values["recovery_values"] = sorted(_row(row) for row in assessment.recovery_values)
    values["signoffs"] = sorted(
        (row.role, row.user_id, row.name, row.designation, row.sub_dir)
        for row in assessment.signoffs
    )
    return values


def _row(row) -> tuple[str, ...]:
    """A child row's own values (not its keys, which new rows don't have until saved)."""
    return tuple(
        str(getattr(row, column))
        for column in row.__table__.columns.keys()
        if column not in {"id", "assessment_id"}
    )


def log(event: str, assessment: SccaAssessment, actor: User | None, **detail: Any) -> None:
    audit.record(
        f"scca.{event}",
        actor,
        target=assessment,
        detail={
            "ref_no": assessment.ref_no,
            "application": assessment.application_name,
            **{key: value for key, value in detail.items() if value not in (None, [], "")},
        },
    )


def log_changes(
    event: str,
    assessment: SccaAssessment,
    actor: User | None,
    before: dict[str, Any],
    category_before: str | None,
) -> None:
    """Record `event` with the fields that changed since `before`; nothing if none did."""
    after = snapshot(assessment)
    fields = sorted(key for key in after if after[key] != before.get(key))
    category = assessment.final_category
    if not fields and category == category_before:
        return
    sections = {SECTION_OF.get(field, "details") for field in fields}
    log(
        event,
        assessment,
        actor,
        sections=[section for section in SECTION_ORDER if section in sections],
        fields=fields,
        category_from=category_before if category != category_before else None,
        category_to=category if category != category_before else None,
    )


def short(text: str | None) -> str | None:
    if not text:
        return None
    return text if len(text) <= NOTE_LIMIT else text[: NOTE_LIMIT - 1] + "…"
