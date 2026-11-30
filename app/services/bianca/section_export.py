"""Excel (.xlsx) export builders for every section of BIANCA Monitoring Detail."""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..sanitize import append_safe
from ..scca.workdays import local_today

DETAIL_SECTIONS: tuple[str, ...] = (
    "details",
    "impact",
    "dependencies",
    "recovery",
    "timings",
    "signoff",
    "appendix",
    "all",
)

SECTION_TITLES: dict[str, str] = {
    "details": "Details & personnel",
    "impact": "Impact assessment",
    "dependencies": "IT & non-IT dependencies",
    "recovery": "Recovery strategies",
    "timings": "Critical timings",
    "signoff": "Sign-off",
    "appendix": "Appendix",
    "all": "All sections",
}

_BRAND = "790008"
_TITLE_FONT = Font(bold=True, size=13, color=_BRAND)
_SUBTITLE_FONT = Font(size=10, color="475569")
_SECTION_FONT = Font(bold=True, size=11, color=_BRAND)
_HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
_HEADER_FILL = PatternFill("solid", fgColor=_BRAND)
_ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")
_WHITE_FILL = PatternFill("solid", fgColor="FFFFFF")
_TOTAL_FILL = PatternFill("solid", fgColor="F1F5F9")
_TOTAL_FONT = Font(bold=True, size=10, color="0F172A")
_BODY_FONT = Font(size=10, color="0F172A")
_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)
_HEADER_ALIGN = Alignment(vertical="center", horizontal="left", wrap_text=True)
_BODY_ALIGN = Alignment(vertical="top", horizontal="left", wrap_text=True)
_NUM_ALIGN = Alignment(vertical="top", horizontal="right", wrap_text=True)


def detail_section_filename(detail: dict[str, Any], section: str) -> str:
    ref = str(detail.get("ref_no") or f"BIA-{detail.get('id', 'export')}")
    safe_ref = re.sub(r"[^A-Za-z0-9._-]+", "-", ref).strip("-") or "BIA"
    suffix = "monitoring-all-sections" if section == "all" else f"monitoring-{section}"
    return f"{safe_ref}-{suffix}.xlsx"


def _text(value: Any, fallback: str = "—") -> str:
    if value is None:
        return fallback
    raw = str(value).strip()
    return raw if raw else fallback


def _append_banner(ws, detail: dict[str, Any], section_title: str) -> None:
    group = detail.get("group") or {}
    ref_no = _text(detail.get("ref_no"), f"BIA-{detail.get('id', '')}")
    subtitle = (
        f"{ref_no} · {_text(group.get('name'))} "
        f"({_text(group.get('directorate'))} › {_text(group.get('sub_directorate'))})"
    )
    status_label = _text(
        detail.get("status_detail_label")
        or detail.get("status_group_label")
        or detail.get("status")
    )
    meta = (
        f"Section: {section_title} · Status: {status_label} · "
        f"Assessment date: {_text(detail.get('assessment_date'))} · "
        f"Exported: {local_today().isoformat()}"
    )

    append_safe(ws, [f"BIANCA Monitoring Detail — {section_title}"])
    ws[ws.max_row][0].font = _TITLE_FONT
    append_safe(ws, [subtitle])
    ws[ws.max_row][0].font = _SUBTITLE_FONT
    append_safe(ws, [meta])
    ws[ws.max_row][0].font = _SUBTITLE_FONT


def _append_table(
    ws,
    heading: str | None,
    columns: list[str],
    rows: list[list[Any]],
    *,
    numeric_cols: set[int] | None = None,
    currency_cols: set[int] | None = None,
    last_row_total: bool = False,
) -> None:
    num_cols = numeric_cols or set()
    curr_cols = currency_cols or set()
    append_safe(ws, [])
    if heading:
        append_safe(ws, [heading])
        ws[ws.max_row][0].font = _SECTION_FONT

    append_safe(ws, columns)
    header_idx = ws.max_row
    ws.row_dimensions[header_idx].height = 24
    for col_idx in range(1, len(columns) + 1):
        cell = ws.cell(row=header_idx, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _BORDER
        cell.alignment = _HEADER_ALIGN

    for row_pos, row_values in enumerate(rows):
        padded = list(row_values) + [""] * max(0, len(columns) - len(row_values))
        append_safe(ws, padded[: len(columns)])
        cur_row = ws.max_row
        is_total = last_row_total and row_pos == len(rows) - 1
        fill = _TOTAL_FILL if is_total else (_ZEBRA_FILL if row_pos % 2 else _WHITE_FILL)
        font = _TOTAL_FONT if is_total else _BODY_FONT
        for col_idx in range(1, len(columns) + 1):
            cell = ws.cell(row=cur_row, column=col_idx)
            cell.fill = fill
            cell.font = font
            cell.border = _BORDER
            zero_based = col_idx - 1
            if zero_based in curr_cols or zero_based in num_cols:
                cell.alignment = _NUM_ALIGN
                if zero_based in curr_cols and isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0"
            else:
                cell.alignment = _BODY_ALIGN


def _finalize_sheet(ws) -> None:
    ws.views.sheetView[0].showGridLines = True
    col_widths: dict[int, int] = {}
    for row in ws.iter_rows(min_row=4):
        for cell in row:
            if cell.value is None:
                continue
            longest_line = max((len(part) for part in str(cell.value).splitlines()), default=0)
            col_widths[cell.column] = max(
                col_widths.get(cell.column, 10), min(longest_line + 4, 48)
            )
    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = max(width, 12)


def _new_sheet(wb: Workbook, title: str, detail: dict[str, Any], banner_title: str):
    ws = wb.create_sheet(title=title[:31])
    _append_banner(ws, detail, banner_title)
    return ws


def _build_details(wb: Workbook, detail: dict[str, Any]) -> None:
    ws = _new_sheet(wb, "Details & personnel", detail, "Details & personnel")
    group = detail.get("group") or {}
    notes = detail.get("notes") or {}
    coord = detail.get("coordinator") or {}
    alt = detail.get("alt_coordinator") or {}
    ra = detail.get("ra_questionnaire") or {}

    info_rows = [
        ["BIA reference no.", _text(detail.get("ref_no"))],
        ["Period year", detail.get("period_year") or "—"],
        ["Assessment date", _text(detail.get("assessment_date"))],
        ["Approved at", _text(detail.get("approved_at"))],
        ["Next renewal due", _text(detail.get("renewal_date"))],
        [
            "Status",
            _text(
                detail.get("status_detail_label")
                or detail.get("status_group_label")
                or detail.get("status")
            ),
        ],
        ["Reason", _text(detail.get("reason"))],
        ["Config version", _text(detail.get("config_version"))],
        ["Created by", _text(detail.get("created_by"))],
        ["Directorate", _text(group.get("directorate"))],
        ["Sub-directorate", _text(group.get("sub_directorate"))],
        ["Group", f"{_text(group.get('name'))} ({_text(group.get('code'))})"],
        ["Group description", _text(group.get("description"))],
        [
            "Main work location",
            f"{_text(group.get('main_building'))} — {_text(group.get('main_address'))}",
        ],
        [
            "Alternate work location",
            f"{_text(group.get('alt_building'))} — {_text(group.get('alt_address'))}",
        ],
        ["Group recovery strategy", _text(group.get("recovery_strategy"))],
    ]
    _append_table(ws, "Assessment & Group Information", ["Field", "Value"], info_rows)

    def _coord_contact(person: dict[str, Any]) -> str:
        parts = [
            p
            for p in (
                person.get("nik"),
                person.get("email"),
                person.get("phone"),
                person.get("phone_2"),
            )
            if p
        ]
        return " | ".join(str(p) for p in parts) or "—"

    group_users = detail.get("group_users") or []
    dir_users = detail.get("directorate_users") or []
    people_rows = [
        ["BCM Coordinator", _text(coord.get("name")), _coord_contact(coord)],
        ["Alternate Coordinator", _text(alt.get("name")), _coord_contact(alt)],
        [
            "Group BIA Users",
            ", ".join(u.get("name", "") for u in group_users if u.get("name")) or "—",
            f"{len(group_users)} user(s)",
        ],
        [
            "Directorate Leaders",
            ", ".join(
                f"{u.get('name', '')} ({u.get('org_level') or 'Leader'})"
                for u in dir_users
                if u.get("name")
            )
            or "—",
            f"{len(dir_users)} leader(s)",
        ],
    ]
    _append_table(
        ws, "BCM Coordinators & Users", ["Role", "Name(s)", "Contact / Count"], people_rows
    )

    ra_rows: list[list[Any]] = [
        ["Total personnel", ra.get("total_staff", 0), "Total staff in group"],
    ]
    breakdown = ra.get("personnel_breakdown") or []
    if breakdown:
        for item in breakdown:
            ra_rows.append(
                [
                    item.get("label") or item.get("code") or "Personnel",
                    item.get("count", 0),
                    _text(item.get("note")),
                ]
            )
    else:
        ra_rows.extend(
            [
                ["Senior Mgmt (U1-U3)", ra.get("senior_mgmt", 0), "—"],
                ["Middle Mgmt (U4-U5)", ra.get("middle_mgmt", 0), "—"],
                ["Executive Mgr (U6-U9)", ra.get("executive_mgr", 0), "—"],
                ["Staff (U10-U11)", ra.get("staff", 0), "—"],
                ["Others", ra.get("others", 0), _text(ra.get("others_note"))],
            ]
        )
    ra_rows.extend(
        [
            ["Considers Business Continuity in RA", _text(ra.get("considered_bc")), "—"],
            ["Risk assessment tools used", _text(ra.get("tools_used")), "—"],
            ["Controls & mitigation included", _text(ra.get("controls_included")), "—"],
            ["Location RA completed", _text(ra.get("location_ra_completed")), "—"],
            [
                "RA justification",
                _text(notes.get("ra_justification")),
                "Required when BC is not considered/included",
            ],
        ]
    )
    _append_table(
        ws,
        "Personnel & Risk Assessment Questionnaire",
        ["Item", "Response / Count", "Notes"],
        ra_rows,
    )
    _finalize_sheet(ws)


def _trigger_text(fn: dict[str, Any]) -> str:
    triggers = fn.get("suggested_triggers") or []
    if not triggers:
        computed = fn.get("computed_suggested_mtd")
        return f"Fallback: {computed}" if computed else "—"
    period = fn.get("suggested_trigger_period") or fn.get("computed_suggested_mtd") or "—"
    return f"{period} ({', '.join(str(t) for t in triggers)})"


def _build_impact(wb: Workbook, detail: dict[str, Any]) -> None:
    functions = detail.get("functions") or []
    periods = detail.get("periods") or [
        "4 hours",
        "1 day",
        "2 days",
        "3 days",
        "5 days",
        "1 week",
        "2 weeks",
        "4 weeks",
    ]
    notes = detail.get("notes") or {}

    ws_sum = _new_sheet(wb, "Impact summary", detail, "Impact assessment — Summary")
    sum_rows = [
        [
            fn.get("seq_no"),
            _text(fn.get("name")),
            _text(fn.get("suggested_mtd")),
            _text(fn.get("computed_suggested_mtd")),
            _text(fn.get("expected_mtd")),
            "Yes"
            if fn.get("expected_within_suggested") is True
            else ("No" if fn.get("expected_within_suggested") is False else "—"),
            _text(fn.get("category")),
            fn.get("peak_loss", fn.get("fin_loss_w4", 0)) or 0,
            fn.get("reg_score_max", 0),
            fn.get("cust_score_max", 0),
            _trigger_text(fn),
        ]
        for fn in functions
    ]
    _append_table(
        ws_sum,
        "Part 1 & Part 2a: Business Function Impact Summary",
        [
            "No",
            "Business function",
            "Suggested MTD",
            "Computed Suggested MTD",
            "Expected MTD",
            "Within Suggested?",
            "Category",
            "Peak financial loss (IDR)",
            "Max Regulatory (A)",
            "Max Customer (B)",
            "Suggested MTD trigger",
        ],
        sum_rows,
        numeric_cols={0, 8, 9},
        currency_cols={7},
    )
    _append_table(
        ws_sum,
        "Part 1 Formula & Rating Justifications",
        ["Item", "Notes"],
        [
            ["Financial loss formula", _text(notes.get("loss_formula"))],
            ["Regulatory impact (A) justification", _text(notes.get("justification_regulatory"))],
            [
                "Customer service impact (B) justification",
                _text(notes.get("justification_customer")),
            ],
        ],
    )
    _finalize_sheet(ws_sum)

    ws_loss = _new_sheet(wb, "Financial loss", detail, "Impact assessment — Financial loss matrix")
    loss_rows: list[list[Any]] = []
    totals = [0] * len(periods)
    for fn in functions:
        vals = list(fn.get("losses") or [])
        padded_vals = [int(vals[i] or 0) if i < len(vals) else 0 for i in range(len(periods))]
        for i, amt in enumerate(padded_vals):
            totals[i] += amt
        loss_rows.append([fn.get("seq_no"), _text(fn.get("name")), *padded_vals])
    loss_rows.append(["", "Total across functions", *totals])
    _append_table(
        ws_loss,
        "Financial Loss Matrix (IDR)",
        ["No", "Business function", *periods],
        loss_rows,
        numeric_cols={0},
        currency_cols=set(range(2, 2 + len(periods))),
        last_row_total=True,
    )
    _finalize_sheet(ws_loss)

    ws_scores = _new_sheet(
        wb, "Reg & Cust scores", detail, "Impact assessment — Regulatory & Customer scores"
    )
    score_rows: list[list[Any]] = []
    for fn in functions:
        reg = list(fn.get("regulatory_scores") or [])
        cust = list(fn.get("customer_scores") or [])
        score_rows.append(
            [
                fn.get("seq_no"),
                _text(fn.get("name")),
                "Regulatory (A)",
                *[reg[i] if i < len(reg) else "—" for i in range(len(periods))],
                fn.get("reg_score_max", 0),
            ]
        )
        score_rows.append(
            [
                fn.get("seq_no"),
                _text(fn.get("name")),
                "Customer (B)",
                *[cust[i] if i < len(cust) else "—" for i in range(len(periods))],
                fn.get("cust_score_max", 0),
            ]
        )
    _append_table(
        ws_scores,
        "Regulatory (A) & Customer (B) Score Matrix",
        ["No", "Business function", "Dimension", *periods, "Max score"],
        score_rows,
        numeric_cols=set(range(3, 4 + len(periods))) | {0},
    )
    _finalize_sheet(ws_scores)


def _fn_has_dep_issue(fn: dict[str, Any]) -> bool:
    for dep in fn.get("it_dependencies") or []:
        if (
            dep.get("daat_negative")
            or dep.get("daat_warnings")
            or dep.get("rto_reaches_mtd")
            or dep.get("workaround_gap_required")
        ):
            return True
    for dep in fn.get("non_it_dependencies") or []:
        if dep.get("alignment_warnings"):
            return True
    return False


def _build_dependencies(wb: Workbook, detail: dict[str, Any], *, issues_only: bool = False) -> None:
    functions = detail.get("functions") or []
    filtered = [fn for fn in functions if _fn_has_dep_issue(fn)] if issues_only else functions
    filter_note = " (With gaps / alerts only)" if issues_only else ""

    ws_it = _new_sheet(wb, "IT dependencies", detail, f"IT & non-IT dependencies — IT{filter_note}")
    it_rows: list[list[Any]] = []
    for fn in filtered:
        it_deps = fn.get("it_dependencies") or []
        if not it_deps:
            it_rows.append(
                [
                    fn.get("seq_no"),
                    _text(fn.get("name")),
                    _text(fn.get("expected_mtd")),
                    "—",
                    "—",
                    "No IT dependencies recorded",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                ]
            )
            continue
        for dep in it_deps:
            alerts = list(dep.get("daat_warnings") or [])
            if dep.get("rto_reaches_mtd"):
                alerts.append("RTO reaches/exceeds Expected MTD")
            if dep.get("workaround_gap_required"):
                alerts.append("Missing critical dependency gap note")
            it_rows.append(
                [
                    fn.get("seq_no"),
                    _text(fn.get("name")),
                    _text(fn.get("expected_mtd")),
                    "Others (Custom)" if dep.get("is_other") else "Listed Application",
                    _text(dep.get("app_code")),
                    _text(dep.get("app_name")),
                    _text(dep.get("rto")),
                    _text(dep.get("rpo")),
                    _text(dep.get("workaround")),
                    _text(dep.get("backlog_time")),
                    _text(dep.get("daat")),
                    _text(dep.get("system_usage")),
                    _text(dep.get("critical_gap")),
                    "; ".join(str(a) for a in alerts) or "—",
                ]
            )
    _append_table(
        ws_it,
        f"IT Application Dependencies (Part 2a){filter_note}",
        [
            "No",
            "Business function",
            "Expected MTD",
            "Source",
            "App code",
            "Application name",
            "RTO",
            "RPO",
            "Workaround",
            "Backlog time",
            "DAAT",
            "System usage",
            "Critical gap note",
            "Alerts",
        ],
        it_rows,
        numeric_cols={0},
    )
    _finalize_sheet(ws_it)

    ws_nonit = _new_sheet(
        wb, "Non-IT dependencies", detail, f"IT & non-IT dependencies — Non-IT{filter_note}"
    )
    nonit_rows: list[list[Any]] = []
    for fn in filtered:
        nonit_deps = fn.get("non_it_dependencies") or []
        if not nonit_deps:
            nonit_rows.append(
                [
                    fn.get("seq_no"),
                    _text(fn.get("name")),
                    _text(fn.get("expected_mtd")),
                    _text(fn.get("planned_capacity")),
                    "—",
                    "No non-IT dependencies recorded",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                ]
            )
            continue
        for dep in nonit_deps:
            alerts = list(dep.get("alignment_warnings") or [])
            nonit_rows.append(
                [
                    fn.get("seq_no"),
                    _text(fn.get("name")),
                    _text(fn.get("expected_mtd")),
                    _text(fn.get("planned_capacity")),
                    _text(dep.get("direction")),
                    _text(dep.get("party_name")),
                    _text(dep.get("planned_capacity")),
                    _text(dep.get("expected_mtd")),
                    _text(dep.get("sla")),
                    _text(dep.get("is_outsourcing")),
                    _text(dep.get("is_material")),
                    _text(dep.get("justification")),
                    "; ".join(str(a) for a in alerts) or "—",
                ]
            )
    _append_table(
        ws_nonit,
        f"Upstream & Downstream Non-IT Dependencies (Part 2b){filter_note}",
        [
            "No",
            "Business function",
            "Fn Expected MTD",
            "Fn Planned capacity",
            "Direction",
            "Party / Group",
            "Party Planned capacity",
            "Party Expected MTD",
            "SLA",
            "Outsourcing",
            "Material",
            "Justification",
            "Alignment alerts",
        ],
        nonit_rows,
        numeric_cols={0},
    )
    _finalize_sheet(ws_nonit)

    notes = detail.get("notes") or {}
    ws_notes = _new_sheet(
        wb, "Dependency notes", detail, "IT & non-IT dependencies — Justifications"
    )
    _append_table(
        ws_notes,
        "Part 2a & Part 2b Justifications",
        ["Item", "Notes"],
        [
            ["Part 2a RTO & workaround justification", _text(notes.get("justification_rto"))],
            [
                "Part 2b Non-IT alignment justification",
                _text(notes.get("justification_dependency")),
            ],
        ],
    )
    _finalize_sheet(ws_notes)


def _build_recovery(wb: Workbook, detail: dict[str, Any]) -> None:
    ws = _new_sheet(wb, "Recovery strategies", detail, "Recovery strategies (Part 3)")
    functions = detail.get("functions") or []
    rows = []
    for fn in functions:
        eq = fn.get("equipment") or {}
        rows.append(
            [
                fn.get("seq_no"),
                _text(fn.get("name")),
                _text(fn.get("planned_capacity")),
                _text(fn.get("category")),
                _text(fn.get("expected_mtd")),
                fn.get("total_staff", 0),
                fn.get("required_staff", 0),
                _text(fn.get("recovery_level")),
                _text(fn.get("prioritization_strategy")),
                _text(fn.get("outstanding_strategy")),
                _text(fn.get("alt_site_strategy")),
                fn.get("bcp_seats_current", 0),
                fn.get("bcp_seats_required", 0),
                eq.get("pc", 0),
                eq.get("phone", 0),
                eq.get("fax", 0),
                eq.get("copier", 0),
                _text(eq.get("others")),
                _text(fn.get("vital_record")),
                _text(fn.get("vital_record_location")),
            ]
        )
    _append_table(
        ws,
        "Part 3: Recovery Strategies, Staffing, BCP Seats, Equipment & Vital Records",
        [
            "No",
            "Name of business function",
            "Planned capacity",
            "Category",
            "Expected MTD",
            "Total staff",
            "Staff required",
            "Recovery level",
            "Prioritization strategy",
            "Outstanding strategy",
            "Alternate site strategy",
            "BCP seats (Current)",
            "BCP seats (Required)",
            "PC",
            "Phone",
            "Fax",
            "Copier",
            "Other equipment",
            "Vital records",
            "Vital record location",
        ],
        rows,
        numeric_cols={0, 5, 6, 11, 12, 13, 14, 15, 16},
    )
    _finalize_sheet(ws)


def _build_timings(wb: Workbook, detail: dict[str, Any]) -> None:
    ws = _new_sheet(wb, "Critical timings", detail, "Critical timings (Part 4)")
    functions = detail.get("functions") or []
    rows = [
        [
            fn.get("seq_no"),
            _text(fn.get("name")),
            _text(fn.get("category")),
            _text(fn.get("description")),
            _text(fn.get("frequency")),
            _text(fn.get("critical_timing")),
            _text(fn.get("critical_activity")),
        ]
        for fn in functions
    ]
    _append_table(
        ws,
        "Part 4: Critical Timing, Frequency & Activities",
        [
            "No",
            "Business function",
            "Category",
            "Brief description",
            "Frequency",
            "Critical timing",
            "Activity performed",
        ],
        rows,
        numeric_cols={0},
    )
    _finalize_sheet(ws)


def _build_signoff(wb: Workbook, detail: dict[str, Any]) -> None:
    ws = _new_sheet(wb, "Sign-off & history", detail, "Sign-off & approval history")
    signoff_rows = [
        [
            _text(step.get("label")),
            _text(step.get("title")),
            _text(step.get("signer_name")),
            _text(step.get("signer_title")),
            _text(step.get("status")).capitalize(),
            _text(step.get("signed_at")),
            _text(step.get("decision_note")),
        ]
        for step in (detail.get("signoffs") or [])
    ]
    _append_table(
        ws,
        "Approval Sign-off Steps",
        [
            "Step",
            "Role title",
            "Signer name",
            "Signer title",
            "Status",
            "Signed at",
            "Decision note",
        ],
        signoff_rows or [["—", "No sign-off steps recorded", "—", "—", "—", "—", "—"]],
    )

    comments = detail.get("comments") or []
    comment_rows = [
        [
            _text(c.get("tab")),
            _text(c.get("author"), "Approver"),
            _text(c.get("role_title")),
            _text(c.get("body")),
            _text(c.get("created_at")),
        ]
        for c in comments
    ]
    _append_table(
        ws,
        "Review Comments",
        ["Section / Tab", "Author", "Role", "Comment", "Created at"],
        comment_rows or [["—", "—", "—", "No review comments recorded", "—"]],
    )

    events = detail.get("events") or []
    event_rows = [
        [
            _text(ev.get("action")).replace("_", " ").capitalize(),
            _text(ev.get("role_title")),
            _text(ev.get("actor")),
            _text(ev.get("note")),
            _text(ev.get("created_at")),
        ]
        for ev in events
    ]
    _append_table(
        ws,
        "Approval & Reminder History",
        ["Action", "Role", "Actor", "Note", "Timestamp"],
        event_rows or [["—", "—", "—", "No approval events recorded", "—"]],
    )

    attestation = (detail.get("guides") or {}).get("attestation")
    if attestation:
        _append_table(
            ws,
            "Management Attestation",
            ["Config Version", "Attestation Text"],
            [[_text(detail.get("config_version"), "active"), str(attestation)]],
        )
    _finalize_sheet(ws)


def _build_appendix(wb: Workbook, detail: dict[str, Any]) -> None:
    ws = _new_sheet(
        wb, "Appendix summary", detail, "Appendix — Business Function Criticality Summary"
    )
    group = detail.get("group") or {}
    _append_table(
        ws,
        "Criticality Overview",
        ["Field", "Value"],
        [
            ["Sub-directorate", _text(group.get("sub_directorate"))],
            ["Group", _text(group.get("name"))],
            ["Highest category", _text(detail.get("highest_category"))],
            ["Shortest Expected MTD", _text(detail.get("shortest_mtd"))],
        ],
    )

    fn_rows = [
        [
            fn.get("seq_no"),
            _text(fn.get("name")),
            _text(fn.get("category")),
            _text(fn.get("expected_mtd")),
        ]
        for fn in (detail.get("functions") or [])
    ]
    _append_table(
        ws,
        "Business Function Criticality Summary (For BCM Use Only)",
        ["No", "Business function", "Business function category", "Expected MTD"],
        fn_rows,
        numeric_cols={0},
    )

    org = detail.get("org_structure")
    if org:
        _append_table(
            ws,
            "Organizational Structure Attachment",
            ["Filename", "Content type", "Size (bytes)", "Uploaded by", "Uploaded at"],
            [
                [
                    _text(org.get("filename")),
                    _text(org.get("content_type")),
                    org.get("size", 0),
                    _text(org.get("uploaded_by")),
                    _text(org.get("uploaded_at")),
                ]
            ],
            numeric_cols={2},
        )
    _finalize_sheet(ws)


def render_detail_section_xlsx(
    detail: dict[str, Any],
    section: str,
    *,
    issues_only: bool = False,
) -> bytes:
    """Render one Monitoring Detail section (or all sections) as an Excel workbook."""
    if section not in DETAIL_SECTIONS:
        raise ValueError(f"Unsupported section: {section}")

    wb = Workbook()
    default_sheet = wb.active

    if section in ("details", "all"):
        _build_details(wb, detail)
    if section in ("impact", "all"):
        _build_impact(wb, detail)
    if section in ("dependencies", "all"):
        _build_dependencies(wb, detail, issues_only=issues_only and section == "dependencies")
    if section in ("recovery", "all"):
        _build_recovery(wb, detail)
    if section in ("timings", "all"):
        _build_timings(wb, detail)
    if section in ("appendix", "all"):
        _build_appendix(wb, detail)
    if section in ("signoff", "all"):
        _build_signoff(wb, detail)

    if default_sheet is not None and default_sheet in wb.worksheets and len(wb.worksheets) > 1:
        wb.remove(default_sheet)

    out = BytesIO()
    wb.save(out)
    return out.getvalue()
