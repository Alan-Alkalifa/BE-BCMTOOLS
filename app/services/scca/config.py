"""The SCCA configuration of a version: choice lists, sign-off steps, rating notes and the
renewal period, next to the formula (formula.py).

Forms, checks, the approval flow and the reports read the configuration of the SCCA's own
version, so publishing a newer version never changes an SCCA created before it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from flask import g, has_app_context

from ...extensions import db
from ...models import SccaFormulaVersion
from . import dr

LIST_LABELS = {
    "assessment_reason": "Reason for assessment",
    "deployment_model": "Deployment model",
    "business_days": "Business days",
    "business_hours": "Business hours",
    "category": "System criticality category (SCC)",
    "hours": "Hours (RTO, MTD)",
    "rpo": "RPO",
    "ha": "HA (Prod / DR)",
    "instance_type": "Instance (Shared / Different)",
    "dr_type": "DR type",
    "dr_capacity": "DR capacity",
    "processing_mode": "Processing mode",
    "dependency": "Dependency",
}
# Which rule attributes each list's items may carry (validated by the admin service).
LIST_ATTRS = {
    "assessment_reason": {
        "renewal": bool,
        "custom_due_date": bool,
        "lookup": bool,
        "availability": str,
    },
    "category": {"rank": int, "a3_rating": int, "color": str},
    "hours": {"hours": float},
    "rpo": {"rank": int},
    "ha": {"counts_as_ha": bool},
    "dr_capacity": {"percent": float},
    "dependency": {"counts_for_a3": bool, "needs_workaround": bool},
}


@dataclass(frozen=True)
class Item:
    code: str
    label: str
    report_text: str | None
    sort_order: int
    active: bool
    attrs: dict = field(default_factory=dict)

    @property
    def report(self) -> str:
        return self.report_text or self.label


@dataclass(frozen=True)
class Step:
    code: str
    sort_order: int
    title: str
    short: str
    mandatory: bool
    signer_mode: str
    signer_roles: tuple[str, ...]
    excel_box: int | None
    comments_all_tabs: bool


class Config:
    def __init__(self, version: SccaFormulaVersion):
        self.version_id = version.id
        self.code = version.code
        self.renewal_months = version.renewal_months or 24
        lists: dict[str, list[Item]] = {}
        for row in version.list_items:
            lists.setdefault(row.list, []).append(
                Item(
                    code=row.code,
                    label=row.label,
                    report_text=row.report_text,
                    sort_order=row.sort_order,
                    active=bool(row.active),
                    attrs=dict(row.attrs or {}),
                )
            )
        self.lists = {
            name: sorted(rows, key=lambda r: r.sort_order) for name, rows in lists.items()
        }
        self.steps = [
            Step(
                code=row.code,
                sort_order=row.sort_order,
                title=row.title,
                short=row.short,
                mandatory=bool(row.mandatory),
                signer_mode=row.signer_mode or "chosen",
                signer_roles=tuple(row.signer_roles or ()),
                excel_box=row.excel_box,
                comments_all_tabs=bool(row.comments_all_tabs),
            )
            for row in sorted(version.steps, key=lambda r: r.sort_order)
        ]
        self.notes = [
            {"kind": row.kind, "params": dict(row.params or {})}
            for row in sorted(version.rating_notes, key=lambda r: r.sort_order)
        ]

    # --- lists -------------------------------------------------------------------------------

    def items(self, name: str, active_only: bool = True) -> list[Item]:
        return [row for row in self.lists.get(name, []) if row.active or not active_only]

    def item(self, name: str, code: str | None) -> Item | None:
        return next((row for row in self.lists.get(name, []) if row.code == code), None)

    def codes(self, name: str, active_only: bool = True) -> list[str]:
        return [row.code for row in self.items(name, active_only)]

    def label(self, name: str, code: str | None) -> str:
        found = self.item(name, code)
        return found.label if found else (code or "")

    def report(self, name: str, code: str | None) -> str:
        found = self.item(name, code)
        return found.report if found else (code or "")

    def attr(self, name: str, code: str | None, key: str, default=None):
        found = self.item(name, code)
        if found is None:
            return default
        return found.attrs.get(key, default)

    def check(self, name: str, value: str | None, current: str | None = None) -> str | None:
        """None when `value` may be saved: an active item, or the value already stored (an
        item retired since it was picked stays valid on the SCCAs that use it)."""
        if value is None or value == "" or value == current:
            return None
        if value in self.codes(name):
            return None
        return "Must be one of: " + ", ".join(row.label for row in self.items(name)) + "."

    def codes_with(self, name: str, key: str) -> set[str]:
        """Codes of the items whose attribute `key` is true (e.g. dependency counts_for_a3)."""
        return {row.code for row in self.lists.get(name, []) if row.attrs.get(key)}

    # --- sign-off steps ------------------------------------------------------------------------

    @property
    def step_codes(self) -> list[str]:
        return [step.code for step in self.steps]

    def step(self, code: str | None) -> Step | None:
        return next((step for step in self.steps if step.code == code), None)

    def title(self, code: str | None) -> str:
        found = self.step(code)
        return found.title if found else step_title(code)

    def next_step(
        self, code: str | None, skipped: set[str] | frozenset = frozenset()
    ) -> str | None:
        """The step after `code` in approval order (the first for None), skipping `skipped`."""
        codes = self.step_codes
        start = 0 if code is None else (codes.index(code) + 1 if code in codes else len(codes))
        return next((c for c in codes[start:] if c not in skipped), None)


def for_version(version: SccaFormulaVersion) -> Config:
    """The configuration of `version`, built once per request."""
    if not has_app_context():
        return Config(version)
    cache = g.setdefault("scca_configs", {})
    if version.id not in cache:
        cache[version.id] = Config(version)
    return cache[version.id]


def for_assessment(assessment) -> Config:
    return for_version(assessment.formula_version)


def forget() -> None:
    """Drop this request's cached configurations (after an admin edit)."""
    if has_app_context():
        g.pop("scca_configs", None)
        g.pop("scca_step_titles", None)


def known_step_codes() -> list[str]:
    """Every step code of the published versions: the active version's in its order, then
    the steps only older versions have (for reports that span versions)."""
    from .formula import active_version

    active = active_version()
    codes = list(for_version(active).step_codes) if active is not None else []
    for code in _titles():
        if code not in codes:
            codes.append(code)
    return codes


def step_title(code: str | None) -> str:
    """A step's title from the newest version that has it (for lists that mix versions)."""
    if not code:
        return ""
    return _titles().get(code, (code, code))[0]


def step_short(code: str | None) -> str:
    if not code:
        return ""
    return _titles().get(code, (code, code))[1]


def _titles() -> dict[str, tuple[str, str]]:
    if has_app_context() and "scca_step_titles" in g:
        return g.scca_step_titles
    from ...models import SccaSignoffStep

    rows = db.session.execute(
        db.select(SccaSignoffStep.code, SccaSignoffStep.title, SccaSignoffStep.short)
        .join(SccaFormulaVersion, SccaFormulaVersion.id == SccaSignoffStep.formula_version_id)
        .where(SccaFormulaVersion.status != "draft")
        .order_by(SccaFormulaVersion.id)
    ).all()
    titles = {code: (title, short) for code, title, short in rows}
    if has_app_context():
        g.scca_step_titles = titles
    return titles


# --- the whole configuration of a version, as the API sends it ----------------------------


def _num(value):
    return None if value is None else float(value)


def window_payload(window) -> dict:
    """An assessment window as the configuration shows and the admin API takes it."""
    return {
        "key": window.key,
        "name": window.name,
        "reasons": list(window.reasons or []),
        "starts_on": window.starts_on.isoformat(),
        "ends_on": window.ends_on.isoformat(),
        "grace_days": window.grace_days or 0,
        "reminder_days": list(window.reminder_days or []),
        "due_by": window.due_by.isoformat() if window.due_by else None,
        "repeat_yearly": bool(window.repeat_yearly),
    }


def payload(version: SccaFormulaVersion) -> dict:
    """Everything the forms need to show and check an SCCA of `version`: the questions and
    guides, the formula, the recovery standards, the choice lists, the sign-off steps and the
    rating notes. Live default and fixed signers are added by the API (they are not part of a
    version)."""
    cfg = for_version(version)
    return {
        "id": version.id,
        "code": version.code,
        "name": version.name,
        "status": version.status,
        "notes": version.notes,
        "renewal_months": cfg.renewal_months,
        "based_on": version.based_on.code if version.based_on else None,
        "published_at": version.published_at.isoformat() + "Z" if version.published_at else None,
        "questions": [
            {
                "code": q.code,
                "dimension": q.dimension,
                "sort_order": q.sort_order,
                "component": q.component,
                "label": q.label,
                "question": q.question,
                "options": [
                    {"rating": o.rating, "label": o.label, "guidance": o.guidance}
                    for o in sorted(q.options, key=lambda o: -o.rating)
                ],
            }
            for q in version.questions
        ],
        "weights": [
            {"scope": w.scope, "key": w.key, "weight": _num(w.weight)}
            for w in sorted(version.weights, key=lambda w: (w.scope, w.key))
        ],
        "thresholds": [
            {"kind": t.kind, "level": t.level, "min_score": _num(t.min_score)}
            for t in sorted(version.thresholds, key=lambda t: (t.kind, -t.level))
        ],
        "matrix": [
            {"cia_level": m.cia_level, "poloss_level": m.poloss_level, "category": m.category}
            for m in sorted(version.matrix, key=lambda m: (-m.poloss_level, m.cia_level))
        ],
        "recovery_standards": [
            {
                "category": s.category,
                "mtd": s.mtd,
                "rto": s.rto,
                "uptime": s.uptime,
                "mtd_from_h": _num(s.mtd_from_h),
                "mtd_to_h": _num(s.mtd_to_h),
                "rto_from_h": _num(s.rto_from_h),
                "rto_to_h": _num(s.rto_to_h),
                "uptime_min_pct": _num(s.uptime_min_pct),
                "ha": s.ha,
                "dr_capacity": _num(s.dr_capacity) if s.dr_capacity else None,
                "dr_type": s.dr_type,
                "rpo": s.rpo,
            }
            for s in version.recovery_standards
        ],
        "lists": {
            name: [
                {
                    "code": item.code,
                    "label": item.label,
                    "report_text": item.report_text,
                    "active": item.active,
                    "attrs": item.attrs,
                }
                for item in cfg.items(name, active_only=False)
            ]
            for name in LIST_LABELS
        },
        "list_labels": LIST_LABELS,
        "steps": [
            {
                "code": step.code,
                "title": step.title,
                "short": step.short,
                "mandatory": step.mandatory,
                "signer_mode": step.signer_mode,
                "signer_roles": list(step.signer_roles),
                "excel_box": step.excel_box,
                "comments_all_tabs": step.comments_all_tabs,
            }
            for step in cfg.steps
        ],
        "rating_notes": cfg.notes,
        "dr": dr.config_of(version),
        "windows": [window_payload(w) for w in version.windows],
    }
