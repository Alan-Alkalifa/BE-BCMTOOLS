"""Administration > RA configuration: versions per kind (RA and RA Branch), the draft, the
four-eyes publish and the changes against the version it was copied from.

A version holds the hazards and guides, the sign-off steps, the statements and notes, the
renewal settings, the divisions, the team diagrams and the assessment windows (with the
availability of each reason for assessment). The reminder and escalation rules, the access
scope, the past disasters and the emergency places are live and not part of a version.

- Per kind one version is active, at most one is a draft, the others are retired.
- A draft starts as a full copy of the active version of its kind: hazard groups and hazards,
  rating guides, mitigation examples, risk matrix, sign-off steps, the texts, the divisions
  (same numbers), the team diagrams and the assessment windows (same keys). Only the draft can
  be edited; any edit withdraws a publish request.
- Publishing takes two people: one with `ra.config.manage` requests it, another with
  `ra.config.publish` approves it. The active version of the kind then retires.
- Assessments keep the version they were created on; new ones use the active version.
- Hazard codes are kept (events and the guidebook refer to them); a new hazard gets the next
  free code. The risk matrix is not edited here.

Every change is in the audit log: ra.config_draft_started, ra.config_changed,
ra.config_publish_requested, ra.config_publish_withdrawn, ra.config_published,
ra.config_discarded, ra.signer_default_changed.

The sign-off steps are like SCCA's: added, removed and reordered per version, each required or
optional, with who picks the signer (texts.Step). The live default and fixed signers are not
versioned: they are picked per kind and step code (signers.py).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaAssessmentWindow,
    RaFormulaVersion,
    RaHazard,
    RaHazardCategory,
    RaMitigationExample,
    RaRatingGuide,
    RaRiskMatrix,
    RaSettings,
    RaVersionDiagram,
    RaVersionDivision,
    Role,
    User,
)
from ...models.ra import (
    GUIDE_SCALES,
    REASONS,
    RENEWAL_REASON,
    REPORT_BOXES,
    TEAM_SIGNER_MODES,
)
from ...schemas.ra import (
    DivisionIn,
    DivisionUpdate,
    GuidesIn,
    HazardsIn,
    MitigationExamplesIn,
    SettingsIn,
    StepsIn,
    TextsIn,
    VersionUpdate,
)
from ...schemas.ra.window import RaWindowsIn
from ..admin import audit
from ..assessment_windows import ALL_YEAR, WINDOWS, window_errors
from . import diagrams, divisions, signers, texts
from .formula import active_version

KIND_TITLES = {"head_office": "RA", "branch": "RA Branch"}
SIGNER_MODE_NAMES = {
    "chosen": "Chosen",
    "default": "Default",
    "fixed": "Fixed",
    "lic": "The LIC",
    "licom": "The LICOM",
}


def _signer_mode_name(version: RaFormulaVersion, mode: str) -> str:
    if mode == "lic":
        return f"The {texts.team_name(version.kind, 'lic')}"
    if mode == "licom":
        return f"The {texts.team_name(version.kind, 'licom')}"
    return SIGNER_MODE_NAMES[mode]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _name(user: User | None) -> str | None:
    return (user.display_name or user.email) if user else None


def _iso(value) -> str | None:
    return value.isoformat() + "Z" if value else None


# --- listing --------------------------------------------------------------------------------


def _usage() -> dict[int, int]:
    return dict(
        db.session.execute(
            db.select(RaAssessment.formula_version_id, db.func.count()).group_by(
                RaAssessment.formula_version_id
            )
        ).all()
    )


def versions(kind: str | None = None) -> list[dict]:
    counts = _usage()
    query = db.select(RaFormulaVersion).order_by(RaFormulaVersion.id.desc())
    if kind:
        query = query.where(RaFormulaVersion.kind == kind)
    return [meta(row, counts.get(row.id, 0)) for row in db.session.scalars(query)]


def draft_version(kind: str) -> RaFormulaVersion | None:
    return db.session.scalars(
        db.select(RaFormulaVersion).filter_by(kind=kind, status="draft")
    ).first()


def meta(version: RaFormulaVersion, used_by: int | None = None) -> dict:
    if used_by is None:
        used_by = _usage().get(version.id, 0)
    return {
        "id": version.id,
        "code": version.code,
        "kind": version.kind,
        "name": version.name,
        "renewal_months": version.renewal_months,
        "status": version.status,
        "notes": version.notes,
        "based_on": version.based_on.code if version.based_on else None,
        "created_by": _name(version.created_by),
        "created_at": _iso(version.created_at),
        "requested_by": _name(version.requested_by),
        "requested_by_id": version.requested_by_id,
        "requested_at": _iso(version.requested_at),
        "published_by": _name(version.published_by),
        "published_at": _iso(version.published_at),
        "used_by": used_by,
    }


def get(code: str, kind: str | None = None) -> RaFormulaVersion:
    """A version by its code. Codes are numbered per kind (RA and RA Branch can both have
    V.4), so `kind` picks one when both have the code."""
    query = db.select(RaFormulaVersion).filter_by(code=code)
    if kind:
        query = query.filter_by(kind=kind)
    rows = list(db.session.scalars(query.order_by(RaFormulaVersion.kind)))
    if not rows:
        raise NotFound(f"No RA configuration version {code}.")
    if len(rows) > 1:
        raise ValidationFailed({"kind": f"RA and RA Branch both have {code}: send ?kind=."})
    return rows[0]


def _code_used(kind: str, code: str, exclude_id: int | None = None) -> bool:
    query = db.select(RaFormulaVersion.id).filter_by(kind=kind, code=code)
    if exclude_id is not None:
        query = query.where(RaFormulaVersion.id != exclude_id)
    return db.session.scalar(query) is not None


def _editable(version: RaFormulaVersion) -> RaFormulaVersion:
    if version.status != "draft":
        raise Conflict(f"{version.code} is {version.status}. Only the draft can be changed.")
    return version


def _changed(version: RaFormulaVersion, actor: User | None, part: str, **detail) -> None:
    """After an edit: a pending publish request is withdrawn (the approver must see the final
    content) and the change is audited."""
    withdrawn = version.requested_by_id is not None
    version.requested_by, version.requested_at = None, None
    audit.record(
        "ra.config_changed",
        actor,
        target=version,
        detail={"version": version.code, "part": part, "request_withdrawn": withdrawn, **detail},
    )


# --- draft lifecycle ------------------------------------------------------------------------


# A version's default name, with its code after it: RA HO Tools V.5, RA Branch Tools V.5.
TOOL_NAMES = {"head_office": "RA HO Tools", "branch": "RA Branch Tools"}


def _next_code(kind: str, code: str) -> str:
    """The code after `code` in its kind, as SCCA's: V.4 → V.5 (no zero padding)."""
    match = re.match(r"^(.*?)(\d+)$", code)
    base, number = (match.group(1), int(match.group(2))) if match else ("V.", 0)
    while True:
        number += 1
        candidate = f"{base}{number}"
        if not _code_used(kind, candidate):
            return candidate


def default_name(kind: str, code: str, source: RaFormulaVersion | None = None) -> str:
    """The source's name with its code swapped for the new one (RA HO Tools V.4 → V.5), as
    SCCA's, else the tool's name and the code."""
    if source is not None and source.code and source.code in (source.name or ""):
        return source.name.replace(source.code, code)
    return f"{TOOL_NAMES.get(kind, 'RA Tools')} {code}"


def start_draft(
    kind: str,
    actor: User | None,
    code: str | None = None,
    name: str | None = None,
    notes: str | None = None,
) -> RaFormulaVersion:
    if draft_version(kind) is not None:
        raise Conflict(
            f"A draft {KIND_TITLES[kind]} version already exists. Edit it, publish it or"
            " discard it."
        )
    source = active_version(kind)
    if source is None:
        raise Conflict("There is no active version to copy.")
    code = code or _next_code(kind, source.code)
    if _code_used(kind, code):
        raise ValidationFailed({"code": f"{code} is already used."})
    draft = copy_version(source, code, name or default_name(kind, code, source))
    draft.notes = notes
    draft.created_by = actor
    db.session.add(draft)
    db.session.flush()
    audit.record(
        "ra.config_draft_started",
        actor,
        target=draft,
        detail={"version": draft.code, "kind": kind, "copied_from": source.code},
    )
    db.session.commit()
    return draft


def copy_version(source: RaFormulaVersion, code: str, name: str) -> RaFormulaVersion:
    draft = RaFormulaVersion(
        code=code,
        kind=source.kind,
        name=name[:255],
        status="draft",
        is_active=False,
        based_on=source,
        renewal_months=source.renewal_months,
        signoff_steps=[dict(row) for row in source.signoff_steps] if source.signoff_steps else None,
        availability=dict(source.availability) if source.availability else None,
        **{field: getattr(source, field) for field in texts.TEXT_FIELDS},
    )
    categories = {}
    for category in source.categories:
        categories[category.id] = RaHazardCategory(
            code=category.code,
            name=category.name,
            label=category.label,
            sort_order=category.sort_order,
        )
        draft.categories.append(categories[category.id])
    for hazard in source.hazards:
        draft.hazards.append(
            RaHazard(
                category=categories[hazard.category_id],
                code=hazard.code,
                no=hazard.no,
                short_name=hazard.short_name,
                name=hazard.name,
            )
        )
    draft.guides = [
        RaRatingGuide(scale=g.scale, rating=g.rating, label=g.label, guidance=g.guidance)
        for g in source.guides
    ]
    draft.matrix = [
        RaRiskMatrix(probability=m.probability, impact=m.impact, level=m.level)
        for m in source.matrix
    ]
    draft.mitigation_examples = [
        RaMitigationExample(sort_order=e.sort_order, area=e.area, example=e.example)
        for e in source.mitigation_examples
    ]
    draft.divisions = [
        RaVersionDivision(
            ref=d.ref,
            name=d.name,
            mtd=d.mtd,
            critical_rating=d.critical_rating,
            is_active=d.is_active,
            directorate=d.directorate,
        )
        for d in source.divisions
    ]
    draft.diagrams = [
        RaVersionDiagram(
            diagram=d.diagram,
            filename=d.filename,
            content_type=d.content_type,
            width=d.width,
            height=d.height,
            size=d.size,
            sha256=d.sha256,
            data=d.data,
            updated_by_id=d.updated_by_id,
            updated_at=d.updated_at,
        )
        for d in source.diagrams
    ]
    # The same key keeps a window the same campaign across versions (its emails go once).
    draft.windows = [
        RaAssessmentWindow(
            key=w.key,
            name=w.name,
            reasons=list(w.reasons),
            starts_on=w.starts_on,
            ends_on=w.ends_on,
            grace_days=w.grace_days,
            reminder_days=list(w.reminder_days or []),
            due_by=w.due_by,
            repeat_yearly=w.repeat_yearly,
            sort_order=w.sort_order,
        )
        for w in source.windows
    ]
    return draft


def discard(version: RaFormulaVersion, actor: User | None) -> None:
    _editable(version)
    if _usage().get(version.id):
        raise Conflict("Assessments use this version, so it can't be discarded.")
    audit.record("ra.config_discarded", actor, target=version, detail={"version": version.code})
    db.session.delete(version)
    db.session.commit()


def update_meta(version: RaFormulaVersion, data: VersionUpdate, actor: User | None):
    _editable(version)
    changes = {}
    for field in data.model_fields_set:
        value = getattr(data, field)
        if field in {"name", "renewal_months"} and value is None:
            continue
        if getattr(version, field) != value:
            changes[field] = {"from": getattr(version, field), "to": value}
            setattr(version, field, value)
    if changes:
        _changed(version, actor, "version", changes=changes)
    db.session.commit()
    return version


# --- edits ----------------------------------------------------------------------------------


def _next_number(prefix: str, codes: set[str]) -> int:
    numbers = [int(code[len(prefix) :]) for code in codes if re.fullmatch(rf"{prefix}\d+", code)]
    return max(numbers, default=0) + 1


def set_hazards(version: RaFormulaVersion, data: HazardsIn, actor: User | None):
    """Hazard groups and their hazards (Type of Hazard), in order. Existing codes are kept,
    new hazards get the next free code; hazards left out are removed from the draft."""
    _editable(version)
    errors: dict[str, str] = {}
    categories = {category.code: category for category in version.categories}
    hazards = {hazard.code: hazard for hazard in version.hazards}
    seen_categories: set[str] = set()
    seen_hazards: set[str] = set()
    for c_index, category in enumerate(data.categories):
        if category.code is not None:
            if category.code not in categories:
                errors[f"categories.{c_index}.code"] = "Not a hazard group of this version."
            elif category.code in seen_categories:
                errors[f"categories.{c_index}.code"] = "Listed twice."
            seen_categories.add(category.code)
        for h_index, hazard in enumerate(category.hazards):
            if hazard.code is None:
                continue
            field = f"categories.{c_index}.hazards.{h_index}.code"
            if hazard.code not in hazards:
                errors[field] = "Not a hazard of this version."
            elif hazard.code in seen_hazards:
                errors[field] = "Listed twice."
            seen_hazards.add(hazard.code)
    if errors:
        raise ValidationFailed(errors)

    # Codes are unique per kind across versions, so a removed code is never reused for
    # another hazard (events and the guidebook refer to hazards by code).
    used_codes = set(
        db.session.scalars(
            db.select(RaHazard.code)
            .join(RaFormulaVersion, RaHazard.formula_version_id == RaFormulaVersion.id)
            .where(RaFormulaVersion.kind == version.kind)
        )
    )
    used_groups = set(
        db.session.scalars(
            db.select(RaHazardCategory.code)
            .join(RaFormulaVersion, RaHazardCategory.formula_version_id == RaFormulaVersion.id)
            .where(RaFormulaVersion.kind == version.kind)
        )
    )
    next_hazard = _next_number("H", used_codes)
    next_group = _next_number("G", used_groups)

    before = _hazard_snapshot(version)
    keep_categories = []
    keep_hazards = []
    number = 0
    for c_order, item in enumerate(data.categories, start=1):
        if item.code is not None:
            category = categories[item.code]
        else:
            category = RaHazardCategory(code=f"G{next_group:02d}")
            next_group += 1
            version.categories.append(category)
        # One name per group; the label column keeps a value until a later migration drops it.
        category.name, category.label, category.sort_order = item.name, item.name, c_order
        keep_categories.append(category)
        for hazard_item in item.hazards:
            number += 1
            if hazard_item.code is not None:
                hazard = hazards[hazard_item.code]
            else:
                hazard = RaHazard(code=f"H{next_hazard:02d}")
                next_hazard += 1
                version.hazards.append(hazard)
            hazard.category = category
            hazard.no = number
            hazard.short_name = hazard_item.short_name
            hazard.name = hazard_item.name
            keep_hazards.append(hazard)
    for hazard in list(version.hazards):
        if hazard not in keep_hazards:
            version.hazards.remove(hazard)
    db.session.flush()
    for category in list(version.categories):
        if category not in keep_categories:
            version.categories.remove(category)
    db.session.flush()
    after = _hazard_snapshot(version)
    _changed(
        version,
        actor,
        "hazards",
        added=sorted(set(after) - set(before)),
        removed=sorted(set(before) - set(after)),
    )
    db.session.commit()
    db.session.refresh(version)
    return version


def _hazard_snapshot(version: RaFormulaVersion) -> dict[str, tuple]:
    return {hazard.code: (hazard.short_name, hazard.name) for hazard in version.hazards}


def set_guides(version: RaFormulaVersion, data: GuidesIn, actor: User | None):
    """The Lampiran rating guides: for each scale sent, the guidance of ratings 1-5."""
    _editable(version)
    errors = {}
    for scale, rows in data.guides.items():
        ratings = sorted(row.rating for row in rows)
        if ratings != [1, 2, 3, 4, 5]:
            errors[f"guides.{scale}"] = "Give the guidance of each rating, 1 to 5, once."
    if errors:
        raise ValidationFailed(errors)
    existing = {(guide.scale, guide.rating): guide for guide in version.guides}
    changed = []
    for scale, rows in data.guides.items():
        for row in rows:
            guide = existing.get((scale, row.rating))
            if guide is None:
                guide = RaRatingGuide(scale=scale, rating=row.rating, guidance=row.guidance)
                version.guides.append(guide)
            if (guide.label, guide.guidance) != (row.label, row.guidance):
                changed.append(f"{scale}.{row.rating}")
            guide.label, guide.guidance = row.label, row.guidance
    if changed:
        _changed(version, actor, "guides", ratings=changed)
    db.session.commit()
    return version


def set_mitigation_examples(
    version: RaFormulaVersion, data: MitigationExamplesIn, actor: User | None
):
    _editable(version)
    version.mitigation_examples = [
        RaMitigationExample(sort_order=index, area=row.area, example=row.example)
        for index, row in enumerate(data.examples, start=1)
    ]
    _changed(version, actor, "mitigation_examples", count=len(data.examples))
    db.session.commit()
    return version


def set_steps(version: RaFormulaVersion, data: StepsIn, actor: User | None):
    """The sign-off steps in approval order, like SCCA's: added, removed, reordered and renamed;
    each required or optional (the last is always required), who picks its signer, the roles
    that may sign and its box on the Excel report."""
    _editable(version)
    errors: dict[str, str] = {}
    codes = [step.code for step in data.steps]
    if len(set(codes)) != len(codes):
        errors["steps"] = "Use each step code once."
    boxes = [step.report_box for step in data.steps if step.report_box is not None]
    if len(set(boxes)) != len(boxes):
        errors["steps"] = "Put one step in each report box."
    # The building_pending steps always sign first (texts.pending_first), so the last step is
    # the last one that always signs.
    ordered = texts.pending_first(list(data.steps))
    if not ordered[-1].mandatory:
        last = next(i for i, step in enumerate(data.steps) if step is ordered[-1])
        errors[f"steps.{last}.mandatory"] = "The last step is always required."
    if all(step.condition == "building_pending" for step in data.steps):
        errors["steps"] = "Keep at least one step that always signs."
    known = set(db.session.scalars(db.select(Role.code)))
    most = REPORT_BOXES[version.kind]
    seen_team: set[str] = set()
    for index, step in enumerate(data.steps):
        unknown = sorted(set(step.signer_roles) - known)
        if unknown:
            errors[f"steps.{index}.signer_roles"] = "Unknown roles: " + ", ".join(unknown) + "."
        if step.report_box is not None and step.report_box > most:
            errors[f"steps.{index}.report_box"] = f"The report has {most} sign-off boxes."
        if step.signer_mode in TEAM_SIGNER_MODES:
            if step.signer_mode in seen_team:
                member = step.signer_mode.upper()
                errors[f"steps.{index}.signer_mode"] = f"The {member} signs one step only."
            seen_team.add(step.signer_mode)
    if errors:
        raise ValidationFailed(errors)
    before = texts.roles(version)
    stored = [
        {
            "code": step.code,
            "label": step.label,
            "title": step.title,
            "mandatory": step.mandatory,
            "signer_mode": step.signer_mode,
            "signer_roles": list(dict.fromkeys(step.signer_roles)),
            "report_box": step.report_box,
            "condition": step.condition,
            "comments_all_tabs": step.comments_all_tabs,
        }
        for step in ordered
    ]
    version.signoff_steps = stored
    if texts.roles(version) != before:
        _changed(version, actor, "steps", before=before, after=texts.roles(version))
    db.session.commit()
    return version


def set_texts(version: RaFormulaVersion, data: TextsIn, actor: User | None):
    _editable(version)
    changes = []
    for field in data.model_fields_set:
        value = getattr(data, field)
        value = value if value and value.strip() else None
        if getattr(version, field) != value:
            changes.append(field)
            setattr(version, field, value)
    if changes:
        _changed(version, actor, "texts", fields=sorted(changes))
    db.session.commit()
    return version


# --- divisions and team diagrams -------------------------------------------------------------


def create_division(version: RaFormulaVersion, data: DivisionIn, actor: User | None):
    _editable(version)
    division = divisions.add(version, data)
    _changed(version, actor, "divisions", added=division.name)
    db.session.commit()
    return division


def update_division(version: RaFormulaVersion, ref: int, data: DivisionUpdate, actor: User | None):
    _editable(version)
    changes = divisions.change(version, ref, data)
    if not divisions.get(version, ref).directorate:
        # A division from before directorates gets one the first time it is edited.
        raise ValidationFailed({"directorate": "Choose the directorate."})
    if changes:
        _changed(
            version, actor, "divisions", changed=divisions.get(version, ref).name, changes=changes
        )
    db.session.commit()
    return divisions.get(version, ref)


def delete_division(version: RaFormulaVersion, ref: int, actor: User | None) -> None:
    _editable(version)
    name = divisions.remove(version, ref)
    _changed(version, actor, "divisions", removed=name)
    db.session.commit()


def upload_diagram(version: RaFormulaVersion, diagram: str, file, actor: User | None) -> dict:
    _editable(version)
    stored = diagrams.put(version, diagram, file, actor)
    _changed(version, actor, "diagrams", **stored)
    db.session.commit()
    return diagrams.view(version.kind, diagram, version)


def reset_diagram(version: RaFormulaVersion, diagram: str, actor: User | None) -> dict:
    """Go back to the workbook's picture in the draft."""
    _editable(version)
    removed = diagrams.clear(version, diagram)
    if removed is not None:
        _changed(version, actor, "diagrams", diagram=diagram, removed=removed)
    db.session.commit()
    return diagrams.view(version.kind, diagram, version)


# --- assessment windows ----------------------------------------------------------------------


def window_payload(row) -> dict:
    return {
        "key": row.key,
        "name": row.name,
        "reasons": list(row.reasons),
        "starts_on": row.starts_on.isoformat(),
        "ends_on": row.ends_on.isoformat(),
        "grace_days": row.grace_days,
        "reminder_days": list(row.reminder_days or []),
        "due_by": row.due_by.isoformat() if row.due_by else None,
        "repeat_yearly": row.repeat_yearly,
    }


def availability_view(version: RaFormulaVersion) -> dict[str, str]:
    """Each reason for assessment with when it can be started."""
    stored = version.availability or {}
    return {reason: WINDOWS if stored.get(reason) == WINDOWS else ALL_YEAR for reason in REASONS}


def windows_view(version: RaFormulaVersion) -> dict:
    return {
        "reasons": [{"code": code, "label": label} for code, label in REASONS.items()],
        "availability": availability_view(version),
        "windows": [window_payload(row) for row in version.windows],
    }


def set_windows(version: RaFormulaVersion, data: RaWindowsIn, actor: User | None):
    """Replace the assessment windows of the draft (and the reasons' availability, when sent).
    A window sent with its key stays the same campaign; the Annual review cut-off defaults to
    the window's end date."""
    _editable(version)
    sent = [window.model_copy() for window in data.windows]
    for window in sent:
        if RENEWAL_REASON in window.reasons and window.due_by is None:
            window.due_by = window.ends_on
        window.reminder_days = sorted(set(window.reminder_days), reverse=True)
    errors = window_errors(sent, REASONS, RENEWAL_REASON)
    keys = [window.key for window in sent if window.key]
    if len(set(keys)) != len(keys):
        errors["windows"] = "Each window once."
    if errors:
        raise ValidationFailed(errors)
    before = windows_view(version)
    if data.availability is not None:
        version.availability = {
            reason: mode for reason, mode in data.availability.items() if mode == WINDOWS
        } or None
    version.windows = []
    db.session.flush()
    ordered = sorted(enumerate(sent), key=lambda pair: (pair[1].starts_on, pair[0]))
    for sort_order, (_index, window) in enumerate(ordered):
        row = RaAssessmentWindow(
            name=window.name,
            reasons=list(window.reasons),
            starts_on=window.starts_on,
            ends_on=window.ends_on,
            grace_days=window.grace_days,
            reminder_days=list(window.reminder_days),
            due_by=window.due_by,
            repeat_yearly=window.repeat_yearly,
            sort_order=sort_order,
        )
        if window.key:
            row.key = window.key
        version.windows.append(row)
    db.session.flush()
    after = windows_view(version)
    if before != after:
        _changed(
            version,
            actor,
            "windows",
            before={k: before[k] for k in ("availability", "windows")},
            after={k: after[k] for k in ("availability", "windows")},
        )
    db.session.commit()
    return version


def problems(version: RaFormulaVersion) -> list[str]:
    found = []
    if not version.hazards:
        found.append("Add at least one hazard.")
    for scale in GUIDE_SCALES:
        ratings = sorted(g.rating for g in version.guides if g.scale == scale)
        if ratings != [1, 2, 3, 4, 5]:
            found.append(f"The {scale} guide needs ratings 1 to 5.")
    # A division removed from the draft that a building has picked from the active version since.
    live = active_version(version.kind)
    if live is not None and live.id != version.id:
        used = divisions.usage(version.kind)
        for row in live.divisions:
            if used.get(row.ref) and divisions.find(version, row.ref) is None:
                found.append(
                    f"Buildings list the division {row.name}, which this version doesn't have."
                    " Discard the draft and make it inactive instead."
                )
    for message in window_errors(list(version.windows), REASONS, RENEWAL_REASON).values():
        found.append(f"Assessment windows: {message}")
    without = sorted(
        (row.name for row in version.divisions if not (row.directorate or "").strip()),
        key=str.casefold,
    )
    if without:
        found.append(f"Choose the directorate of these divisions: {', '.join(without)}.")
    return found


# --- changes against another version ---------------------------------------------------------


def _flatten(version: RaFormulaVersion) -> dict[tuple[str, str, str], str | None]:
    """Every editable value as (part, item, field) -> value."""
    values: dict[tuple[str, str, str], str | None] = {
        ("Version", "", "Name"): version.name,
        ("Version", "", "Renewal months"): str(version.renewal_months),
    }
    for field, value in texts.texts(version).items():
        values[("Statements and notes", field, "Text")] = value
    for index, row in enumerate(texts.steps(version), start=1):
        item = row.code
        values[("Sign-off steps", item, "Order")] = str(index)
        values[("Sign-off steps", item, "Title")] = row.label
        values[("Sign-off steps", item, "Short name")] = row.title
        values[("Sign-off steps", item, "Required")] = "Yes" if row.mandatory else "No"
        values[("Sign-off steps", item, "Signer")] = _signer_mode_name(version, row.signer_mode)
        values[("Sign-off steps", item, "Who may sign")] = ", ".join(row.signer_roles) or None
        values[("Sign-off steps", item, "Report box")] = (
            str(row.report_box) if row.report_box else None
        )
    for category in version.categories:
        item = category.code
        values[("Hazard groups", item, "Name")] = category.name
    for hazard in version.hazards:
        item = hazard.code
        values[("Hazards", item, "Hazard group")] = hazard.category.code
        values[("Hazards", item, "Type of hazard")] = hazard.short_name
        values[("Hazards", item, "Full name")] = hazard.name
    for guide in version.guides:
        values[("Rating guides", f"{guide.scale} {guide.rating}", "Guidance")] = guide.guidance
    for example in version.mitigation_examples:
        item = str(example.sort_order)
        values[("Mitigation examples", item, "Area")] = example.area
        values[("Mitigation examples", item, "Example")] = example.example
    # Divisions and windows are matched by their number and key, so a rename shows as one
    # change; diff() shows their names.
    for division in version.divisions:
        item = f"#{division.ref}"
        values[("Divisions", item, "Name")] = division.name
        values[("Divisions", item, "Directorate")] = division.directorate
        values[("Divisions", item, "MTD")] = division.mtd
        values[("Divisions", item, "Critical rating")] = division.critical_rating
        values[("Divisions", item, "In use")] = "Yes" if division.is_active else "No"
    own = {row.diagram: row for row in version.diagrams}
    for code, label in diagrams.DIAGRAMS.items():
        picture = own.get(code)
        values[("Team diagrams", label, "Picture")] = (
            f"{picture.filename} ({picture.sha256[:8]})" if picture else "The workbook's picture"
        )
    for reason, mode in availability_view(version).items():
        values[("Availability", REASONS[reason], "Can be started")] = (
            "Windows only" if mode == WINDOWS else "All year"
        )
    for window in version.windows:
        item = f"@{window.key}"
        values[("Assessment windows", item, "Name")] = window.name
        values[("Assessment windows", item, "Reasons")] = ", ".join(
            REASONS.get(code, code) for code in window.reasons
        )
        values[("Assessment windows", item, "Opens on")] = window.starts_on.isoformat()
        values[("Assessment windows", item, "Closes on")] = window.ends_on.isoformat()
        values[("Assessment windows", item, "Grace days")] = str(window.grace_days)
        values[("Assessment windows", item, "Repeats every year")] = (
            "Yes" if window.repeat_yearly else "No"
        )
        values[("Assessment windows", item, "Renewals due by")] = (
            window.due_by.isoformat() if window.due_by else None
        )
        values[("Assessment windows", item, "Reminder days")] = (
            ", ".join(str(day) for day in window.reminder_days or []) or None
        )
    return values


def _item_names(*versions_: RaFormulaVersion) -> dict[str, str]:
    """The names of the divisions and windows the changes are keyed by (later versions win)."""
    names: dict[str, str] = {}
    for version in versions_:
        names.update({f"#{row.ref}": row.name for row in version.divisions})
        names.update({f"@{row.key}": row.name for row in version.windows})
    return names


def diff(version: RaFormulaVersion, other: RaFormulaVersion | None = None) -> dict:
    """What changed from `other` (default: the version it was copied from, else the active)."""
    other = other or version.based_on or active_version(version.kind)
    if other is None or other.id == version.id:
        return {"against": None, "changes": []}
    mine, theirs = _flatten(version), _flatten(other)
    names = _item_names(other, version)
    changes = []
    for key in sorted(set(mine) | set(theirs), key=lambda k: (k[0], k[1], k[2])):
        before, after = theirs.get(key), mine.get(key)
        if before != after:
            part, item, field = key
            changes.append(
                {
                    "part": part,
                    "item": names.get(item, item),
                    "field": field,
                    "from": before,
                    "to": after,
                }
            )
    return {"against": other.code, "changes": changes}


# --- publish (four eyes) --------------------------------------------------------------------


def request_publish(version: RaFormulaVersion, actor: User | None) -> RaFormulaVersion:
    _editable(version)
    found = problems(version)
    if found:
        raise ValidationFailed({"version": " ".join(found)})
    if version.requested_by_id is not None:
        raise Conflict("Publishing is already requested.")
    version.requested_by, version.requested_at = actor, _now()
    audit.record(
        "ra.config_publish_requested",
        actor,
        target=version,
        detail={"version": version.code, "changes": len(diff(version)["changes"])},
    )
    db.session.commit()
    return version


def withdraw_request(version: RaFormulaVersion, actor: User | None) -> RaFormulaVersion:
    _editable(version)
    if version.requested_by_id is None:
        raise Conflict("Publishing is not requested.")
    version.requested_by, version.requested_at = None, None
    audit.record(
        "ra.config_publish_withdrawn", actor, target=version, detail={"version": version.code}
    )
    db.session.commit()
    return version


def publish(version: RaFormulaVersion, actor: User | None) -> RaFormulaVersion:
    """The second person approves the request: the draft becomes the active version of its
    kind and the previous one retires."""
    _editable(version)
    if version.requested_by_id is None:
        raise Conflict("Request the publish first. Someone else then approves it.")
    if actor is not None and actor.id == version.requested_by_id:
        raise Forbidden("You requested this publish, so someone else must approve it.")
    found = problems(version)
    if found:
        raise ValidationFailed({"version": " ".join(found)})
    previous = active_version(version.kind)
    if previous is not None:
        previous.status, previous.is_active = "retired", False
    version.status, version.is_active = "active", True
    version.published_by, version.published_at = actor, _now()
    db.session.flush()
    divisions.follow(version)
    audit.record(
        "ra.config_published",
        actor,
        target=version,
        detail={
            "version": version.code,
            "retired": previous.code if previous else None,
            "requested_by": _name(version.requested_by),
        },
    )
    db.session.commit()
    return version


# --- reminder and escalation rules (like SCCA's) ---------------------------------------------

SETTINGS_FIELDS = (
    "reminders_enabled",
    "reminder_after_days",
    "reminder_every_days",
    "escalate_after_days",
    "extra_escalation_emails",
    "renewal_notice_days",
    "overdue_repeat_days",
    "window_start_hour",
    "window_end_hour",
    "incident_reminder_hours",
    "incident_escalate_hours",
)


def settings() -> RaSettings:
    row = db.session.scalars(db.select(RaSettings).order_by(RaSettings.id)).first()
    if row is None:
        row = RaSettings(extra_escalation_emails=[], renewal_notice_days=[90, 30, 7])
        db.session.add(row)
        db.session.flush()
    return row


def settings_view(row: RaSettings) -> dict:
    view = {field: getattr(row, field) for field in SETTINGS_FIELDS}
    view["extra_escalation_emails"] = list(row.extra_escalation_emails or [])
    view["renewal_notice_days"] = list(row.renewal_notice_days or [90, 30, 7])
    return {
        **view,
        "updated_at": _iso(row.updated_at),
        "updated_by": _name(row.updated_by),
    }


def set_settings(data: SettingsIn, actor: User | None) -> RaSettings:
    if data.escalate_after_days < data.reminder_after_days:
        raise ValidationFailed({"escalate_after_days": "Escalate on or after the first reminder."})
    if data.window_end_hour <= data.window_start_hour:
        raise ValidationFailed({"window_end_hour": "End the window after it starts."})
    if data.incident_escalate_hours < data.incident_reminder_hours:
        raise ValidationFailed(
            {"incident_escalate_hours": "Escalate on or after the first reminder."}
        )
    if any(day < 0 or day > 365 for day in data.renewal_notice_days):
        raise ValidationFailed({"renewal_notice_days": "Use 0 to 365 days."})
    row = settings()
    before = settings_view(row)
    values = data.model_dump()
    values["renewal_notice_days"] = sorted(set(values["renewal_notice_days"]), reverse=True)
    for field in SETTINGS_FIELDS:
        setattr(row, field, values[field])
    row.updated_by = actor
    db.session.flush()
    after = settings_view(row)
    changed = {
        key: {"from": before[key], "to": after[key]}
        for key in SETTINGS_FIELDS
        if before[key] != after[key]
    }
    if changed:
        audit.record("ra.settings_updated", actor, target=row, detail={"changed": changed})
    db.session.commit()
    return row


# --- live default and fixed signers (RA configuration > Sign-off steps) ---------------------


def _user_view(user: User | None) -> dict | None:
    if user is None:
        return None
    return {
        "id": user.id,
        "display_name": user.display_name,
        "email": user.email,
        "job_title": user.job_title,
        "department": user.department,
    }


def signer_steps(kind: str) -> list[dict]:
    """The default and fixed steps of the kind's active and draft versions, with their live
    signer."""
    live = signers.live_signers(kind)
    rows: dict[str, dict] = {}
    for version in filter(None, (active_version(kind), draft_version(kind))):
        for step in texts.steps(version):
            if step.signer_mode not in ("default", "fixed"):
                continue
            entry = rows.setdefault(
                step.code,
                {
                    "code": step.code,
                    "label": step.label,
                    "title": step.title,
                    "signer_mode": step.signer_mode,
                    "signer_roles": list(step.signer_roles),
                    "versions": [],
                },
            )
            entry["versions"].append({"code": version.code, "status": version.status})
            setting = live.get(step.code)
            user = setting.user if setting else None
            entry["signer"] = _user_view(user)
            entry["problem"] = signers.step_problem(step, user, kind) if user else None
            entry["updated_by"] = _name(setting.updated_by) if setting else None
            entry["updated_at"] = _iso(setting.updated_at) if setting else None
    return list(rows.values())


def set_signer(kind: str, step_code: str, user_id: int | None, actor: User | None) -> dict:
    """Pick (or clear) the live default or fixed signer of a step. Saved at once; applies to
    every version of the kind."""
    steps = {row["code"]: row for row in signer_steps(kind)}
    if step_code not in steps:
        raise ValidationFailed(
            {"step": "Not a default or fixed step of the active or draft version."}
        )
    user = db.session.get(User, user_id) if user_id is not None else None
    if user_id is not None and user is None:
        raise ValidationFailed({"user_id": "Unknown user."})
    if user is not None:
        for version in filter(None, (active_version(kind), draft_version(kind))):
            step = texts.step(version, step_code)
            if step is None or step.signer_mode not in ("default", "fixed"):
                continue
            problem = signers.step_problem(step, user, kind)
            if problem:
                raise ValidationFailed({"user_id": problem})
    previous = signers.live_signer(kind, step_code)
    signers.set_live_signer(kind, step_code, user, actor)
    audit.record(
        "ra.signer_default_changed",
        actor,
        detail={
            "kind": kind,
            "step": step_code,
            "mode": steps[step_code]["signer_mode"],
            "from": _name(previous),
            "to": _name(user),
        },
    )
    db.session.commit()
    return {row["code"]: row for row in signer_steps(kind)}[step_code]


# --- live comments on every tab, per step (RA configuration > Sign-off steps) ---------------


def comment_steps(kind: str) -> list[dict]:
    """Every step of the kind's active and draft versions with its live *Comments on every
    tab* (as SCCA's)."""
    rows: dict[str, dict] = {}
    for version in filter(None, (active_version(kind), draft_version(kind))):
        for step in texts.steps(version):
            entry = rows.setdefault(
                step.code,
                {"code": step.code, "label": step.label, "title": step.title, "versions": []},
            )
            entry["versions"].append({"code": version.code, "status": version.status})
            entry["comments_all_tabs"] = signers.comments_all_tabs(kind, step)
    return list(rows.values())


def set_comment_step(kind: str, step_code: str, value: bool, actor: User | None) -> dict:
    """Turn the live *Comments on every tab* of a step on or off: saved at once, it applies to
    every RA of the kind in approval, on any version."""
    steps = {row["code"]: row for row in comment_steps(kind)}
    if step_code not in steps:
        raise ValidationFailed({"step": "Not a step of the active or draft version."})
    before = steps[step_code]["comments_all_tabs"]
    signers.set_comments_all_tabs(kind, step_code, value, actor)
    audit.record(
        "ra.step_settings_changed",
        actor,
        detail={"kind": kind, "step": step_code, "comments_all_tabs": [before, value]},
    )
    db.session.commit()
    return {row["code"]: row for row in comment_steps(kind)}[step_code]
