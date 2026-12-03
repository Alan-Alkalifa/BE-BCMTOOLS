"""Is a BIA complete? The same check serves the web form's Submit and the Excel upload.

`problems()` lists what is missing or wrong (blocking); `warnings()` lists what the workbook's
notes ask to look at but doesn't stop a BIA (DAAT that can't be trusted, an Expected MTD longer
than the Suggested one). Both name the place like the workbook does: "Function 3 (Payments) >
Part 2a > IT system 1 > Workaround".
"""

from __future__ import annotations

import re

from . import calculator as calc
from . import config

HEADER_REQUIRED = {
    "directorate": "Directorate",
    "sub_directorate": "Sub Directorate",
    "org_group": "Group",
    "group_description": "Group description",
    "recovery_strategy": "Recovery strategy",
    "bcm_coordinator": "BCM Coordinator name",
    "bcm_coordinator_nik": "BCM Coordinator NIK",
    "bcm_coordinator_phone": "BCM Coordinator phone",
    "bcm_coordinator_email": "BCM Coordinator email",
    "ra_considers_bc": "Risk assessment considers business continuity",
    "ra_controls_included": "Risk assessment controls included",
    "ra_completed": "RA questionnaire completed",
}
# Part 3's resources and BCP seats at the alternate site: not asked when the function works from
# home (the workbook's heading: "... at alternate site ... (exclude work from home)").
RESOURCES = {"res_pc", "res_phone", "res_fax", "res_copier", "seats_current", "seats_required"}


def works_from_home(strategy: str | None) -> bool:
    return bool(strategy) and "work from home" in strategy.lower()


FUNCTION_REQUIRED = {
    "suggested_mtd": "Suggested MTD",
    "expected_mtd": "Expected MTD",
    "planned_capacity": "Planned capacity",
    "total_staff": "Total staff",
    "staff_required": "Staff required",
    "recovery_level": "Recovery level",
    "prioritization_strategy": "Prioritization strategy",
    "outstanding_strategy": "Outstanding strategy",
    "alt_site_strategy": "Alternate site strategy",
    "seats_current": "Current seats",
    "seats_required": "Seats required",
    "res_pc": "PC",
    "res_phone": "Phone",
    "res_fax": "Fax",
    "res_copier": "Copier",
    "vital_record": "Vital records",
    "vital_record_location": "Vital records location",
    "description": "Function description",
    "frequency": "Frequency",
    "critical_timings": "Critical timings",
    "critical_activity": "Critical activity",
}


def _drops(label: str, periods, values) -> list[str]:
    """Where the impact goes down over time: a longer disruption never loses less or scores lower
    than a shorter one (MoM 3 Dec). Cumulative loss and each score row are checked apart."""
    found = []
    shown_before = None
    before = None
    for name, value in zip(periods, values, strict=False):
        if not isinstance(value, int | float) or isinstance(value, bool):
            continue
        if before is not None and value < before:
            show = (lambda number: f"IDR {number:,.0f}") if label == "Cumulative loss" else str
            found.append(
                f"{name} ({show(value)}) is less than {shown_before} ({show(before)}): it can't go"
                " down over time."
            )
        before, shown_before = value, name
    return found


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


ORG_STRUCTURE_MISSING = "RA Questionnaire > The Group's organisation structure is required."


# "Others" (a grade asking who they are) in rows of a label and a number, as the form keeps them in
# the note: "Contract staff (5); Outsourced (3)".
OTHER_ROW = re.compile(r"^(.*?)\s*\((\d*)\)$")


def other_rows(note: str | None) -> list[tuple[str, int | None]] | None:
    """The rows of an Others note; None for a note typed as plain text (the workbook's)."""
    if not note or not note.strip():
        return None
    matches = [OTHER_ROW.match(part) for part in re.split(r";\s*", note.strip())]
    if not all(matches):
        return None
    return [(m.group(1).strip(), int(m.group(2)) if m.group(2) else None) for m in matches]


def problems(bia, files: bool = True) -> list[str]:
    """What Submit needs and the BIA lacks. `files=False` leaves out the attached files (an Excel
    import can't carry them; they're attached on the web)."""
    from .assessments import staff_counts

    cfg = config.load(bia)
    found: list[str] = []
    counts = staff_counts(bia)
    notes = bia.personnel_notes or {"staff_others": bia.staff_others_note}
    for grade in cfg.GRADES:
        if grade["active"] and _blank(counts.get(grade["code"])):
            found.append(f"RA Questionnaire > {config.grade_label(grade)} head count is required.")
        if (
            grade["requires_note"]
            and (counts.get(grade["code"]) or 0) > 0
            and _blank(notes.get(grade["code"]))
        ):
            found.append(f"RA Questionnaire > Please specify the {grade['label']} grade.")
        for i, (who, many) in enumerate(other_rows(notes.get(grade["code"])) or [], start=1):
            if not who:
                found.append(f"RA Questionnaire > {grade['label']} {i}: say who they are.")
            if not many or many < 1:
                found.append(f"RA Questionnaire > {grade['label']} {i}: say how many.")
    if files and not any(row.purpose == "org_structure" for row in bia.attachments):
        found.append(ORG_STRUCTURE_MISSING)
    for field, label in HEADER_REQUIRED.items():
        # A phone no longer active (or missing from the directory) is given in the additional one.
        if field.endswith("_phone") and not _blank(getattr(bia, f"{field}_2", None)):
            continue
        if _blank(getattr(bia, field)):
            found.append(f"Sign Off / RA Questionnaire > {label} is required.")
    # Alternate BCM Coordinators are optional (MoM 26 Nov); one that is added is filled in.
    for number, row in enumerate(bia.alternates, 1):
        where = f"Sign Off Page > Alternate BCM Coordinator {number}"
        if _blank(row.name):
            found.append(f"{where}: pick the person.")
            continue
        for name, label in (("nik", "NIK"), ("email", "email")):
            if _blank(getattr(row, name)):
                found.append(f"{where}: {label} is required.")
        if _blank(row.phone) and _blank(row.phone_2):
            found.append(f"{where}: phone is required.")
    for side, label in (("main", "Main location"), ("alt", "Alternate location")):
        if getattr(bia, f"{side}_location_mode") is None:
            if getattr(bia, f"{side}_location_id") is None:
                found.append(f"Sign Off / RA Questionnaire > {label} is required.")
            if _blank(getattr(bia, f"{side}_floor")):
                found.append(f"Sign Off / RA Questionnaire > {label} floor is required.")
    if bia.ra_considers_bc is False and bia.ra_controls_included is False:
        if _blank(bia.ra_justification):
            found.append("Sign Off Page > Risk assessment justification is required.")
    elif bia.ra_considers_bc and _blank(bia.ra_tools):
        found.append("Sign Off Page > Risk assessment tools are required.")
    if not bia.functions:
        found.append("Add at least one business function.")

    rto_note = False
    # A function has at most the Group's staff (RA questionnaire); fewer is fine.
    personnel = sum(int(count or 0) for count in (bia.personnel_counts or {}).values())
    for number, fn in enumerate(bia.functions, 1):
        where = f"Function {number} ({fn.name})"
        if personnel and fn.total_staff is not None and fn.total_staff > personnel:
            found.append(
                f"{where} > Total staff ({fn.total_staff}) is more than the Group's {personnel}"
                " personnel on the RA Questionnaire."
            )
        for field, label in FUNCTION_REQUIRED.items():
            if (
                field in {"vital_record", "vital_record_location"}
                and fn.category != "Business Critical"
            ):
                continue
            if field in RESOURCES and works_from_home(fn.alt_site_strategy):
                continue
            if _blank(getattr(fn, field)):
                found.append(f"{where} > {label} is required.")
        for label, values in (
            ("Cumulative loss", fn.loss),
            ("Regulatory score", fn.regulatory_scores),
            ("Customer score", fn.customer_scores),
        ):
            padded = list(values or []) + [None] * len(cfg.PERIODS)
            gaps = [name for name, value in zip(cfg.PERIODS, padded, strict=False) if value is None]
            if gaps:
                found.append(f"{where} > Part 1 > {label} is empty for {', '.join(gaps)}.")
            found.extend(
                f"{where} > Part 1 > {label}: {drop}" for drop in _drops(label, cfg.PERIODS, padded)
            )
        # Part 2a: an IT system is optional; one that is added is filled in.
        for slot, row in enumerate(fn.it_dependencies, 1):
            here = f"{where} > Part 2a > IT system {slot}"
            if _blank(row.application_name):
                found.append(f"{here} > System is required.")
                continue
            if row.application_name.strip().upper() == "NA" and row.application_id is None:
                continue
            for field, label in (
                ("rto", "RTO"),
                ("rpo", "RPO"),
                ("workaround", "Workaround"),
                ("backlog_hours", "Time to clear backlog"),
                ("system_usage", "System usage"),
            ):
                if _blank(getattr(row, field)):
                    found.append(f"{here} > {label} is required.")
            if calc.workaround_gap_required(
                fn.expected_mtd, row.rto, row.workaround, row.system_usage, cfg
            ) and _blank(row.gaps):
                found.append(
                    f"{here} > Workaround critical gaps are required "
                    "(RTO > MTD, no workaround, full dependency)."
                )
            rto_note = rto_note or bool(calc.rto_reaches_mtd(fn.expected_mtd, row.rto, cfg))
        # Part 2b: upstreams and downstreams are optional; one that is added is filled in.
        for side, label in (("up", "Upstream"), ("down", "Downstream")):
            entries = [row for row in fn.dependencies if not _blank(getattr(row, f"{side}_name"))]
            for number, row in enumerate(entries, 1):
                here = f"{where} > Part 2b > {label} {number}"
                if getattr(row, f"{side}_name").strip().upper() == "NA":
                    continue
                for field, text in (
                    ("capacity", "planned capacity"),
                    ("mtd", "MTD"),
                    ("sla", "SLA"),
                    ("outsourced", "outsourced"),
                    ("material", "material"),
                ):
                    if _blank(getattr(row, f"{side}_{field}")):
                        found.append(f"{here} > {text[0].upper()}{text[1:]} is required.")
                reasons = calc.dependency_needs_justification(
                    fn.planned_capacity,
                    fn.expected_mtd,
                    getattr(row, f"{side}_capacity"),
                    getattr(row, f"{side}_mtd"),
                    cfg,
                )
                # Justified on its row (web), or in the sheet's one box (an Excel upload).
                if (
                    reasons
                    and _blank(getattr(row, f"{side}_justification"))
                    and _blank(bia.justification_dependency)
                ):
                    found.append(
                        f"{here} > Justification is required: " + " ".join(reasons).lower()
                    )
    if rto_note and _blank(bia.justification_rto):
        found.append(
            "Part 2a note > RTO justification is required (an RTO reaches the Expected MTD)."
        )
    return found


def warnings(bia) -> list[str]:
    cfg = config.load(bia)
    found: list[str] = []
    for number, fn in enumerate(bia.functions, 1):
        where = f"Function {number} ({fn.name})"
        if calc.mtd_within_suggested(fn.expected_mtd, fn.suggested_mtd, cfg) is False:
            found.append(f"{where} > Expected MTD is longer than the Suggested MTD.")
        for slot, row in enumerate(fn.it_dependencies, 1):
            if row.application_name and row.application_name.strip().upper() == "NA":
                continue
            for message in calc.daat(fn.expected_mtd, row.rto, row.backlog_hours, cfg).warnings:
                found.append(f"{where} > IT system {slot} > {message}")
    return found
