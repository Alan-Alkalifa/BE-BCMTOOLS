"""Single-record BCP Approval Summary PDF for approvers and email-action reviewers."""

from __future__ import annotations

import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from ...models import BcpPlan, User
from ..admin.mail_layout import LOGO_PATH
from ..scca.workdays import local, local_today, now_utc
from . import approval, config, sync

MIME_TYPE = "application/pdf"
PAGE = landscape(A4)
MARGIN = 12 * mm
WIDTH = PAGE[0] - 2 * MARGIN

CIMB_RED = colors.HexColor("#790008")
NAVY = colors.HexColor("#1F3864")
LIGHT = colors.HexColor("#F8FAFC")
GRID = colors.HexColor("#CBD5E1")
WARN_BG = colors.HexColor("#FEF3C7")


def _style(name: str, size: float = 8, bold: bool = False, **kw) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=size * 1.28,
        **kw,
    )


TEXT = _style("bcp_pdf_text")
BOLD = _style("bcp_pdf_bold", bold=True)
SMALL = _style("bcp_pdf_small", 7, textColor=colors.HexColor("#475569"))
HEAD_TEXT = _style("bcp_pdf_head", 7.5, bold=True, textColor=colors.white)
TITLE = _style("bcp_pdf_title", 13, bold=True, textColor=NAVY)
SECTION = _style("bcp_pdf_section", 9.5, bold=True, textColor=colors.white)


def _p(value: object, style: ParagraphStyle = TEXT) -> Paragraph:
    text = "—" if value is None or value == "" else str(value)
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


def _dt(dt) -> str:
    if dt is None:
        return "—"
    if isinstance(dt, str):
        from datetime import datetime

        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return dt[:16].replace("T", " ")
    return local(dt).strftime("%d %b %Y %H:%M WIB")


def _band(label: str) -> Table:
    tbl = Table([[Paragraph(escape(label), SECTION)]], colWidths=[WIDTH])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), CIMB_RED),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return tbl


def build_summary_pdf(plan: BcpPlan, *, printed_by: User | None = None) -> bytes:
    """Build an A4-landscape BCP Approval Summary PDF from Manage & Config data."""
    cfg = config.load(plan.config_version_id)
    payload = cfg.payload or {}
    doc_rules = payload.get("document") or {}
    critical_cats = set((payload.get("scope") or {}).get("workaround_categories") or [])
    active_conditions = [
        c for c in (payload.get("workaround") or {}).get("conditions", []) if c.get("active")
    ]
    sync_info = sync.status(plan)
    signoffs = approval.signoff_rows(plan)
    comments = approval.comment_rows(plan)

    buf = io.BytesIO()
    frame = Frame(MARGIN, MARGIN, WIDTH, PAGE[1] - 2 * MARGIN, id="main")
    doc = BaseDocTemplate(
        buf,
        pagesize=PAGE,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN,
    )
    doc.addPageTemplates([PageTemplate(id="bcp_summary", frames=[frame])])

    story = []

    logo = (
        Image(str(LOGO_PATH), width=16 * mm, height=16 * mm) if LOGO_PATH.exists() else _p("CIMB")
    )
    printed_name = (printed_by.display_name or printed_by.email) if printed_by else "BCM Tools"
    header = Table(
        [
            [
                logo,
                [
                    _p(f"BCP Approval Summary · {plan.ref_no}", TITLE),
                    _p(f"{plan.name} — {plan.org_group or '—'} ({plan.directorate or '—'})", SMALL),
                ],
                _p(
                    f"Printed {local(now_utc()).strftime('%d %b %Y %H:%M WIB')}\n"
                    f"By: {printed_name}",
                    SMALL,
                ),
            ]
        ],
        colWidths=[20 * mm, WIDTH - 78 * mm, 58 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, -1), 1, CIMB_RED),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.extend([header, Spacer(1, 5 * mm)])

    sync_note = "Up to date with source BIA"
    if sync_info:
        reasons = ", ".join(sync_info.get("reasons") or [])
        target_bia = (sync_info.get("bia") or {}).get("ref_no") or ""
        sync_note = f"Sync needed ({reasons})" + (f" · {target_bia}" if target_bia else "")

    locs = plan.locations or {}
    main_loc = (locs.get("main") or {}).get("building") or "—"
    alt_loc = (locs.get("alt") or {}).get("building") or "—"

    meta_rows = [
        [
            _p("Status", BOLD),
            _p(plan.status.replace("_", " ").title()),
            _p("Source BIA", BOLD),
            _p(f"{plan.bia_ref_no or '—'} (Finalised {_dt(plan.bia_finalised_at)})"),
        ],
        [
            _p("Config Version", BOLD),
            _p(
                f"{cfg.code} · {doc_rules.get('template_label') or 'Standard'} "
                f"(Review {doc_rules.get('review_period_months', 12)}m)"
            ),
            _p("BIA Sync Check", BOLD),
            _p(sync_note),
        ],
        [
            _p("Submitted At", BOLD),
            _p(_dt(plan.submitted_at)),
            _p("Main / Alt Site", BOLD),
            _p(f"{main_loc} / {alt_loc}"),
        ],
    ]
    meta_tbl = Table(
        meta_rows, colWidths=[34 * mm, (WIDTH / 2) - 34 * mm, 34 * mm, (WIDTH / 2) - 34 * mm]
    )
    meta_tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, GRID),
                ("BACKGROUND", (0, 0), (0, -1), LIGHT),
                ("BACKGROUND", (2, 0), (2, -1), LIGHT),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.extend([_band("1. Document Overview"), meta_tbl, Spacer(1, 4 * mm)])

    # Critical & BIA Business Functions
    fn_rows = [
        [
            Paragraph("Seq", HEAD_TEXT),
            Paragraph("Business Function", HEAD_TEXT),
            Paragraph("Category", HEAD_TEXT),
            Paragraph("Expected MTD", HEAD_TEXT),
            Paragraph("Priority", HEAD_TEXT),
            Paragraph("Min Staff", HEAD_TEXT),
            Paragraph("RTO Alert", HEAD_TEXT),
        ]
    ]
    shown_fn_count = 0
    for fn in sorted(plan.functions, key=lambda item: item.seq):
        if not fn.in_bia and fn.category not in critical_cats:
            continue
        shown_fn_count += 1
        rto_warn = (
            "Over MTD"
            if any(
                a.get("rto_hours") and fn.mtd_hours and float(a["rto_hours"]) > float(fn.mtd_hours)
                for a in (fn.apps or [])
            )
            else "OK"
        )
        fn_rows.append(
            [
                _p(fn.seq),
                _p(fn.name),
                _p(fn.category or "—"),
                _p(fn.expected_mtd or "—"),
                _p(fn.recovery_priority if fn.recovery_priority is not None else "—"),
                _p(fn.min_staff if fn.min_staff is not None else "—"),
                _p(rto_warn),
            ]
        )
    if len(fn_rows) == 1:
        fn_rows.append(
            [
                _p("—"),
                _p("No BIA business functions recorded."),
                _p(""),
                _p(""),
                _p(""),
                _p(""),
                _p(""),
            ]
        )
    fn_tbl = Table(
        fn_rows, colWidths=[14 * mm, 92 * mm, 40 * mm, 32 * mm, 24 * mm, 24 * mm, WIDTH - 226 * mm]
    )
    fn_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("GRID", (0, 0), (-1, -1), 0.5, GRID),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.extend(
        [
            _band(
                f"2. Business Functions ({shown_fn_count}) & "
                f"Active Workaround Conditions ({len(active_conditions)})"
            ),
            fn_tbl,
            Spacer(1, 4 * mm),
        ]
    )

    # Sign-off Matrix
    sign_rows = [
        [
            Paragraph("No", HEAD_TEXT),
            Paragraph("Step", HEAD_TEXT),
            Paragraph("Signer", HEAD_TEXT),
            Paragraph("Role / Level", HEAD_TEXT),
            Paragraph("Status", HEAD_TEXT),
            Paragraph("Decided / Note", HEAD_TEXT),
        ]
    ]
    for idx, step in enumerate(signoffs, 1):
        role_hint = " · ".join(
            p
            for p in (
                step["bcm_role"].replace("_", " ").upper() if step.get("bcm_role") else None,
                f"Min {step['min_level']}" if step.get("min_level") else None,
            )
            if p
        )
        note_parts = []
        if step.get("decided_at"):
            note_parts.append(_dt(step["decided_at"]))
        if step.get("on_behalf_by"):
            note_parts.append(f"On behalf by {step['on_behalf_by']}")
        if step.get("note"):
            note_parts.append(step["note"])
        sign_rows.append(
            [
                _p(idx),
                _p(step["title"] + (" [CURRENT]" if step["current"] else "")),
                _p(
                    (step.get("name") or "—")
                    + (f"\n{step['position']}" if step.get("position") else "")
                ),
                _p(role_hint or "—"),
                _p((step.get("status") or "not needed").replace("_", " ").title()),
                _p("\n".join(note_parts) if note_parts else "—"),
            ]
        )
    sign_tbl = Table(
        sign_rows, colWidths=[12 * mm, 64 * mm, 52 * mm, 32 * mm, 28 * mm, WIDTH - 188 * mm]
    )
    sign_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("GRID", (0, 0), (-1, -1), 0.5, GRID),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.extend([_band("3. Sign-Off Matrix"), sign_tbl])

    if comments:
        story.append(Spacer(1, 4 * mm))
        comm_rows = [
            [
                Paragraph("Tab", HEAD_TEXT),
                Paragraph("Reviewer", HEAD_TEXT),
                Paragraph("Comment", HEAD_TEXT),
                Paragraph("At", HEAD_TEXT),
            ]
        ]
        for row in comments:
            comm_rows.append(
                [
                    _p(row["tab_label"]),
                    _p(row["author"]),
                    _p(row["body"]),
                    _p(_dt(row.get("created_at"))),
                ]
            )
        comm_tbl = Table(comm_rows, colWidths=[40 * mm, 44 * mm, WIDTH - 120 * mm, 36 * mm])
        comm_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("GRID", (0, 0), (-1, -1), 0.5, GRID),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.extend([_band(f"4. Review Comments ({len(comments)})"), comm_tbl])

    doc.build(story)
    return buf.getvalue()


def filename_for(plan: BcpPlan) -> str:
    return f"{plan.ref_no}-approval-summary-{local_today():%Y%m%d}.pdf"
