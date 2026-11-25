"""BIANCA gap checks grouped by tab (`details`, `impact`, `dependencies`, `recovery`).

Follows the same single-source pattern as `services/scca/gaps.py`: every rule uses the BIA's
own inputs and active configuration (`config.load(bia)`), and never blocks Submit.
"""

from __future__ import annotations

from ...models import BiancaAssessment
from . import calculator as calc
from . import completeness, config

TABS = ("details", "impact", "dependencies", "recovery")


def _is_wfh(strategy: str | None) -> bool:
    if completeness.works_from_home(strategy):
        return True
    text = (strategy or "").strip().lower()
    return "wfh" in text


def gap_list(bia: BiancaAssessment) -> dict[str, list[str]]:
    """Return `{tab: [message, ...]}` for Details, Impact, Dependencies and Recovery."""
    cfg = config.load(bia)
    gaps: dict[str, list[str]] = {tab: [] for tab in TABS}

    # 1. Details / RA Questionnaire
    if (
        bia.ra_considers_bc is False
        and bia.ra_controls_included is False
        and not (bia.ra_justification or "").strip()
    ):
        gaps["details"].append(
            "Risk assessment justification is missing "
            "(BC not considered and no BC controls included)."
        )

    alt_by_cat = getattr(cfg, "ALTERNATE_SITE_BY_CATEGORY", None) or {}
    rto_reaches = False

    for number, fn in enumerate(bia.functions, 1):
        where = f"Function {number} ({fn.name})"
        category = fn.category or calc.category_for(fn.expected_mtd, cfg)

        # 2. Impact (Part 1 & Part 2a Expected vs Suggested MTD)
        if calc.mtd_within_suggested(fn.expected_mtd, fn.suggested_mtd, cfg) is False:
            gaps["impact"].append(
                f"{where}: Expected MTD ({fn.expected_mtd}) is longer than "
                f"Suggested MTD ({fn.suggested_mtd})."
            )
        suggested_rule = calc.suggested_for_impact(fn, cfg)
        if (
            suggested_rule
            and fn.suggested_mtd
            and calc.mtd_hours(fn.suggested_mtd, cfg) != calc.mtd_hours(suggested_rule, cfg)
        ):
            gaps["impact"].append(
                f"{where}: Suggested MTD ({fn.suggested_mtd}) differs from the Part 1 "
                f"impact rule ({suggested_rule})."
            )

        # 3. Dependencies (Part 2a IT & Part 2b Upstream/Downstream)
        for slot, row in enumerate(fn.it_dependencies, 1):
            if (
                row.application_name
                and row.application_name.strip().upper() == "NA"
                and row.application_id is None
            ):
                continue
            app_label = row.application_name or f"IT system {slot}"
            for message in calc.daat(fn.expected_mtd, row.rto, row.backlog_hours, cfg).warnings:
                gaps["dependencies"].append(f"{where} > {app_label}: {message}")
            if (
                calc.workaround_gap_required(
                    fn.expected_mtd, row.rto, row.workaround, row.system_usage, cfg
                )
                and not (row.gaps or "").strip()
            ):
                gaps["dependencies"].append(
                    f"{where} > {app_label}: Workaround Critical Gaps note is required "
                    "(RTO > Expected MTD, no workaround, full dependency)."
                )
            if calc.rto_reaches_mtd(fn.expected_mtd, row.rto, cfg):
                rto_reaches = True

        for side, label in (("up", "Upstream"), ("down", "Downstream")):
            for row in fn.dependencies:
                dep_name = (getattr(row, f"{side}_name") or "").strip()
                if not dep_name or dep_name.upper() == "NA":
                    continue
                reasons = calc.dependency_needs_justification(
                    fn.planned_capacity,
                    fn.expected_mtd,
                    getattr(row, f"{side}_capacity"),
                    getattr(row, f"{side}_mtd"),
                    cfg,
                )
                if not reasons:
                    continue
                has_just = bool(
                    (getattr(row, f"{side}_justification") or "").strip()
                    or (bia.justification_dependency or "").strip()
                )
                detail = " ".join(reasons)
                if not has_just:
                    gaps["dependencies"].append(
                        f"{where} > {label} ({dep_name}): Justification is missing ({detail})."
                    )
                else:
                    gaps["dependencies"].append(f"{where} > {label} ({dep_name}): {detail}")

        # 4. Recovery (Part 3)
        if not _is_wfh(fn.alt_site_strategy):
            cur = fn.seats_current or 0
            req = fn.seats_required or 0
            if cur < req:
                shortfall = req - cur
                unit = "seat" if shortfall == 1 else "seats"
                gaps["recovery"].append(
                    f"{where}: BCP seat shortage of {shortfall} {unit} at alternate site "
                    f"(current {cur}, required {req})."
                )

        if category and fn.alt_site_strategy and fn.alt_site_strategy != "—":
            allowed = alt_by_cat.get(category) or []
            if allowed and fn.alt_site_strategy not in allowed:
                gaps["recovery"].append(
                    f"{where}: Alternate site strategy ({fn.alt_site_strategy}) is outside "
                    f"{category} guidance ({' / '.join(allowed)})."
                )

        if category == "Business Critical" and (
            not (fn.vital_record or "").strip()
            or fn.vital_record == "—"
            or not (fn.vital_record_location or "").strip()
            or fn.vital_record_location == "—"
        ):
            gaps["recovery"].append(
                f"{where}: Business Critical function is missing vital record or storage location."
            )

        if (fn.total_staff or 0) > 0 and (fn.staff_required or 0) > (fn.total_staff or 0):
            gaps["recovery"].append(
                f"{where}: Required recovery staff ({fn.staff_required}) exceeds total staff "
                f"({fn.total_staff})."
            )

    if rto_reaches and not (bia.justification_rto or "").strip():
        gaps["dependencies"].append(
            "Part 2a RTO justification is missing "
            "(at least one IT RTO reaches or exceeds Expected MTD)."
        )

    return gaps
