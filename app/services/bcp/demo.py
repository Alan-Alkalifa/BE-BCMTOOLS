"""Demo data for showing BCP > Manage (`flask bcp seed-demo --owner EMAIL`), one Group per step of
the flow, all coordinated by OWNER:

1. Trade Operations: a final BIA with business critical functions and no BCP yet ("Waiting to
   start"): create it live in the demo.
2. Treasury Operations: a draft half filled; the tab badges show what is still missing.
3. Payment Operations: a complete draft with an attachment, ready to Submit for approval.
4. Remittance Operations: submitted (In approval), with its sign-off steps and Workflow History.
5. Card Operations: Invalid after an organization change, with the reason.
6. Loan Operations: a draft whose Group's newer final BIA has no business critical function
   ("No longer required").
7. FX Operations: a draft whose Group has a newer final BIA (one function new, one gone, one MTD
   shorter): "Review and sync".

The BIA module only makes draft BIAs for demos, so the final BIAs are written straight into the
BIA tables (as tests/bcp/factories.py does); no BIA code runs. Every demo BIA's reference starts
with DEMO_PREFIX, and every demo BCP is made from one, so `reset()` removes only them. The signers
are active users of this database other than OWNER: a coordinator can't sign the review and
approval steps, so on a new database where OWNER is the only active user the seed makes one demo
signer (SIGNER_EMAIL, no password, kept by `reset()` and used again). The history is spread over
the past days, so the Workflow History and the list read like real use.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from io import BytesIO

from ...extensions import db
from ...models import (
    BcpEvent,
    BcpPlan,
    BiancaAssessment,
    BiancaFunction,
    BiancaItDependency,
    Role,
    User,
)
from ...schemas.bcp.plan import (
    ConditionIn,
    DocumentIn,
    FunctionFieldsIn,
    LocationsIn,
    StaffIn,
    SummaryIn,
    TeamsIn,
    WorkaroundRowIn,
)
from ..admin import rbac
from ..scca.demo import HEAD_OFFICE
from ..scca.workdays import now_utc
from . import attachments, config, images, plans, sections, signers, submit, template

DEMO_PREFIX = "BIA-DEMO-"
# Made up, like the organization demo's people (bianca/org_demo.py).
SIGNER_EMAIL = "bcp.demo.signer@example.co.id"
DIRECTORATE = "Operations, Technology, Analytics & AI"
SUB_DIRECTORATE = "Central Operations"
CRITICAL_MTD = ("1 hour", "2 hours", "3 hours", "4 hours")
IMPORTANT_MTD = ("8 hours", "1 day")

# Group -> business functions: (name, expected MTD, [(application, RTO)]).
FUNCTIONS = {
    "Trade Operations": [
        ("Penerbitan L/C impor", "2 hours", [("Trade Finance System", "6-12 hrs")]),
        ("Settlement ekspor", "4 hours", [("SWIFT Alliance", "2-4 hrs")]),
        ("Laporan bulanan trade", "1 day", []),
    ],
    "Treasury Operations": [
        ("Settlement transaksi FX", "2 hours", [("Murex", "2-6 hrs")]),
        ("Rekonsiliasi nostro", "4 hours", [("Smartstream TLM", "4-8 hrs")]),
        ("Laporan posisi harian", "1 day", []),
    ],
    "Payment Operations": [
        ("Proses RTGS", "1 hour", [("RTGS Gateway", "1-2 hrs")]),
        ("Proses SKN dan BI-FAST", "2 hours", [("BI-FAST Hub", "1-2 hrs")]),
        ("Rekonsiliasi kliring", "8 hours", []),
    ],
    "Remittance Operations": [
        ("Remitansi masuk", "4 hours", [("SWIFT Alliance", "2-4 hrs")]),
        ("Remitansi keluar", "4 hours", [("Remittance System", "6-12 hrs")]),
    ],
    "Card Operations": [
        ("Otorisasi kartu", "1 hour", [("Card Management System", "1-2 hrs")]),
        ("Penagihan kartu kredit", "1 day", []),
    ],
    "Loan Operations": [
        ("Pencairan kredit", "4 hours", [("Loan Origination System", "4-8 hrs")]),
        ("Administrasi agunan", "1 day", []),
    ],
    "FX Operations": [
        ("Settlement FX spot", "2 hours", [("Murex", "2-6 hrs")]),
        ("Konfirmasi deal", "4 hours", [("SWIFT Alliance", "2-4 hrs")]),
        ("Laporan FX harian", "1 day", []),
    ],
}
# The Loan Operations renewal: no business critical function any more.
LOAN_RENEWAL: list[tuple[str, str, list]] = [
    ("Pencairan kredit", "1 day", []),
    ("Administrasi agunan", "1 week", []),
]
# The FX Operations renewal: settlement goes to 1 hour, the daily report is gone, and the FX
# reconciliation is new. It takes the report's seq, but with another category and MTD it is not
# taken for a rename (copy.match_functions).
FX_RENEWAL = [
    ("Settlement FX spot", "1 hour", [("Murex", "2-6 hrs")]),
    ("Konfirmasi deal", "4 hours", [("SWIFT Alliance", "2-4 hrs")]),
    ("Rekonsiliasi FX", "4 hours", [("Smartstream TLM", "4-8 hrs")]),
]
DESCRIPTIONS = {
    "Trade Operations": "Memproses transaksi trade finance nasabah: L/C, SKBDN, dan bank garansi.",
    "Treasury Operations": "Settlement dan rekonsiliasi transaksi treasury dan valuta asing.",
    "Payment Operations": "Memproses pembayaran RTGS, SKN, dan BI-FAST untuk nasabah dan bank.",
    "Remittance Operations": "Memproses remitansi masuk dan keluar melalui SWIFT.",
    "Card Operations": "Otorisasi, settlement, dan penagihan kartu kredit dan debit.",
    "Loan Operations": "Pencairan dan administrasi kredit serta agunan.",
    "FX Operations": "Settlement, konfirmasi, dan rekonsiliasi transaksi valuta asing.",
}
CORE_SYSTEM = "SIBS (Core Banking)"


def _category(mtd: str) -> str:
    if mtd in CRITICAL_MTD:
        return "Business Critical"
    return "Important" if mtd in IMPORTANT_MTD else "Others"


def _bia(
    owner: User, group: str, ref_no: str, finalised_at: datetime, functions
) -> BiancaAssessment:
    bia = BiancaAssessment(
        ref_no=ref_no,
        directorate=DIRECTORATE,
        sub_directorate=SUB_DIRECTORATE,
        org_group=group,
        group_description=DESCRIPTIONS[group],
        status="final",
        finalised_at=finalised_at,
        bcm_coordinator_id=owner.id,
        created_by_id=owner.id,
    )
    for seq, (name, mtd, apps) in enumerate(functions, 1):
        fn = BiancaFunction(seq=seq, name=name, expected_mtd=mtd, category=_category(mtd))
        for slot, (app, rto) in enumerate(apps, 1):
            fn.it_dependencies.append(
                BiancaItDependency(seq=slot, application_name=app, is_other=True, rto=rto)
            )
        bia.functions.append(fn)
    db.session.add(bia)
    db.session.flush()
    return bia


def demo_bias() -> list[BiancaAssessment]:
    return list(
        db.session.scalars(
            db.select(BiancaAssessment).where(BiancaAssessment.ref_no.startswith(DEMO_PREFIX))
        )
    )


def reset() -> int:
    """Remove the demo BCPs and the demo BIAs. Returns how many BCPs went."""
    bias = demo_bias()
    ids = [bia.id for bia in bias]
    removed = 0
    if ids:
        for plan in db.session.scalars(
            db.select(BcpPlan).where(BcpPlan.bia_assessment_id.in_(ids))
        ):
            db.session.delete(plan)
            removed += 1
        db.session.flush()
    for bia in bias:
        db.session.delete(bia)
    db.session.commit()
    return removed


def _ensure_signer(owner: User) -> User | None:
    """The demo signer, made (or switched back on) when OWNER is the only active user; None when
    another active user can sign."""
    other = db.session.scalar(
        db.select(User.id).where(User.is_active.is_(True), User.id != owner.id).limit(1)
    )
    if other is not None:
        return None
    user = db.session.scalar(db.select(User).filter_by(email=SIGNER_EMAIL))
    if user is None:
        user = User(
            username=SIGNER_EMAIL,
            email=SIGNER_EMAIL,
            auth_provider="local",
            must_change_password=True,
        )
        db.session.add(user)
    user.display_name = "Demo Signer (BCP)"
    user.job_title = "Risk Control Unit Head (demo)"
    user.directorate, user.sub_directorate = "Risk Management", "Operational Risk"
    user.org_group = "Business Continuity Management"
    for name, value in HEAD_OFFICE.items():
        setattr(user, name, value)
    user.is_active = True
    # A signer approves on the BCP approval page: the Viewer role gives BCP access.
    db.session.flush()
    viewer = db.session.scalar(db.select(Role).filter_by(code="viewer"))
    if viewer is not None and signers.access_problem(user):
        rbac.set_user_roles(user, [viewer.id], None)
    return user


def _signers(owner: User, codes: list[str]) -> dict[str, int]:
    """Other active users who can open the BCP approval, taking turns; the owner otherwise."""
    others = db.session.scalars(
        db.select(User).where(User.is_active.is_(True), User.id != owner.id).order_by(User.id)
    )
    users = [user.id for user in others if signers.access_problem(user) is None][: len(codes)] or [
        owner.id
    ]
    return {code: users[index % len(users)] for index, code in enumerate(codes)}


def _rows(plan: BcpPlan, code: str) -> list[WorkaroundRowIn]:
    return [
        WorkaroundRowIn(
            id=row.id,
            scenario_code=row.scenario_code,
            scenario_name=row.scenario_name,
            procedure=row.procedure,
            form=row.form or "",
            pic=row.pic,
            functions=row.functions if row.functions is not None else "all",
        )
        for row in plan.workarounds
        if row.condition_code == code
    ]


def _fill(plan: BcpPlan, owner: User, *, complete: bool) -> BcpPlan:
    """Pick the signers (all, or the first two) and fill the condition fields (or leave them)."""
    payload = config.load(plan.config_version_id).payload
    codes = [step["code"] for step in signers.steps(plan, payload) if step["pickable"]]
    picked = _signers(owner, codes)
    if not complete:
        picked = dict(list(picked.items())[:2])
    plan = sections.save_summary(
        plan,
        SummaryIn(revision=plan.revision, name=f"BCP {plan.org_group}", signoff_users=picked),
        owner,
    )
    categories = payload["scope"]["workaround_categories"]
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"]:
            continue
        columns = [col["code"] for col in condition["columns"] if col["active"]]
        rows = _rows(plan, condition["code"])
        if condition["code"] == "k1_main_site" and rows:
            rows[0].procedure += f"\n- Tim {plan.org_group} pindah ke Griya Niaga 2 lantai 5."
        if not columns and condition["code"] != "k1_main_site":
            continue
        fields = (
            [
                FunctionFieldsIn(
                    function_id=fn.id,
                    values={col: _system(col, fn) for col in columns},
                )
                for fn in plan.functions
                if fn.category in categories
            ]
            if columns and complete
            else []
        )
        plan = sections.save_condition(
            plan,
            condition["code"],
            ConditionIn(revision=plan.revision, rows=rows, fields=fields),
            owner,
        )
    if complete:
        plan = _fill_template(plan, owner)
    return plan


# Demo text for the template ver.23 fields of the draft V2 (Rencana 4b), when it is published.
TEMPLATE_FIELDS = {
    "business_process": "Input, verifikasi, dan otorisasi transaksi",
    "scenario_1": "Proses manual dengan bank koresponden",
    "scenario_2": "Transaksi melalui sistem lain yang masih berjalan",
    "scenario_other": "Input manual sesuai prosedur unit",
    "rto_gap": "Workaround manual selama aplikasi dipulihkan; prioritas per jatuh tempo",
}


def _system(column: str, fn) -> str:
    """Kondisi 2's fields: the core banking system, the function's own applications, and the
    template ver.23 fields (scenarios, RTO gap) when the configuration has them."""
    if column == "core_banking":
        return CORE_SYSTEM
    if column in TEMPLATE_FIELDS:
        return TEMPLATE_FIELDS[column]
    return ", ".join(app["name"] for app in fn.apps or []) or "Excel dan email"


def _backdate(plan: BcpPlan, start: datetime, end: datetime) -> None:
    """Spread the BCP's history from `start` to `end`, as if it was filled over those days."""
    events = sorted(plan.events, key=lambda event: event.id)
    step = (end - start) / max(len(events) - 1, 1)
    for index, event in enumerate(events):
        event.created_at = start + step * index
        if event.action == "submitted":
            plan.submitted_at = event.created_at
            for signoff in plan.signoffs:
                if signoff.pending_since is not None:
                    signoff.pending_since = event.created_at
        if event.action == "attachment_added":
            for row in plan.attachments:
                row.created_at = event.created_at
    plan.created_at, plan.updated_at = start, end
    db.session.commit()


def _appendix_pdf(plan: BcpPlan) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    page.setFont("Helvetica-Bold", 16)
    page.drawString(72, 770, f"Lampiran BCP - {plan.org_group}")
    page.setFont("Helvetica", 11)
    page.drawString(72, 745, f"{plan.ref_no} (data demo BCM Tools)")
    page.drawString(72, 725, "Struktur IMT/RTF, kontak darurat, dan denah lokasi alternatif.")
    page.showPage()
    page.save()
    return buffer.getvalue()


def seed(owner: User) -> list[str]:
    """Create the seven demo Groups. Returns one line per Group for the command's output."""
    if demo_bias():
        raise ValueError("The demo data is already there. Run with --reset to make it again.")
    codes = rbac.permission_codes(owner)
    if "bcp.access" not in codes or "bcp.create" not in codes:
        raise ValueError(
            "The owner needs bcp.access and bcp.create (the bcm_user or administrator role)."
        )
    lines = []
    if signer := _ensure_signer(owner):
        lines.append(
            f"Signer: {signer.email} made, as {owner.display_name or owner.email} is the only"
            " active user (no password; for the sign-off steps only)"
        )
    config.seed()
    db.session.commit()
    now = now_utc().replace(microsecond=0)

    def create(group: str, number: int, days_ago: int) -> BcpPlan:
        bia = _bia(
            owner, group, f"BIA-DEMO-{number:04d}", now - timedelta(days=days_ago), FUNCTIONS[group]
        )
        db.session.commit()
        return plans.create(bia.id, owner)

    bia = _bia(
        owner,
        "Trade Operations",
        "BIA-DEMO-0001",
        now - timedelta(days=2),
        FUNCTIONS["Trade Operations"],
    )
    db.session.commit()
    lines.append(f"Trade Operations: {bia.ref_no} final, waiting to start (create it in the demo)")

    plan = _fill(create("Treasury Operations", 2, 6), owner, complete=False)
    _backdate(plan, now - timedelta(days=5, hours=3), now - timedelta(days=1, hours=2))
    lines.append(f"Treasury Operations: {plan.ref_no} draft, half filled")

    plan = _fill(create("Payment Operations", 3, 9), owner, complete=True)
    attachments.store(plan, f"Lampiran BCP {plan.org_group}.pdf", _appendix_pdf(plan), owner)
    _backdate(plan, now - timedelta(days=8, hours=5), now - timedelta(hours=3))
    lines.append(f"Payment Operations: {plan.ref_no} draft, complete, ready to submit")

    plan = _fill(create("Remittance Operations", 4, 14), owner, complete=True)
    attachments.store(plan, f"Lampiran BCP {plan.org_group}.pdf", _appendix_pdf(plan), owner)
    plan = submit.submit(plan, plan.revision, owner)
    _backdate(plan, now - timedelta(days=12, hours=4), now - timedelta(days=2, hours=1))
    lines.append(f"Remittance Operations: {plan.ref_no} in approval")

    plan = _fill(create("Card Operations", 5, 20), owner, complete=False)
    reason = (
        f"Organization change: {DIRECTORATE} / {SUB_DIRECTORATE} / Card Operations renamed on"
        f" {date.today() - timedelta(days=3):%d %b %Y} (SK-DEMO/2026)"
    )
    plan.status, plan.invalid_reason, plan.revision = "invalid", reason, plan.revision + 1
    plan.events.append(BcpEvent(action="invalidated", detail={"reason": reason}))
    db.session.commit()
    _backdate(plan, now - timedelta(days=18, hours=2), now - timedelta(days=3, hours=6))
    lines.append(f"Card Operations: {plan.ref_no} invalid")

    plan = create("Loan Operations", 6, 40)
    _backdate(plan, now - timedelta(days=35), now - timedelta(days=35))
    _bia(owner, "Loan Operations", "BIA-DEMO-0007", now - timedelta(days=1), LOAN_RENEWAL)
    db.session.commit()
    lines.append(f"Loan Operations: {plan.ref_no} draft, no longer required (BIA-DEMO-0007)")

    plan = create("FX Operations", 8, 30)
    _backdate(plan, now - timedelta(days=29), now - timedelta(days=20))
    _bia(owner, "FX Operations", "BIA-DEMO-0009", now - timedelta(days=1), FX_RENEWAL)
    db.session.commit()
    lines.append(f"FX Operations: {plan.ref_no} draft, needs sync (BIA-DEMO-0009)")
    return lines


# --- Template ver.23 tabs (Rencana 5) ----------------------------------------------------

BUILDINGS = {
    "main": ("Graha CIMB Niaga", "Jl. Jend. Sudirman Kav. 58, Jakarta", "Lt. 10 - Ruang Operasi"),
    "alt": ("Griya Niaga 2", "Jl. Wahid Hasyim Blok B4 No. 3, Bintaro", "Lt. 3 - Ruang RTGS"),
}


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """A plain PNG for the demo's lampiran images (no image library needed)."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def _person(user: User | None, name: str, role: str | None = None) -> dict:
    row = {
        "user_id": user.id if user else None,
        "name": (user.display_name or user.email) if user else name,
        "position": (user.job_title if user else None) or "Kepala Bagian",
        "phone_mobile": (user.mobile_phone if user else None) or "0812-0000-0000",
        "phone_office": "021-2997-2400",
    }
    return {**row, "crisis_role": role} if role else row


def _fill_template(plan: BcpPlan, owner: User) -> BcpPlan:
    """Fill the template tabs of a complete demo BCP so nothing is missing."""
    others = list(
        db.session.scalars(
            db.select(User)
            .where(User.is_active.is_(True), User.id != owner.id)
            .order_by(User.id)
            .limit(1)
        )
    )
    imt_lead = others[0] if others else owner
    sites = {
        which: {"building": b, "address": a, "floor_room": f, "phone": "021-2997-2400"}
        for which, (b, a, f) in BUILDINGS.items()
    }
    plan = template.save_section(
        plan,
        "locations",
        LocationsIn(
            revision=plan.revision,
            main=sites["main"],
            alt=sites["alt"],
            assembly_note_main="Titik kumpul di depan gedung, dekat Jl. Jend. Sudirman.",
            layout_note="Processing 8 orang, checker 2 orang.",
        ),
        owner,
    )
    plan = template.save_section(
        plan,
        "teams",
        TeamsIn(
            revision=plan.revision,
            imt=[_person(imt_lead, "", "lead"), _person(None, "Rudi Santoso", "alternate")],
            rtf=[_person(owner, "", "lead"), _person(None, "Sari Wulandari", "alternate")],
            director={"name": "Direktur Operations", "position": "Director"},
            cct_head={"name": "Daniel Liunando", "phone": "0811-000-111"},
        ),
        owner,
    )
    payload = config.load(plan.config_version_id).payload
    categories = payload["scope"]["workaround_categories"]
    plan = template.save_section(
        plan,
        "staff",
        StaffIn(
            revision=plan.revision,
            alt=[_person(None, "Andi Pratama"), _person(None, "Maya Lestari")],
            main=[],
            functions=[
                {
                    "function_id": fn.id,
                    "min_staff": fn.staff_required or 2,
                    "skills": "Menguasai SIBS/ETP dan aplikasi fungsi ini",
                }
                for fn in plan.functions
                if fn.in_bia and fn.category in categories
            ],
        ),
        owner,
    )
    plan = template.save_section(
        plan,
        "document",
        DocumentIn(
            revision=plan.revision,
            history=[
                {
                    "version_label": h.version_label,
                    "date": h.date,
                    "changed_sections": h.changed_sections,
                    "revised_by": h.revised_by,
                }
                for h in plan.history
            ],
            rational="Penyesuaian struktur organisasi terkini dan pengkinian tahunan dokumen BCP.",
            changes=[],
        ),
        owner,
    )
    colours = {"alt_site_map": (200, 225, 240), "alt_layout": (230, 230, 210)}
    for purpose in images.REQUIRED:
        images.store(
            plan,
            purpose,
            f"{purpose}.png",
            _png(64, 40, colours.get(purpose, (215, 235, 215))),
            owner,
        )
    return plan
