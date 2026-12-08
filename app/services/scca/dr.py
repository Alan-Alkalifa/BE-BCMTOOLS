"""The DR decision: Lampiran 8 (system characteristics), Lampiran 9 (DR Decision Tree) and
Lampiran 10 (DR type catalogue) of Standard Teknologi dan Pemeliharaan Perangkat TI
(H.03.P.02.01, versi 08.2026).

Every rule reads the SCCA's configuration version (`SccaFormulaVersion.dr_config`, edited in
Administration > SCCA configuration > DR decision); nothing is hard-coded except the defaults
below, which seed a version that has none. A decision is stored on the SCCA while it is a draft
(`dr_decision`), so a later change of the configuration never changes a submitted or final SCCA.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime

from ...errors import ValidationFailed

PROPOSED = "proposed"
NOT_REQUIRED = "not_required"
ACCEPTANCE_MODES = ("assessor", "owner_signoff")
LEGACY_MODES = ("not_assessed", "bcm_may_run")
# The Final row's DR capacity when it has no DR (the row has no DR type field: its DR capacity
# list is 100%, 50% - 50% or NA).
NO_DR_VALUES = {"", "none", "no dr", "n/a", "na", "0", "0%"}

CHARACTERISTIC_FIELDS = (
    "data_sync",
    "disaster_recovery",
    "rpo",
    "backup_interval",
    "app_resiliency",
    "infra_resiliency",
    "dr_testing",
    "service_monitoring",
    "dr_type_minimum",
)
CHARACTERISTIC_LABELS = {
    "data_sync": "Data synchronization",
    "disaster_recovery": "Disaster recovery",
    "rpo": "RPO",
    "backup_interval": "Backup interval",
    "app_resiliency": "Application resiliency",
    "infra_resiliency": "Infrastructure resiliency",
    "dr_testing": "DR testing",
    "service_monitoring": "Business service monitoring",
    "dr_type_minimum": "Minimum DR type",
}
CATALOGUE_FIELDS = (
    "suggested_dr",
    "target_rto",
    "target_rpo",
    "dr_type",
    "dr_capacity",
    "data_sync_type",
    "sync_method",
    "backup_tools",
)
TEXT_LIMIT = 500

_SYNC_TOOLS = (
    "Storage replication; DB replication (mirror/log shipping); SRM VMware, Mimix; Rsync/robocopy"
)
_BACKUP_TOOLS = "Networker/Commvault; Veeam Backup; cloud backup services"
_INFRA = (
    "Component redundancy (RAID, IP and storage multi-pathing), full network redundancy, "
    "cloud per provider SLA, immutable backup (IRE optional)"
)
_RESOURCES = "Resources and security: all layers."
_WEEKLY = "Weekly full and daily incremental backup, or monthly full and daily incremental"


def _characteristics(**by_category) -> dict:
    return by_category


DEFAULT_DR_CONFIG: dict = {
    "settings": {
        "mandatory_categories": ["Critical", "Very Important"],
        "mtd_threshold_h": 24,
        "question_alt_process": (
            "Is there an alternate business process while the application is down?"
        ),
        "question_accept": "Does the business accept running without DR?",
        "outcome_proposed": "Proposed DR",
        "outcome_not_required": "No DR required",
        "category_mtd_h": {},
        "rto_gap_pct": 70,
        "band_upper_inclusive": True,
        "acceptance_mode": "assessor",
        "legacy_mode": "not_assessed",
    },
    "catalogue": [
        {
            "mtd_from_h": 0,
            "mtd_to_h": 2,
            "suggested_dr": "Platinum",
            "target_rto": "0–1 h",
            "target_rpo": "LST",
            "dr_type": "Hot DR: Full Active-Active",
            "dr_capacity": "100%",
            "data_sync_type": "Online Sync/Async",
            "sync_method": _SYNC_TOOLS,
            "backup_tools": _BACKUP_TOOLS,
        },
        {
            "mtd_from_h": 2,
            "mtd_to_h": 4,
            "suggested_dr": "Gold",
            "target_rto": "1–2 h",
            "target_rpo": "LST",
            "dr_type": "Hot DR: Full Active, Active-Active by component; Warm DR: Active-Standby",
            "dr_capacity": "100%",
            "data_sync_type": "Online Sync/Async",
            "sync_method": _SYNC_TOOLS,
            "backup_tools": _BACKUP_TOOLS,
        },
        {
            "mtd_from_h": 4,
            "mtd_to_h": 12,
            "suggested_dr": "Silver (1)",
            "target_rto": "2–6 h",
            "target_rpo": "LST",
            "dr_type": "Warm DR: Active-Standby",
            "dr_capacity": "100%",
            "data_sync_type": "Online Async",
            "sync_method": _SYNC_TOOLS,
            "backup_tools": _BACKUP_TOOLS,
        },
        {
            "mtd_from_h": 12,
            "mtd_to_h": 24,
            "suggested_dr": "Silver (2)",
            "target_rto": "6–12 h",
            "target_rpo": "LDB",
            "dr_type": "Warm DR: Active-Standby; Cold DR: Active-Cold",
            "dr_capacity": "50%–100%",
            "data_sync_type": "Online Async; backup data sync",
            "sync_method": "Storage replication; DB replication; Rsync/robocopy",
            "backup_tools": _BACKUP_TOOLS,
        },
        {
            "mtd_from_h": 24,
            "mtd_to_h": None,
            "suggested_dr": "Bronze",
            "target_rto": "12–24 h",
            "target_rpo": "LSB",
            "dr_type": "Cold DR: Active-Cold",
            "dr_capacity": "25%–50% or DB only",
            "data_sync_type": "Backup-restore",
            "sync_method": "DB replication; Rsync/robocopy",
            "backup_tools": (
                "Networker/Commvault; Veeam Backup (master image only); cloud backup services"
            ),
        },
    ],
    "characteristics": _characteristics(
        **{
            "Critical": {
                "data_sync": "Online replication (synchronous or asynchronous)",
                "disaster_recovery": "Mandatory",
                "rpo": "Last successful transaction (LST)",
                "backup_interval": (
                    "AS/400: daily full backup. Non-AS/400: daily full or daily incremental backup"
                ),
                "app_resiliency": "High availability in production and DR",
                "infra_resiliency": _INFRA,
                "dr_testing": "Once a year, live test",
                "service_monitoring": _RESOURCES + " Business services: all or specific services.",
                "dr_type_minimum": "DR mandatory, type per suggested DR",
            },
            "Very Important": {
                "data_sync": "Online replication (asynchronous)",
                "disaster_recovery": "Mandatory",
                "rpo": "Last successful transaction (LST)",
                "backup_interval": (
                    "AS/400: daily full backup. Non-AS/400: daily full or daily incremental backup"
                ),
                "app_resiliency": (
                    "High availability optional (exceptions: AS400, application limits)"
                ),
                "infra_resiliency": _INFRA,
                "dr_testing": "Once a year, live test and simulation alternating",
                "service_monitoring": _RESOURCES + " Business services: specific services.",
                "dr_type_minimum": "DR mandatory, type per suggested DR",
            },
            "Important": {
                "data_sync": "Optional; follows the DR Decision Tree and the DR type catalogue",
                "disaster_recovery": "Optional",
                "rpo": "Last day backup (LDB)",
                "backup_interval": (_WEEKLY),
                "app_resiliency": "High availability not required",
                "infra_resiliency": _INFRA,
                "dr_testing": "Optional; once every 2 years if DR exists",
                "service_monitoring": _RESOURCES + " Business services: not required.",
                "dr_type_minimum": "Per DR Decision Tree",
            },
            "Necessary": {
                "data_sync": "Optional; follows the DR Decision Tree and the DR type catalogue",
                "disaster_recovery": "Optional",
                "rpo": "Last day backup (LDB)",
                "backup_interval": (_WEEKLY),
                "app_resiliency": "High availability not required",
                "infra_resiliency": _INFRA,
                "dr_testing": "Optional; once every 2 years if DR exists",
                "service_monitoring": _RESOURCES + " Business services: not required.",
                "dr_type_minimum": "Per DR Decision Tree",
            },
            "Other": {
                "data_sync": "Optional; follows the DR Decision Tree and the DR type catalogue",
                "disaster_recovery": "Optional",
                "rpo": "Last successful backup (LSB)",
                "backup_interval": "Ad-hoc",
                "app_resiliency": "High availability not required",
                "infra_resiliency": _INFRA,
                "dr_testing": "Optional; once every 2 years if DR exists",
                "service_monitoring": _RESOURCES + " Business services: not required.",
                "dr_type_minimum": "Per DR Decision Tree",
            },
        }
    ),
}


# --- the configuration of a version -----------------------------------------------------------


def defaults() -> dict:
    return copy.deepcopy(DEFAULT_DR_CONFIG)


def config_of(version) -> dict:
    """The DR configuration of `version`: what an admin saved, over the defaults (a version
    without any uses the defaults)."""
    saved = getattr(version, "dr_config", None) or {}
    base = defaults()
    base["settings"].update(saved.get("settings") or {})
    if saved.get("catalogue"):
        base["catalogue"] = copy.deepcopy(saved["catalogue"])
    if saved.get("characteristics"):
        base["characteristics"] = copy.deepcopy(saved["characteristics"])
    return base


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def category_mtd_h(version, category: str | None, config: dict | None = None) -> float | None:
    """Lampiran 8 MTD (hours) of a category: the settings' override, else the recovery
    standard's MTD upper bound (for the open-ended band, its lower bound: Other is 48)."""
    if not category:
        return None
    config = config or config_of(version)
    override = (config["settings"].get("category_mtd_h") or {}).get(category)
    if override not in (None, ""):
        return float(override)
    standard = next((s for s in version.recovery_standards if s.category == category), None)
    if standard is None:
        return None
    upper = _num(standard.mtd_to_h)
    return upper if upper is not None else _num(standard.mtd_from_h)


# --- the decision -------------------------------------------------------------------------------


def catalogue_row(config: dict, mtd_h: float | None) -> dict | None:
    """The band holding `mtd_h`; the band edge follows `band_upper_inclusive`."""
    if mtd_h is None:
        return None
    upper_inclusive = bool(config["settings"].get("band_upper_inclusive", True))
    for row in sorted(config["catalogue"], key=lambda r: _num(r.get("mtd_from_h")) or 0):
        low, high = _num(row.get("mtd_from_h")) or 0.0, _num(row.get("mtd_to_h"))
        if upper_inclusive:
            inside = (mtd_h > low or (low == 0 and mtd_h >= 0)) and (high is None or mtd_h <= high)
        else:
            inside = mtd_h >= low and (high is None or mtd_h < high)
        if inside:
            return row
    return None


def characteristics_of(config: dict, category: str | None) -> dict:
    return copy.deepcopy((config["characteristics"] or {}).get(category or "", {}))


def decide(
    version,
    category: str | None,
    alt_process: bool | None,
    business_accepts: bool | None,
    config: dict | None = None,
) -> dict:
    """Run the DR Decision Tree for a final category. `status` is `no_category` (ratings
    incomplete), `needs_answer` (the tree needs an answer that is missing) or `complete`."""
    config = config or config_of(version)
    settings = config["settings"]
    mtd = category_mtd_h(version, category, config)
    decision: dict = {
        "status": "no_category",
        "category": category,
        "mtd_h": mtd,
        "outcome": None,
        "outcome_label": None,
        "reason": None,
        "needs": [],
        "path": None,
        "suggested": None,
        "characteristics": characteristics_of(config, category),
        "decided_at": None,
    }
    if not category:
        return decision
    decision["decided_at"] = datetime.now(UTC).replace(tzinfo=None).isoformat() + "Z"
    threshold = float(settings.get("mtd_threshold_h") or 24)
    over = mtd is not None and mtd > threshold

    def finish(outcome: str, reason: str) -> dict:
        decision.update(
            status="complete",
            outcome=outcome,
            outcome_label=(
                settings["outcome_proposed"]
                if outcome == PROPOSED
                else settings["outcome_not_required"]
            ),
            reason=reason,
            suggested=catalogue_row(config, mtd),
        )
        return decision

    if category in (settings.get("mandatory_categories") or []):
        decision["path"] = "mandatory"
        return finish(PROPOSED, f"DR is mandatory for {category} (Lampiran 8).")
    decision["path"] = "tree"
    if alt_process is None:
        decision.update(status="needs_answer", needs=["alt_process"])
        return decision
    if alt_process:
        reason = (
            f"MTD of {_h(mtd)} is over {_h(threshold)} and an alternate business process exists."
            if over
            else "An alternate business process exists."
        )
        return finish(NOT_REQUIRED, reason)
    if business_accepts is None:
        decision.update(status="needs_answer", needs=["accepts"])
        return decision
    if business_accepts:
        return finish(NOT_REQUIRED, "The business accepts running without DR.")
    return finish(PROPOSED, "No alternate business process and the business does not accept it.")


def _h(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{int(value) if value == int(value) else value} h"


def apply_to(assessment) -> dict:
    """Run the tree for the SCCA's final category and answers, clear answers the tree no
    longer asks for, and store the result on a draft."""
    version = assessment.formula_version
    decision = decide(
        version,
        assessment.final_category,
        assessment.dr_alt_process,
        assessment.dr_business_accepts,
    )
    asked_alt = decision["path"] == "tree"
    asked_accept = asked_alt and assessment.dr_alt_process is False
    if not asked_alt:
        assessment.dr_alt_process = None
        assessment.dr_alt_process_note = None
    if not asked_accept:
        assessment.dr_business_accepts = None
        assessment.dr_accept_note = None
        assessment.dr_accepted_by = None
    if assessment.dr_alt_process is not True:
        assessment.dr_alt_process_note = None
    if assessment.dr_business_accepts is not True:
        assessment.dr_accept_note = None
        assessment.dr_accepted_by = None
    assessment.dr_decision = decision if decision["status"] != "no_category" else None
    return decision


def current(assessment) -> dict | None:
    """The decision to show: live for a draft, the stored copy once submitted. A final SCCA
    from before the DR decision has none ("Not assessed")."""
    if assessment.status in (None, "draft"):
        decision = decide(
            assessment.formula_version,
            assessment.final_category,
            assessment.dr_alt_process,
            assessment.dr_business_accepts,
        )
        return decision
    return assessment.dr_decision


def submit_problem(assessment) -> str | None:
    decision = current(assessment)
    if decision is None or decision["status"] == "no_category":
        return None  # the missing rating is reported on its own
    if decision["status"] == "needs_answer":
        return "Answer the DR decision questions on the Recovery tab."
    if assessment.dr_alt_process is True and not (assessment.dr_alt_process_note or "").strip():
        return "Describe the alternate business process on the Recovery tab."
    if assessment.dr_business_accepts is True:
        if not meaningful(assessment.dr_accept_note):
            return (
                "Write the justification of the business acceptance on the Recovery tab"
                f" (at least {MIN_TEXT} letters or digits)."
            )
        if config_of(assessment.formula_version)["settings"].get(
            "acceptance_mode"
        ) == "assessor" and not meaningful(assessment.dr_accepted_by):
            return (
                "Name the business owner who accepted running without DR on the Recovery tab"
                f" (at least {MIN_TEXT} letters or digits)."
            )
    return None


# A placeholder such as "-" or "n/a" is not a justification or a name.
MIN_TEXT = 3


def meaningful(text: str | None) -> bool:
    """At least MIN_TEXT letters or digits."""
    return sum(1 for char in text or "" if char.isalnum()) >= MIN_TEXT


# --- reports ---------------------------------------------------------------------------------

FOOTNOTE = (
    "DR Decision Tree and DR type catalogue per Standard Teknologi H.03.P.02.01 versi 08.2026, "
    "Lampiran 8-10"
)
INFO_FIELDS = (
    "backup_interval",
    "app_resiliency",
    "infra_resiliency",
    "rpo",
    "dr_testing",
    "service_monitoring",
)


def _yes_no(value: bool | None) -> str:
    return "" if value is None else ("Yes" if value else "No")


def report_block(assessment) -> dict:
    """What the PDF and Excel reports print for the DR decision: the outcome, the answers, the
    suggested DR row and the Lampiran 8 information of the category."""
    decision = current(assessment)
    block: dict = {
        "status": "complete",
        "note": "",
        "category": assessment.final_category or "",
        "mtd": "",
        "outcome": "",
        "reason": "",
        "answers": [],
        "suggested_title": "",
        "suggested": [],
        "info": [],
        "footnote": FOOTNOTE,
        "inputs": {
            "alt": _yes_no(assessment.dr_alt_process),
            "alt_note": assessment.dr_alt_process_note or "",
            "accepts": _yes_no(assessment.dr_business_accepts),
            "accept_note": assessment.dr_accept_note or "",
            "accepted_by": assessment.dr_accepted_by or "",
        },
    }
    if decision is None:
        block["status"] = "not_assessed"
        if assessment.migrated_at is not None:
            block["note"] = "Not assessed: migrated before the DR Decision Tree."
        else:
            block["note"] = "Not assessed: finalised before the DR Decision Tree."
        return block
    if decision["status"] == "no_category":
        block["status"] = "no_category"
        block["note"] = "Complete the Rating tab to run the DR decision."
        return block
    block["mtd"] = _h(decision.get("mtd_h"))
    if decision["status"] == "needs_answer":
        block["status"] = "needs_answer"
        block["note"] = "The DR decision questions are not answered yet."
    else:
        block["outcome"] = decision["outcome_label"] or ""
        block["reason"] = decision["reason"] or ""
    settings = config_of(assessment.formula_version)["settings"]
    if decision.get("path") == "tree":
        alt = _yes_no(assessment.dr_alt_process)
        if alt:
            text = alt + (
                f": {assessment.dr_alt_process_note}" if assessment.dr_alt_process_note else ""
            )
            block["answers"].append((settings["question_alt_process"], text))
        accepts = _yes_no(assessment.dr_business_accepts)
        if accepts:
            text = accepts
            if assessment.dr_accept_note:
                text += f": {assessment.dr_accept_note}"
            if assessment.dr_accepted_by:
                text += f" (accepted by {assessment.dr_accepted_by})"
            block["answers"].append((settings["question_accept"], text))
    row = decision.get("suggested")
    if row and decision["status"] == "complete":
        reference = decision["outcome"] != PROPOSED
        block["suggested_title"] = (
            "Reference only: catalogue row for this MTD (Lampiran 10)"
            if reference
            else "Suggested DR (Lampiran 10)"
        )
        labels = (
            ("Suggested DR", "suggested_dr"),
            ("Target RTO", "target_rto"),
            ("Target RPO", "target_rpo"),
            ("DR type", "dr_type"),
            ("DR capacity", "dr_capacity"),
            ("Data sync type", "data_sync_type"),
            ("Sync method (optional)", "sync_method"),
            ("Backup tools", "backup_tools"),
        )
        block["suggested"] = [(label, row.get(key) or "—") for label, key in labels]
    texts = decision.get("characteristics") or {}
    block["info"] = [(CHARACTERISTIC_LABELS[key], texts.get(key) or "—") for key in INFO_FIELDS]
    return block


# --- gaps ------------------------------------------------------------------------------------


def _upper_hours(text: str | None) -> float | None:
    """The upper bound of "1–2 h" or "12-24 h" (the number after the dash)."""
    import re

    numbers = re.findall(r"\d+(?:\.\d+)?", text or "")
    return float(numbers[-1]) if numbers else None


def no_dr_message(decision: dict, final_dr_capacity: str | None) -> str:
    """The DR gap with its cause: why the tree proposes DR, and what the Final row says."""
    cause = (decision.get("reason") or "").strip().rstrip(".")
    if len(cause) > 1 and cause[1].islower():
        cause = cause[0].lower() + cause[1:]
    shown = (final_dr_capacity or "").strip()
    final = f'is "{shown}"' if shown else "is empty"
    because = f" because {cause}" if cause else ""
    return (
        f"DR is proposed by the DR Decision Tree{because}, but the Final DR capacity {final}."
        " Pick a DR capacity on the Final row, or review the DR answers."
    )


def gap_messages(assessment, final_rto: str | None, final_dr_capacity: str | None) -> list[str]:
    """The automatic DR gaps of the Final row. Only a proposed DR has any: No alternate process
    and Yes the business accepts means DR is not required, so no gap."""
    decision = current(assessment)
    if not decision or decision["status"] != "complete" or decision["outcome"] != PROPOSED:
        return []
    messages: list[str] = []
    if (final_dr_capacity or "").strip().lower() in NO_DR_VALUES:
        messages.append(no_dr_message(decision, final_dr_capacity))
    row = decision.get("suggested")
    rto = _first_number(final_rto)
    settings = config_of(assessment.formula_version)["settings"]
    limit = (decision.get("mtd_h") or 0) * float(settings.get("rto_gap_pct") or 0) / 100
    if rto is not None and limit and rto > limit:
        messages.append(
            f"Final RTO {_h(rto)} is longer than {_h(float(settings['rto_gap_pct']))[:-2]}% of "
            f"the {decision['category']} MTD ({_h(limit)})."
        )
    if row and rto is not None:
        target = _upper_hours(row.get("target_rto"))
        if target is not None and rto > target:
            messages.append(
                f"Final RTO {_h(rto)} is longer than the {row['suggested_dr']} target of "
                f"{_h(target)}."
            )
    return messages


def _first_number(value) -> float | None:
    import re

    match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(match.group(0)) if match else None


# --- validation of an admin edit ----------------------------------------------------------------


def validate_config(data: dict, categories: list[str]) -> dict[str, str]:
    errors: dict[str, str] = {}
    settings = data.get("settings") or {}
    catalogue = data.get("catalogue") or []
    characteristics = data.get("characteristics") or {}

    threshold = _num(settings.get("mtd_threshold_h"))
    if threshold is None or threshold <= 0:
        errors["settings.mtd_threshold_h"] = "Must be a positive number of hours."
    gap = _num(settings.get("rto_gap_pct"))
    if gap is None or not 0 < gap <= 100:
        errors["settings.rto_gap_pct"] = "Must be a percentage above 0 and up to 100."
    if settings.get("acceptance_mode") not in ACCEPTANCE_MODES:
        errors["settings.acceptance_mode"] = "Pick assessor or owner sign-off."
    if settings.get("legacy_mode") not in LEGACY_MODES:
        errors["settings.legacy_mode"] = "Pick Not assessed or BCM may run."
    unknown = [c for c in settings.get("mandatory_categories") or [] if c not in categories]
    if unknown:
        errors["settings.mandatory_categories"] = "Unknown categories: " + ", ".join(unknown) + "."
    for name in (
        "question_alt_process",
        "question_accept",
        "outcome_proposed",
        "outcome_not_required",
    ):
        value = (settings.get(name) or "").strip()
        if not value:
            errors[f"settings.{name}"] = "Required."
        elif len(value) > TEXT_LIMIT:
            errors[f"settings.{name}"] = f"At most {TEXT_LIMIT} characters."
    for category, value in (settings.get("category_mtd_h") or {}).items():
        if category not in categories:
            errors[f"settings.category_mtd_h.{category}"] = "Unknown category."
        elif value not in (None, "") and (_num(value) is None or _num(value) <= 0):
            errors[f"settings.category_mtd_h.{category}"] = "Must be a positive number of hours."

    if not catalogue:
        errors["catalogue"] = "Add at least one band."
    else:
        rows = sorted(enumerate(catalogue), key=lambda p: _num(p[1].get("mtd_from_h")) or 0)
        expected = 0.0
        for position, (index, row) in enumerate(rows):
            prefix = f"catalogue.{index}"
            low, high = _num(row.get("mtd_from_h")), _num(row.get("mtd_to_h"))
            last = position == len(rows) - 1
            if not (row.get("suggested_dr") or "").strip():
                errors[f"{prefix}.suggested_dr"] = "Name the tier."
            if low is None:
                errors[f"{prefix}.mtd_from_h"] = "Required."
                continue
            if position == 0 and low != 0:
                errors[f"{prefix}.mtd_from_h"] = "The first band starts at 0."
            elif low < expected:
                errors[f"{prefix}.mtd_from_h"] = "Overlaps the band above it."
            elif low > expected:
                errors[f"{prefix}.mtd_from_h"] = "Leaves a gap after the band above it."
            if high is None and not last:
                errors[f"{prefix}.mtd_to_h"] = "Only the last band is open-ended."
            elif high is not None and high <= low:
                errors[f"{prefix}.mtd_to_h"] = "Must be above 'from'."
            elif high is None:
                expected = float("inf")
            else:
                expected = high
            if last and high is not None:
                errors[f"{prefix}.mtd_to_h"] = "The last band is open-ended (leave 'to' empty)."
            for field in CATALOGUE_FIELDS:
                if len(str(row.get(field) or "")) > TEXT_LIMIT:
                    errors[f"{prefix}.{field}"] = f"At most {TEXT_LIMIT} characters."
    for category in categories:
        texts = characteristics.get(category)
        if texts is None:
            errors[f"characteristics.{category}"] = "Add the characteristics of this category."
            continue
        for field in CHARACTERISTIC_FIELDS:
            if len(str(texts.get(field) or "")) > TEXT_LIMIT:
                errors[f"characteristics.{category}.{field}"] = f"At most {TEXT_LIMIT} characters."
    return errors


def clean(data: dict) -> dict:
    """The saved shape: only known keys, text trimmed, numbers as numbers."""
    settings = dict(data.get("settings") or {})
    out_settings = {
        key: settings.get(key) for key in DEFAULT_DR_CONFIG["settings"] if key in settings
    }
    for key in (
        "question_alt_process",
        "question_accept",
        "outcome_proposed",
        "outcome_not_required",
    ):
        out_settings[key] = str(out_settings.get(key) or "").strip()
    out_settings["mtd_threshold_h"] = _num(out_settings.get("mtd_threshold_h"))
    out_settings["rto_gap_pct"] = _num(out_settings.get("rto_gap_pct"))
    out_settings["band_upper_inclusive"] = bool(out_settings.get("band_upper_inclusive", True))
    out_settings["mandatory_categories"] = list(
        dict.fromkeys(out_settings.get("mandatory_categories") or [])
    )
    out_settings["category_mtd_h"] = {
        category: _num(value)
        for category, value in (out_settings.get("category_mtd_h") or {}).items()
        if value not in (None, "")
    }
    catalogue = []
    for row in data.get("catalogue") or []:
        item = {field: str(row.get(field) or "").strip() for field in CATALOGUE_FIELDS}
        item["mtd_from_h"] = _num(row.get("mtd_from_h"))
        item["mtd_to_h"] = _num(row.get("mtd_to_h"))
        catalogue.append(item)
    catalogue.sort(key=lambda r: r["mtd_from_h"] if r["mtd_from_h"] is not None else 0)
    characteristics = {
        category: {
            field: str((texts or {}).get(field) or "").strip() for field in CHARACTERISTIC_FIELDS
        }
        for category, texts in (data.get("characteristics") or {}).items()
    }
    return {"settings": out_settings, "catalogue": catalogue, "characteristics": characteristics}


def raise_if_invalid(data: dict, categories: list[str]) -> None:
    errors = validate_config(data, categories)
    if errors:
        raise ValidationFailed(errors)


# --- seeding (operators, not the admin screen) ---------------------------------------------------


def complete(saved: dict | None) -> dict:
    """What a version saved, with every missing part filled from the standard: settings keys,
    an empty catalogue, and each category's characteristics. Nothing saved is overwritten."""
    saved = saved or {}
    base = defaults()
    settings = {**base["settings"], **{k: v for k, v in (saved.get("settings") or {}).items()}}
    catalogue = saved.get("catalogue") or base["catalogue"]
    characteristics = copy.deepcopy(base["characteristics"])
    for category, values in (saved.get("characteristics") or {}).items():
        characteristics[category] = {**characteristics.get(category, {}), **(values or {})}
    return {"settings": settings, "catalogue": catalogue, "characteristics": characteristics}


def seed(versions, categories_of, *, reset: bool = False) -> list[tuple[str, str]]:
    """Write the standard's DR decision configuration (Lampiran 8-10) into `versions`.

    `reset` replaces whatever a version saved; otherwise only the missing parts are filled, so
    running it again changes nothing. `categories_of(version)` lists the version's category
    codes, for the same validation the admin screen applies. Returns (version code, what
    happened) pairs; the caller commits."""
    done = []
    for version in versions:
        after = clean(defaults() if reset else complete(version.dr_config))
        raise_if_invalid(after, categories_of(version))
        if version.dr_config == after:
            done.append((version.code, "already complete"))
            continue
        version.dr_config = after
        done.append((version.code, "reset to the standard" if reset else "filled"))
    return done
