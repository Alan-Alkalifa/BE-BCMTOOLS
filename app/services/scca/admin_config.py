"""Administration > SCCA configuration: versions, the draft, four-eyes publish, impact and diff.

- One version is active, at most one is a draft, the others are retired.
- A draft starts as a full copy of the active version (questions, guides, formula, standards,
  lists, steps, notes). Only the draft can be edited; any edit withdraws a publish request.
- Publishing takes two people: one with `scca.config.manage` requests it, another with
  `scca.config.publish` approves it. The active version then retires.
- SCCAs keep the version they were created on; a draft SCCA can move to the active version
  (assessments.move_version).
- Category codes are fixed (Critical ... Other): their labels, colours and order can change.

Every change is in the audit log: scca.config_draft_started, scca.config_changed,
scca.config_publish_requested, scca.config_publish_withdrawn, scca.config_published,
scca.config_discarded, scca.signer_changed.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace as Row

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Role,
    SccaAssessment,
    SccaAssessmentWindow,
    SccaCategoryMatrix,
    SccaFormulaVersion,
    SccaLevelThreshold,
    SccaListItem,
    SccaQuestion,
    SccaQuestionOption,
    SccaRatingNote,
    SccaRecoveryStandard,
    SccaSignoffStep,
    SccaWeight,
    User,
)
from ...models.scca import AVAILABILITY, CATEGORIES, LIST_CODES
from ...schemas.scca.config import (
    DrIn,
    FormulaIn,
    ListIn,
    NotesIn,
    QuestionsIn,
    StepsIn,
    VersionUpdate,
    WindowsIn,
)
from ..admin import audit
from ..assessment_windows import window_errors
from . import config as scca_config
from . import dr, signers
from .calculator import DIMENSIONS, calculate
from .formula import active_version, draft_version, load_config

TOLERANCE = Decimal("0.0005")
LEVELS = (1, 2, 3, 4, 5)
SCOPE = re.compile(r"^(CIA|[CIAP]|[CIAP]:TYPE0|[CIAP]:[CIAP]\d+=5)$")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _name(user: User | None) -> str | None:
    return (user.display_name or user.email) if user else None


# --- listing --------------------------------------------------------------------------------


def versions() -> list[dict]:
    counts = dict(
        db.session.execute(
            db.select(SccaAssessment.formula_version_id, db.func.count()).group_by(
                SccaAssessment.formula_version_id
            )
        ).all()
    )
    rows = db.session.scalars(
        db.select(SccaFormulaVersion).order_by(SccaFormulaVersion.id.desc())
    ).all()
    return [meta(row, counts.get(row.id, 0)) for row in rows]


def meta(version: SccaFormulaVersion, used_by: int | None = None) -> dict:
    if used_by is None:
        used_by = db.session.scalar(
            db.select(db.func.count())
            .select_from(SccaAssessment)
            .where(SccaAssessment.formula_version_id == version.id)
        )

    def iso(value):
        return value.isoformat() + "Z" if value else None

    return {
        "id": version.id,
        "code": version.code,
        "name": version.name,
        "status": version.status,
        "notes": version.notes,
        "renewal_months": version.renewal_months,
        "based_on": version.based_on.code if version.based_on else None,
        "created_by": _name(version.created_by),
        "created_at": iso(version.created_at),
        "requested_by": _name(version.requested_by),
        "requested_by_id": version.requested_by_id,
        "requested_at": iso(version.requested_at),
        "published_by": _name(version.published_by),
        "published_at": iso(version.published_at),
        "used_by": used_by,
    }


def get(code: str) -> SccaFormulaVersion:
    row = db.session.scalars(db.select(SccaFormulaVersion).filter_by(code=code)).first()
    if row is None:
        from werkzeug.exceptions import NotFound

        raise NotFound(f"No configuration version {code}.")
    return row


def _editable(version: SccaFormulaVersion) -> SccaFormulaVersion:
    if version.status != "draft":
        raise Conflict(f"{version.code} is {version.status}. Only the draft can be changed.")
    return version


def _changed(version: SccaFormulaVersion, actor: User | None, part: str, **detail) -> None:
    """After an edit: a pending publish request is withdrawn (the approver must see the
    final content), the cache is dropped, and the change is audited."""
    withdrawn = version.requested_by_id is not None
    version.requested_by, version.requested_at = None, None
    scca_config.forget()
    audit.record(
        "scca.config_changed",
        actor,
        target=version,
        detail={"version": version.code, "part": part, "request_withdrawn": withdrawn, **detail},
    )


# --- draft lifecycle ------------------------------------------------------------------------


def _next_code(code: str) -> str:
    match = re.match(r"^(.*?)(\d+)$", code)
    base, number = (match.group(1), int(match.group(2))) if match else (f"{code}.", 0)
    while True:
        number += 1
        candidate = f"{base}{number}"
        if not db.session.scalar(db.select(SccaFormulaVersion.id).filter_by(code=candidate)):
            return candidate


def start_draft(
    actor: User | None, code: str | None = None, name: str | None = None, notes: str | None = None
) -> SccaFormulaVersion:
    if draft_version() is not None:
        raise Conflict("A draft version already exists. Edit it, publish it or discard it.")
    source = active_version()
    if source is None:
        raise Conflict("There is no active version to copy.")
    code = code or _next_code(source.code)
    if db.session.scalar(db.select(SccaFormulaVersion.id).filter_by(code=code)):
        raise ValidationFailed({"code": f"{code} is already used."})
    draft = copy_version(source, code, name or source.name.replace(source.code, code))
    draft.notes = notes
    draft.created_by = actor
    db.session.add(draft)
    db.session.flush()
    audit.record(
        "scca.config_draft_started",
        actor,
        target=draft,
        detail={"version": draft.code, "copied_from": source.code},
    )
    db.session.commit()
    return draft


def copy_version(source: SccaFormulaVersion, code: str, name: str) -> SccaFormulaVersion:
    draft = SccaFormulaVersion(
        code=code,
        name=name[:255],
        status="draft",
        renewal_months=source.renewal_months,
        based_on=source,
    )
    draft.questions = [
        SccaQuestion(
            dimension=q.dimension,
            code=q.code,
            sort_order=q.sort_order,
            component=q.component,
            label=q.label,
            question=q.question,
            options=[
                SccaQuestionOption(rating=o.rating, label=o.label, guidance=o.guidance)
                for o in q.options
            ],
        )
        for q in source.questions
    ]
    draft.weights = [SccaWeight(scope=w.scope, key=w.key, weight=w.weight) for w in source.weights]
    draft.thresholds = [
        SccaLevelThreshold(kind=t.kind, level=t.level, min_score=t.min_score)
        for t in source.thresholds
    ]
    draft.matrix = [
        SccaCategoryMatrix(cia_level=m.cia_level, poloss_level=m.poloss_level, category=m.category)
        for m in source.matrix
    ]
    draft.recovery_standards = [
        SccaRecoveryStandard(
            category=s.category,
            sort_order=s.sort_order,
            mtd=s.mtd,
            rto=s.rto,
            uptime=s.uptime,
            mtd_from_h=s.mtd_from_h,
            mtd_to_h=s.mtd_to_h,
            rto_from_h=s.rto_from_h,
            rto_to_h=s.rto_to_h,
            uptime_min_pct=s.uptime_min_pct,
            ha=s.ha,
            dr_capacity=s.dr_capacity,
            dr_type=s.dr_type,
            rpo=s.rpo,
        )
        for s in source.recovery_standards
    ]
    draft.list_items = [
        SccaListItem(
            list=i.list,
            code=i.code,
            label=i.label,
            report_text=i.report_text,
            sort_order=i.sort_order,
            active=i.active,
            attrs=dict(i.attrs or {}),
        )
        for i in source.list_items
    ]
    draft.steps = [
        SccaSignoffStep(
            code=s.code,
            sort_order=s.sort_order,
            title=s.title,
            short=s.short,
            mandatory=s.mandatory,
            signer_mode=s.signer_mode,
            signer_roles=list(s.signer_roles or []),
            excel_box=s.excel_box,
            comments_all_tabs=s.comments_all_tabs,
        )
        for s in source.steps
    ]
    draft.rating_notes = [
        SccaRatingNote(kind=n.kind, sort_order=n.sort_order, params=dict(n.params or {}))
        for n in source.rating_notes
    ]
    draft.dr_config = dr.config_of(source)
    draft.windows = [
        SccaAssessmentWindow(
            key=w.key,
            name=w.name,
            reasons=list(w.reasons or []),
            starts_on=w.starts_on,
            ends_on=w.ends_on,
            grace_days=w.grace_days or 0,
            reminder_days=list(w.reminder_days or []),
            due_by=w.due_by,
            repeat_yearly=bool(w.repeat_yearly),
            sort_order=w.sort_order,
        )
        for w in source.windows
    ]
    return draft


def discard(version: SccaFormulaVersion, actor: User | None) -> None:
    _editable(version)
    used = db.session.scalar(
        db.select(db.func.count())
        .select_from(SccaAssessment)
        .where(SccaAssessment.formula_version_id == version.id)
    )
    if used:
        raise Conflict("SCCAs use this version, so it can't be discarded.")
    audit.record("scca.config_discarded", actor, target=version, detail={"version": version.code})
    db.session.delete(version)
    scca_config.forget()
    db.session.commit()


def update_meta(version: SccaFormulaVersion, data: VersionUpdate, actor: User | None):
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


def _check_attrs(name: str, attrs: dict, prefix: str, errors: dict) -> dict:
    allowed = scca_config.LIST_ATTRS.get(name, {})
    clean = {}
    for key, value in attrs.items():
        kind = allowed.get(key)
        if kind is None:
            errors[f"{prefix}.attrs.{key}"] = "Not a rule of this list."
            continue
        if value is None:
            clean[key] = None
        elif kind is bool and isinstance(value, bool):
            clean[key] = value
        elif kind is int and isinstance(value, int) and not isinstance(value, bool):
            clean[key] = value
        elif kind is float and isinstance(value, int | float) and not isinstance(value, bool):
            clean[key] = value
        elif kind is str and isinstance(value, str):
            clean[key] = value[:32]
        else:
            errors[f"{prefix}.attrs.{key}"] = f"Must be a {kind.__name__}."
    return clean


def set_list(version: SccaFormulaVersion, name: str, data: ListIn, actor: User | None):
    _editable(version)
    if name not in LIST_CODES:
        raise ValidationFailed({"list": "Unknown list."})
    errors: dict[str, str] = {}
    codes = [item.code for item in data.items]
    duplicates = sorted({code for code in codes if codes.count(code) > 1})
    if duplicates:
        errors["items"] = "Duplicate codes: " + ", ".join(duplicates) + "."
    if name == "category" and sorted(codes) != sorted(CATEGORIES):
        errors["items"] = "The category codes are fixed: " + ", ".join(CATEGORIES) + "."
    if name == "category" and not all(item.active for item in data.items):
        errors["items"] = "Every category stays active."
    if not any(item.active for item in data.items):
        errors["items"] = "Keep at least one active item."
    old = {row.code: row for row in version.list_items if row.list == name}
    # A code an SCCA of an earlier version stores can't disappear from its list: retire it.
    based = version.based_on
    published = {row.code for row in (based.list_items if based else []) if row.list == name}
    for code in sorted(published - set(codes)):
        if "items" not in errors:
            errors["items"] = f"{code} is in the published version. Make it inactive instead."
    items = []
    for index, item in enumerate(data.items):
        attrs = _check_attrs(name, item.attrs, f"items.{index}", errors)
        items.append((index, item, attrs))
    if name == "assessment_reason":
        renewal = [item.code for _i, item, attrs in items if attrs.get("renewal") and item.active]
        if len(renewal) != 1:
            errors["items"] = "Mark exactly one active reason as the renewal reason."
        for index, _item, attrs in items:
            mode = attrs.get("availability")
            if mode is not None and mode not in AVAILABILITY:
                errors[f"items.{index}.attrs.availability"] = "All year or Windows only."
    if errors:
        raise ValidationFailed(errors)

    before = [_item_view(row) for row in sorted(old.values(), key=lambda r: r.sort_order)]
    version.list_items = [row for row in version.list_items if row.list != name]
    db.session.flush()
    for index, item, attrs in items:
        version.list_items.append(
            SccaListItem(
                list=name,
                code=item.code,
                label=item.label,
                report_text=item.report_text or None,
                sort_order=index,
                active=item.active,
                attrs=attrs,
            )
        )
    after = [_item_view(row) for row in version.list_items if row.list == name]
    if before != after:
        _changed(version, actor, f"list:{name}", before=before, after=after)
    db.session.commit()
    return version


def _item_view(row: SccaListItem) -> dict:
    return {
        "code": row.code,
        "label": row.label,
        "report_text": row.report_text,
        "active": bool(row.active),
        "attrs": dict(row.attrs or {}),
    }


def set_questions(version: SccaFormulaVersion, data: QuestionsIn, actor: User | None):
    """Texts, guides and the allowed ratings of the questions. The question codes are fixed
    (the formula's weights refer to them)."""
    _editable(version)
    existing = {q.code: q for q in version.questions}
    sent = {q.code: q for q in data.questions}
    errors: dict[str, str] = {}
    if set(sent) != set(existing) or len(sent) != len(data.questions):
        errors["questions"] = "Send every question once: " + ", ".join(existing) + "."
    for index, item in enumerate(data.questions):
        ratings = [o.rating for o in item.options]
        if len(set(ratings)) != len(ratings):
            errors[f"questions.{index}.options"] = "Each rating once."
    if errors:
        raise ValidationFailed(errors)
    changes = []
    for item in data.questions:
        row = existing[item.code]
        before = _question_view(row)
        row.component, row.label, row.question = item.component, item.label, item.question
        options = {o.rating: o for o in row.options}
        keep = []
        for option in item.options:
            current = options.get(option.rating) or SccaQuestionOption(rating=option.rating)
            current.label, current.guidance = option.label, option.guidance
            keep.append(current)
        row.options = sorted(keep, key=lambda o: -o.rating)
        after = _question_view(row)
        if before != after:
            changes.append({"code": item.code, "before": before, "after": after})
    if changes:
        _changed(version, actor, "questions", changes=changes)
    db.session.commit()
    return version


def _question_view(row: SccaQuestion) -> dict:
    return {
        "component": row.component,
        "label": row.label,
        "question": row.question,
        "options": [
            {"rating": o.rating, "label": o.label, "guidance": o.guidance}
            for o in sorted(row.options, key=lambda o: -o.rating)
        ],
    }


def set_steps(version: SccaFormulaVersion, data: StepsIn, actor: User | None):
    _editable(version)
    errors: dict[str, str] = {}
    codes = [step.code for step in data.steps]
    if len(set(codes)) != len(codes):
        errors["steps"] = "Each step code once."
    boxes = [step.excel_box for step in data.steps if step.excel_box is not None]
    if len(set(boxes)) != len(boxes):
        errors["steps"] = "Each Excel box (1-8) holds one step."
    if not data.steps[-1].mandatory:
        errors[f"steps.{len(data.steps) - 1}.mandatory"] = "The last step is always required."
    known = set(db.session.scalars(db.select(Role.code)))
    for index, step in enumerate(data.steps):
        unknown = sorted(set(step.signer_roles) - known)
        if unknown:
            errors[f"steps.{index}.signer_roles"] = "Unknown roles: " + ", ".join(unknown) + "."
    if errors:
        raise ValidationFailed(errors)
    before = [_step_view(row) for row in version.steps]
    version.steps = []
    db.session.flush()
    for index, step in enumerate(data.steps):
        version.steps.append(
            SccaSignoffStep(
                code=step.code,
                sort_order=index,
                title=step.title,
                short=step.short,
                mandatory=step.mandatory,
                signer_mode=step.signer_mode,
                signer_roles=list(dict.fromkeys(step.signer_roles)),
                excel_box=step.excel_box,
                comments_all_tabs=step.comments_all_tabs,
            )
        )
    after = [_step_view(row) for row in version.steps]
    if before != after:
        _changed(version, actor, "steps", before=before, after=after)
    db.session.commit()
    return version


def _step_view(row: SccaSignoffStep) -> dict:
    return {
        "code": row.code,
        "title": row.title,
        "short": row.short,
        "mandatory": bool(row.mandatory),
        "signer_mode": row.signer_mode,
        "signer_roles": list(row.signer_roles or []),
        "excel_box": row.excel_box,
        "comments_all_tabs": bool(row.comments_all_tabs),
    }


def _window_errors(windows, reasons: dict[str, str], annual: str | None) -> dict[str, str]:
    """Checks of a list of windows (`WindowIn` or rows): known reasons, dates, cut-off, names,
    and no two windows of the same reason on the same day (a yearly window counted in every
    year it runs)."""
    from .windows import spans

    errors: dict[str, str] = {}
    names = [w.name.strip().casefold() for w in windows]
    years = [w.starts_on.year for w in windows] + [w.ends_on.year for w in windows]
    first, last = (min(years), max(years) + 1) if years else (0, 0)
    for index, window in enumerate(windows):
        prefix = f"windows.{index}"
        unknown = [code for code in window.reasons if code not in reasons]
        if unknown:
            errors[f"{prefix}.reasons"] = "Unknown reasons: " + ", ".join(unknown) + "."
        if len(set(window.reasons)) != len(window.reasons):
            errors[f"{prefix}.reasons"] = "Each reason once."
        if window.ends_on < window.starts_on:
            errors[f"{prefix}.ends_on"] = "The end date is on or after the start date."
        elif getattr(window, "repeat_yearly", False) and (
            (window.ends_on - window.starts_on).days >= 365
        ):
            errors[f"{prefix}.ends_on"] = "A window that repeats every year is shorter than a year."
        if names.count(names[index]) > 1:
            errors[f"{prefix}.name"] = "Each window name once."
        if any(day < 1 or day > 365 for day in window.reminder_days or []):
            errors[f"{prefix}.reminder_days"] = "Days before the end: 1 to 365."
        if annual and annual in window.reasons and window.due_by is None:
            errors[f"{prefix}.due_by"] = "An Annual review window needs the due-by cut-off."
        mine = spans(window, first, last)
        for other_index in range(index):
            other = windows[other_index]
            shared = [code for code in window.reasons if code in other.reasons]
            if shared and any(
                start <= other_end and other_start <= end
                for start, end in mine
                for other_start, other_end in spans(other, first, last)
            ):
                labels = ", ".join(reasons.get(code, code) for code in shared)
                errors[f"{prefix}.starts_on"] = (
                    f"Overlaps {other.name} for {labels}. Windows of the same reason can't overlap."
                )
    return errors


def _reason_labels(version: SccaFormulaVersion) -> tuple[dict[str, str], str | None]:
    cfg = scca_config.Config(version)
    items = cfg.items("assessment_reason", active_only=False)
    annual = next((i.code for i in items if i.attrs.get("renewal")), None)
    return {i.code: i.label for i in items}, annual


def set_windows(version: SccaFormulaVersion, data: WindowsIn, actor: User | None):
    """Replace the assessment windows of the draft. A window sent with its key stays the same
    campaign; the Annual review cut-off defaults to the window's end date."""
    _editable(version)
    windows = [w.model_copy() for w in data.windows]
    reasons, annual = _reason_labels(version)
    for window in windows:
        if annual and annual in window.reasons and window.due_by is None:
            window.due_by = window.ends_on
        window.reminder_days = sorted(set(window.reminder_days), reverse=True)
    errors = _window_errors(windows, reasons, annual)
    keys = [w.key for w in windows if w.key]
    if len(set(keys)) != len(keys):
        errors["windows"] = "Each window once."
    if errors:
        raise ValidationFailed(errors)
    before = [scca_config.window_payload(row) for row in version.windows]
    version.windows = []
    db.session.flush()
    ordered = sorted(enumerate(windows), key=lambda pair: (pair[1].starts_on, pair[0]))
    for sort_order, (_index, window) in enumerate(ordered):
        row = SccaAssessmentWindow(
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
    after = [scca_config.window_payload(row) for row in version.windows]
    if before != after:
        _changed(version, actor, "windows", before=before, after=after)
    db.session.commit()
    return version


def set_formula(version: SccaFormulaVersion, data: FormulaIn, actor: User | None):
    _editable(version)
    sent = data.model_fields_set
    errors: dict[str, str] = {}
    questions = {
        dim: [q.code for q in version.questions if q.dimension == dim] for dim in DIMENSIONS
    }
    if "weights" in sent and data.weights is not None:
        errors.update(_weight_errors(data.weights, questions))
    if "thresholds" in sent and data.thresholds is not None:
        errors.update(_threshold_errors(data.thresholds))
    if "matrix" in sent and data.matrix is not None:
        cells = {(m.cia_level, m.poloss_level) for m in data.matrix}
        if len(cells) != 25 or len(data.matrix) != 25:
            errors["matrix"] = "Fill each of the 25 cells once."
    if "recovery_standards" in sent and data.recovery_standards is not None:
        categories = [s.category for s in data.recovery_standards]
        if sorted(categories) != sorted(CATEGORIES):
            errors["recovery_standards"] = "One standard per category."
        lists = {
            name: {item.code for item in version.list_items if item.list == name}
            for name in ("rpo", "ha", "dr_type")
        }
        for index, s in enumerate(data.recovery_standards):
            for low, high in (("mtd_from_h", "mtd_to_h"), ("rto_from_h", "rto_to_h")):
                a, b = getattr(s, low), getattr(s, high)
                if a is not None and b is not None and a > b:
                    errors[f"recovery_standards.{index}.{high}"] = "Must not be below 'from'."
            for field, label in (("rpo", "RPO"), ("ha", "HA (Prod / DR)"), ("dr_type", "DR type")):
                value = getattr(s, field)
                if value and value not in lists[field]:
                    errors[f"recovery_standards.{index}.{field}"] = (
                        f"Pick a {label} from the version's {label} list."
                    )
    if errors:
        raise ValidationFailed(errors)

    before = _formula_view(version)
    # Rows are unique per version: remove the old ones before adding the new ones.
    for part in ("weights", "thresholds", "matrix", "recovery_standards"):
        if getattr(data, part) is not None:
            setattr(version, part, [])
    db.session.flush()
    if data.weights is not None:
        version.weights = [
            SccaWeight(scope=w.scope, key=w.key, weight=Decimal(str(w.weight)))
            for w in data.weights
        ]
    if data.thresholds is not None:
        version.thresholds = [
            SccaLevelThreshold(kind=t.kind, level=t.level, min_score=Decimal(str(t.min_score)))
            for t in data.thresholds
        ]
    if data.matrix is not None:
        version.matrix = [
            SccaCategoryMatrix(
                cia_level=m.cia_level, poloss_level=m.poloss_level, category=m.category
            )
            for m in data.matrix
        ]
    if data.recovery_standards is not None:
        order = {category: index + 1 for index, category in enumerate(CATEGORIES)}

        def dec(value):
            return None if value is None else Decimal(str(value))

        version.recovery_standards = [
            SccaRecoveryStandard(
                category=s.category,
                sort_order=order[s.category],
                mtd=s.mtd,
                rto=s.rto,
                uptime=s.uptime,
                mtd_from_h=dec(s.mtd_from_h),
                mtd_to_h=dec(s.mtd_to_h),
                rto_from_h=dec(s.rto_from_h),
                rto_to_h=dec(s.rto_to_h),
                uptime_min_pct=dec(s.uptime_min_pct),
                ha=s.ha or None,
                dr_capacity=_percent_text(s.dr_capacity),
                dr_type=s.dr_type or None,
                rpo=s.rpo or None,
            )
            for s in sorted(data.recovery_standards, key=lambda s: order[s.category])
        ]
    db.session.flush()
    after = _formula_view(version)
    if before != after:
        parts = sorted(key for key in after if before[key] != after[key])
        _changed(
            version,
            actor,
            "formula",
            parts=parts,
            before={key: before[key] for key in parts},
            after={key: after[key] for key in parts},
        )
    db.session.commit()
    return version


def _questions(version: SccaFormulaVersion) -> dict[str, list[str]]:
    return {dim: [q.code for q in version.questions if q.dimension == dim] for dim in DIMENSIONS}


def _weight_errors(weights, questions) -> dict[str, str]:
    errors = {}
    scopes: dict[str, dict[str, Decimal]] = {}
    for index, w in enumerate(weights):
        if not SCOPE.match(w.scope):
            errors[f"weights.{index}.scope"] = "Use CIA, a dimension (C), D:TYPE0 or D:<code>=5."
            continue
        if w.key in scopes.setdefault(w.scope, {}):
            errors[f"weights.{index}.key"] = f"{w.key} is twice in {w.scope}."
        scopes[w.scope][w.key] = Decimal(str(w.weight))
    for scope, values in scopes.items():
        dim = scope.split(":")[0]
        expected = list(DIMENSIONS[:3]) if scope == "CIA" else questions.get(dim, [])
        if scope != "CIA" and ":" in scope and not scope.endswith("TYPE0"):
            trigger = scope.split(":")[1].split("=")[0]
            if trigger not in questions.get(dim, []):
                errors[f"weights.{scope}"] = f"{trigger} is not a {dim} question."
        if sorted(values) != sorted(expected):
            errors[f"weights.{scope}"] = f"Give a weight for each of {', '.join(expected)}."
        elif abs(sum(values.values()) - 1) > TOLERANCE:
            errors[f"weights.{scope}"] = f"The weights add up to {sum(values.values())}, not 1."
    for dim in DIMENSIONS:
        if dim not in scopes and f"{dim}:TYPE0" not in scopes:
            errors[f"weights.{dim}"] = f"{dim} needs a weight set ({dim} or {dim}:TYPE0)."
        if dim in scopes and any(s.startswith(f"{dim}:") for s in scopes):
            errors[f"weights.{dim}"] = f"Use either {dim} or {dim}:TYPE0 sets, not both."
    if "CIA" not in scopes:
        errors["weights.CIA"] = "Give the CIA mix (C, I and A)."
    return errors


def _threshold_errors(thresholds) -> dict[str, str]:
    errors = {}
    for kind in ("CIA", "POLOSS"):
        rows = {t.level: Decimal(str(t.min_score)) for t in thresholds if t.kind == kind}
        if sorted(rows) != list(LEVELS) or len([t for t in thresholds if t.kind == kind]) != 5:
            errors[f"thresholds.{kind}"] = "Give a minimum score for each level 1 to 5."
            continue
        if rows[1] != 0:
            errors[f"thresholds.{kind}"] = "Level 1 starts at 0."
        elif any(rows[level] <= rows[level - 1] for level in LEVELS[1:]):
            errors[f"thresholds.{kind}"] = "Each level needs a higher minimum than the one below."
    return errors


def _formula_view(version: SccaFormulaVersion) -> dict:
    data = scca_config.payload(version)
    return {key: data[key] for key in ("weights", "thresholds", "matrix", "recovery_standards")}


def set_dr(version: SccaFormulaVersion, data: DrIn, actor: User | None):
    """Save the DR decision tab: settings, DR type catalogue and system characteristics."""
    _editable(version)
    sent = data.model_dump()
    before = dr.config_of(version)
    merged = {
        "settings": {**before["settings"], **(sent.get("settings") or {})},
        "catalogue": sent["catalogue"] if data.catalogue is not None else before["catalogue"],
        "characteristics": (
            {**before["characteristics"], **sent["characteristics"]}
            if data.characteristics is not None
            else before["characteristics"]
        ),
    }
    categories = scca_config.for_version(version).codes("category", active_only=False)
    dr.raise_if_invalid(merged, categories)
    after = dr.clean(merged)
    if after != before:
        version.dr_config = after
        _changed(version, actor, "dr", before=before, after=after)
    db.session.commit()
    return version


def set_notes(version: SccaFormulaVersion, data: NotesIn, actor: User | None):
    _editable(version)
    codes = {q.code for q in version.questions}
    errors = {}
    for index, note in enumerate(data.notes):
        refs = [note.params.get("question"), *(note.params.get("then") or [])]
        unknown = [str(ref) for ref in refs if ref is not None and ref not in codes]
        if note.params.get("question") is None:
            errors[f"notes.{index}.params.question"] = "Pick the question."
        elif unknown:
            errors[f"notes.{index}.params"] = "Unknown questions: " + ", ".join(unknown) + "."
        if note.kind == "follows":
            rating = note.params.get("rating")
            if not isinstance(rating, int) or not 1 <= rating <= 5:
                errors[f"notes.{index}.params.rating"] = "Pick a rating from 1 to 5."
            if not note.params.get("then"):
                errors[f"notes.{index}.params.then"] = "Pick the questions that follow."
        if note.kind == "i4":
            bands = note.params.get("from")
            if (
                not isinstance(bands, list)
                or len(bands) != 4
                or not all(isinstance(b, int | float) for b in bands)
                or sorted(bands) != bands
            ):
                errors[f"notes.{index}.params.from"] = "Give 4 rising counts (for ratings 2-5)."
    if errors:
        raise ValidationFailed(errors)
    before = [{"kind": n.kind, "params": dict(n.params or {})} for n in version.rating_notes]
    version.rating_notes = [
        SccaRatingNote(kind=note.kind, sort_order=index, params=note.params)
        for index, note in enumerate(data.notes)
    ]
    after = [{"kind": n.kind, "params": n.params} for n in data.notes]
    if before != after:
        _changed(version, actor, "notes", before=before, after=after)
    db.session.commit()
    return version


# --- checks, impact, diff -------------------------------------------------------------------


def problems(version: SccaFormulaVersion) -> list[str]:
    """What must be fixed before `version` can be published."""
    found: list[str] = []
    questions = {
        dim: [q.code for q in version.questions if q.dimension == dim] for dim in DIMENSIONS
    }
    for message in _weight_errors(
        [Row(scope=w.scope, key=w.key, weight=float(w.weight)) for w in version.weights],
        questions,
    ).values():
        found.append(f"Formula: {message}")
    for message in _threshold_errors(
        [Row(kind=t.kind, level=t.level, min_score=float(t.min_score)) for t in version.thresholds]
    ).values():
        found.append(f"Thresholds: {message}")
    if len({(m.cia_level, m.poloss_level) for m in version.matrix}) != 25:
        found.append("Matrix: fill each of the 25 cells.")
    cfg = scca_config.Config(version)
    for name in LIST_CODES:
        if not cfg.items(name):
            found.append(f"{scca_config.LIST_LABELS[name]}: keep at least one active item.")
    if len([i for i in cfg.items("assessment_reason") if i.attrs.get("renewal")]) != 1:
        found.append("Reason for assessment: mark exactly one active reason as the renewal one.")
    for message in dr.validate_config(
        dr.config_of(version), cfg.codes("category", active_only=False)
    ).values():
        found.append(f"DR decision: {message}")
    reasons, annual = _reason_labels(version)
    for message in _window_errors(list(version.windows), reasons, annual).values():
        found.append(f"Assessment windows: {message}")
    if not cfg.steps:
        found.append("Sign-off steps: add at least one step.")
    elif not cfg.steps[-1].mandatory:
        found.append("Sign-off steps: the last step is always required.")
    for q in version.questions:
        if not q.options:
            found.append(f"Question {q.code}: allow at least one rating.")
    return found


def calculate_with(version: SccaFormulaVersion, ratings: dict[str, int]):
    return calculate(load_config(version), ratings)


def impact(version: SccaFormulaVersion, limit: int = 200) -> dict:
    """The category each SCCA of the active version would get under `version` (same ratings).
    Nothing changes for those SCCAs: they keep their version. Draft SCCAs could move."""
    active = active_version()
    if active is None or active.id == version.id:
        return {"compared_with": None, "checked": 0, "changed": 0, "re_rate": 0, "items": []}
    config = load_config(version)
    rows = db.session.scalars(
        db.select(SccaAssessment)
        .where(
            SccaAssessment.formula_version_id == active.id,
            SccaAssessment.calculated_at.is_not(None),
        )
        .order_by(SccaAssessment.id.desc())
    ).all()
    items, changed, re_rate = [], 0, 0
    for row in rows:
        ratings = {a.question.code: a.rating for a in row.answers}
        bad = [
            code
            for code, rating in ratings.items()
            if rating not in config.allowed_ratings.get(code, ())
        ]
        result = None if bad else calculate(config, ratings)
        now = row.computed_category
        then = result.category if result else None
        if bad or result is None:
            re_rate += 1
        elif then != now:
            changed += 1
        else:
            continue
        if len(items) < limit:
            items.append(
                {
                    "id": row.id,
                    "ref_no": row.ref_no,
                    "application_name": row.application_name,
                    "status": row.status,
                    "category_now": now,
                    "category_new": then,
                    "final_category": row.final_category,
                    "overridden": bool(row.override_type),
                    "re_rate": bad,
                }
            )
    return {
        "compared_with": active.code,
        "checked": len(rows),
        "changed": changed,
        "re_rate": re_rate,
        "items": items,
    }


def _percent_text(value: float | None) -> str | None:
    """A DR capacity as the recovery forms store it: "100", "50", "33.3"."""
    if value is None:
        return None
    number = float(value)
    return str(int(number)) if number == int(number) else str(round(number, 3))


def _flatten(data: dict) -> dict[tuple[str, str], object]:
    flat: dict[tuple[str, str], object] = {("Version", "Renewal months"): data["renewal_months"]}
    for name, items in data["lists"].items():
        label = data["list_labels"][name]
        for index, item in enumerate(items):
            flat[(label, item["code"])] = {**item, "position": index + 1}
    for q in data["questions"]:
        flat[("Questions", q["code"])] = {
            "component": q["component"],
            "label": q["label"],
            "question": q["question"],
        }
        for o in q["options"]:
            flat[("Guides", f"{q['code']} rating {o['rating']}")] = {
                "label": o["label"],
                "guidance": o["guidance"],
            }
    for index, step in enumerate(data["steps"]):
        flat[("Sign-off steps", step["code"])] = {**step, "position": index + 1}
    for w in data["weights"]:
        flat[("Weights", f"{w['scope']} {w['key']}")] = w["weight"]
    for t in data["thresholds"]:
        flat[("Thresholds", f"{t['kind']} level {t['level']}")] = t["min_score"]
    for m in data["matrix"]:
        flat[("Matrix", f"CIA {m['cia_level']} × PoLoss {m['poloss_level']}")] = m["category"]
    for s in data["recovery_standards"]:
        flat[("Recovery standards", s["category"])] = {
            k: v for k, v in s.items() if k != "category"
        }
    drc = data.get("dr") or {}
    for key, value in (drc.get("settings") or {}).items():
        flat[("DR decision settings", key)] = value
    for index, row in enumerate(drc.get("catalogue") or []):
        flat[("DR type catalogue", f"{index + 1}. {row.get('suggested_dr')}")] = row
    for category, texts in (drc.get("characteristics") or {}).items():
        flat[("System characteristics", category)] = texts
    for index, note in enumerate(data["rating_notes"]):
        flat[("Rating notes", f"{index + 1}. {note['kind']}")] = note["params"]
    for window in data.get("windows") or []:
        flat[("Assessment windows", window["name"])] = {
            k: v for k, v in window.items() if k not in {"key", "name"}
        }
    return flat


def diff(version: SccaFormulaVersion, other: SccaFormulaVersion | None = None) -> dict:
    """What `version` changes against `other` (default: the version it was copied from)."""
    other = other or version.based_on or active_version()
    if other is None or other.id == version.id:
        return {"compared_with": None, "changes": []}
    old, new = _flatten(scca_config.payload(other)), _flatten(scca_config.payload(version))
    changes = []
    for key in list(old) + [k for k in new if k not in old]:
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if isinstance(before, dict) and isinstance(after, dict):
            fields = [f for f in after if before.get(f) != after.get(f)]
            before = {f: before.get(f) for f in fields}
            after = {f: after.get(f) for f in fields}
        changes.append(
            {
                "section": key[0],
                "item": key[1],
                "change": "added" if key not in old else "removed" if key not in new else "changed",
                "before": before,
                "after": after,
            }
        )
    return {"compared_with": other.code, "changes": changes}


# --- publish (four eyes) --------------------------------------------------------------------


def request_publish(version: SccaFormulaVersion, actor: User | None) -> SccaFormulaVersion:
    _editable(version)
    found = problems(version)
    if found:
        raise ValidationFailed({"version": " ".join(found)})
    if version.requested_by_id is not None:
        raise Conflict("Publishing is already requested.")
    version.requested_by, version.requested_at = actor, _now()
    audit.record(
        "scca.config_publish_requested",
        actor,
        target=version,
        detail={"version": version.code, "changes": len(diff(version)["changes"])},
    )
    db.session.commit()
    return version


def withdraw_request(version: SccaFormulaVersion, actor: User | None) -> SccaFormulaVersion:
    _editable(version)
    if version.requested_by_id is None:
        raise Conflict("Publishing is not requested.")
    version.requested_by, version.requested_at = None, None
    audit.record(
        "scca.config_publish_withdrawn", actor, target=version, detail={"version": version.code}
    )
    db.session.commit()
    return version


def publish(version: SccaFormulaVersion, actor: User | None) -> SccaFormulaVersion:
    """The second person approves the request: the draft becomes active, the old one retires."""
    _editable(version)
    if version.requested_by_id is None:
        raise Conflict("Request the publish first; someone else then approves it.")
    if actor is not None and actor.id == version.requested_by_id:
        raise Forbidden("You requested this publish, so someone else must approve it.")
    found = problems(version)
    if found:
        raise ValidationFailed({"version": " ".join(found)})
    previous = active_version()
    if previous is not None:
        previous.status = "retired"
    version.status = "active"
    version.published_by, version.published_at = actor, _now()
    db.session.flush()
    scca_config.forget()
    audit.record(
        "scca.config_published",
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


# --- live default and fixed signers ---------------------------------------------------------


def signer_steps() -> list[dict]:
    """The default and fixed steps of the active and draft versions, with their live signer."""
    live = signers.live_signers()
    rows: dict[str, dict] = {}
    for version in filter(None, (active_version(), draft_version())):
        for step in scca_config.Config(version).steps:
            if step.signer_mode == "chosen":
                continue
            entry = rows.setdefault(
                step.code,
                {
                    "code": step.code,
                    "title": step.title,
                    "signer_mode": step.signer_mode,
                    "signer_roles": list(step.signer_roles),
                    "versions": [],
                },
            )
            entry["versions"].append({"code": version.code, "status": version.status})
            setting = live.get(step.code)
            user = setting.user if setting else None
            entry["signer"] = (
                {
                    "id": user.id,
                    "display_name": user.display_name,
                    "email": user.email,
                    "job_title": user.job_title,
                    "department": user.department,
                }
                if user
                else None
            )
            entry["problem"] = signers.signer_problem(step, user) if user else None
            entry["updated_by"] = _name(setting.updated_by) if setting else None
            entry["updated_at"] = (
                setting.updated_at.isoformat() + "Z" if setting and setting.updated_at else None
            )
    return list(rows.values())


def set_signer(step_code: str, user_id: int | None, actor: User | None) -> dict:
    steps = {row["code"]: row for row in signer_steps()}
    if step_code not in steps:
        raise ValidationFailed(
            {"step": "Not a default or fixed step of the active or draft version."}
        )
    user = db.session.get(User, user_id) if user_id is not None else None
    if user_id is not None and user is None:
        raise ValidationFailed({"user_id": "Unknown user."})
    if user is not None:
        for version in filter(None, (active_version(), draft_version())):
            problem = signers.signer_problem(scca_config.Config(version).step(step_code), user)
            if problem:
                raise ValidationFailed({"user_id": problem})
    previous = signers.live_signer(step_code)
    signers.set_live_signer(step_code, user, actor)
    audit.record(
        "scca.signer_changed",
        actor,
        detail={
            "step": step_code,
            "mode": steps[step_code]["signer_mode"],
            "from": _name(previous),
            "to": _name(user),
        },
    )
    db.session.commit()
    return {row["code"]: row for row in signer_steps()}[step_code]


# --- live comments on every tab, per step (SCCA configuration > Sign-off steps) --------------


def comment_steps() -> list[dict]:
    """Every step of the active and draft versions with its live *Comments on every tab*."""
    rows: dict[str, dict] = {}
    for version in filter(None, (active_version(), draft_version())):
        for step in scca_config.Config(version).steps:
            entry = rows.setdefault(
                step.code, {"code": step.code, "title": step.title, "versions": []}
            )
            entry["versions"].append(version.code)
            entry["comments_all_tabs"] = signers.comments_all_tabs(step)
    return list(rows.values())


def set_comment_step(step_code: str, value: bool, actor: User | None) -> dict:
    steps = {row["code"]: row for row in comment_steps()}
    if step_code not in steps:
        raise ValidationFailed({"step": "Not a step of the active or draft version."})
    before = steps[step_code]["comments_all_tabs"]
    signers.set_comments_all_tabs(step_code, value, actor)
    audit.record(
        "scca.step_settings_changed",
        actor,
        detail={"step": step_code, "comments_all_tabs": [before, value]},
    )
    db.session.commit()
    return {row["code"]: row for row in comment_steps()}[step_code]
