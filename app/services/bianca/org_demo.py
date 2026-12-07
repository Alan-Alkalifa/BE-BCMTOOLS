"""Demo data for Master data > Organization structure (local and demo use only).

The names follow the BIA workbook (docs/excel/BIA_TERISI.xlsx, Sign Off Page): Directorate
"Operations, Technology, Analytics & AI", Sub Directorate "Subdirektorat_PVT", Group "Group_PVT"
with the workbook's Group description. The people are made up (demo.org.NNN@example.co.id, no
role, so they can't sign in).

`seed()` creates the structure *before* a reorganisation: the HR users, the Master data details
(code, assigned user, description) and three changes already in the history. `reorganised_file()`
is the HR export *after* it; uploading it in Administration > Users > Import from HR file makes
the HR import find five changes (Detected changes):

- Group "Trade Operations" moves to the new "Subdirektorat Wholesale Operations" (5 of 6 people)
- that new Sub Directorate itself
- Sub Directorate "Information Technology" is renamed "Technology & Digital"
- Group "Tax" is closed (its people join Accounting)
- a new Group "Credit Analytics" under Subdirektorat_PVT
"""

import io
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font

from ...extensions import db
from ...models import OrganizationChange, OrganizationDetected, OrganizationUnit, User
from . import org_changes

OPS = "Operations, Technology, Analytics & AI"
PVT = "Subdirektorat_PVT"
IT = "Information Technology"
FIN = "Finance"
RISK = "Risk Management"
DIRECTORATES = (OPS, FIN, RISK)
EMAIL = "demo.org.{:03d}@example.co.id"
# Where they all work, as the HR export says it.
OFFICE = "Griya CIMB Niaga 2, Bintaro"
CITY, PROVINCE, DISTRICT = "Tangerang", "Banten", "Pondok Aren"
NAMES = (
    "Andi Pratama",
    "Bunga Lestari",
    "Citra Wulandari",
    "Dimas Saputra",
    "Eka Rahmawati",
    "Fajar Nugroho",
    "Gita Permata",
    "Hendra Wijaya",
    "Indah Sari",
    "Joko Susilo",
    "Kartika Dewi",
    "Lukman Hakim",
    "Maya Anggraini",
    "Nanda Putra",
    "Oktaviani Rahayu",
    "Putri Ramadhani",
    "Rizky Firmansyah",
    "Sinta Maharani",
    "Teguh Santoso",
    "Utami Puspita",
    "Vino Kurniawan",
    "Wulan Septiani",
    "Yoga Prasetya",
    "Zahra Aulia",
    "Agus Setiawan",
    "Bella Novitasari",
    "Cahyo Wibowo",
    "Dewi Kusuma",
    "Erlangga Putra",
    "Fitri Handayani",
    "Galih Ramadhan",
    "Hana Safitri",
    "Irfan Maulana",
    "Jihan Amalia",
    "Kevin Halim",
    "Laras Ayuningtyas",
    "Mahesa Pradana",
    "Nadia Kirana",
)

# (directorate, sub directorate, group) -> people, before the reorganisation.
BEFORE = (
    ((OPS, PVT, "Group_PVT"), 6),
    ((OPS, PVT, "Loan Operations"), 5),
    ((OPS, PVT, "Trade Operations"), 6),
    ((OPS, IT, "IT Infrastructure"), 4),
    ((OPS, IT, "Application Development"), 4),
    ((FIN, "Financial Control", "Accounting"), 4),
    ((FIN, "Financial Control", "Tax"), 3),
    ((RISK, "Operational Risk", "Business Continuity Management"), 3),
)
# The workbook's Group description (Sign Off Page, "Deskripsi Group").
PVT_DESCRIPTION = (
    "Supporting group yang bertanggung jawab atas segala sesuatu terkait transaksi operasional"
    " perkreditan untuk wilayah Bankwide untuk segmen Consumer, EBB, Commercial dan Coorporate"
    " baik business Syariah maupun Konvensional"
)
# path -> (code, description, index of the assigned person in BEFORE order or None)
DETAILS = {
    (OPS, "", ""): ("OTAA", None, None),
    (OPS, PVT, ""): ("PVT-SD", "Sub Directorate of the workbook's Group_PVT.", None),
    (OPS, PVT, "Group_PVT"): ("PVT", PVT_DESCRIPTION, 0),
    (OPS, PVT, "Loan Operations"): ("LOP", "Loan disbursement and maintenance.", 6),
    (OPS, PVT, "Trade Operations"): (
        "TRO",
        "Trade finance operations: L/C, SKBDN, bank guarantees.",
        11,
    ),
    (OPS, IT, ""): ("IT", None, None),
    (OPS, IT, "IT Infrastructure"): ("ITI", "Data centre, network and end-user computing.", 17),
    (FIN, "Financial Control", "Tax"): ("TAX", "Corporate tax reporting.", None),
    (RISK, "Operational Risk", "Business Continuity Management"): (
        "BCM",
        "BIA, BCP and DR testing.",
        32,
    ),
}
# Already in the history before the demo starts (manual records).
HISTORY = (
    (
        (OPS, "Subdirektorat Operations", ""),
        (OPS, PVT, ""),
        date(2025, 7, 1),
        "SK-DIR/2025/014 (demo)",
    ),
    (
        (RISK, "Enterprise Risk", "Business Continuity Management"),
        (RISK, "Operational Risk", "Business Continuity Management"),
        date(2026, 1, 15),
        "Memo RM/2026/003 (demo)",
    ),
    (None, (OPS, IT, "Application Development"), date(2026, 3, 1), "SK-DIR/2026/021 (demo)"),
)


def _people():
    """[(index, path)] before the reorganisation."""
    out, index = [], 0
    for path, count in BEFORE:
        for _ in range(count):
            out.append((index, path))
            index += 1
    return out


def _after():
    """[(index, path)] after the reorganisation, with three new people."""
    out = []
    trade_left = 0
    for index, (directorate, sub, group) in _people():
        if sub == IT:
            sub = "Technology & Digital"
        elif group == "Trade Operations":
            trade_left += 1
            if trade_left > 1:
                sub = "Subdirektorat Wholesale Operations"
        elif group == "Tax":
            group = "Accounting"
        out.append((index, (directorate, sub, group)))
    start = len(out)
    out += [(start + n, (OPS, PVT, "Credit Analytics")) for n in range(3)]
    return out


def _name(index):
    return NAMES[index % len(NAMES)]


def reset() -> int:
    """Delete the demo users, the demo units' details, history and detected changes."""
    users = db.session.scalars(db.select(User).where(User.email.like("demo.org.%@example.co.id")))
    removed = 0
    for user in users:
        user.is_active = False
        db.session.delete(user)
        removed += 1
    db.session.execute(
        db.delete(OrganizationUnit).where(OrganizationUnit.directorate.in_(DIRECTORATES))
    )
    for model in (OrganizationDetected, OrganizationChange):
        db.session.execute(
            db.delete(model).where(
                db.or_(
                    model.directorate.in_(DIRECTORATES), model.prev_directorate.in_(DIRECTORATES)
                )
            )
        )
    db.session.flush()
    return removed


def seed(actor: User | None = None) -> dict:
    """The structure before the reorganisation. Run `reset()` first to start again."""
    people = {}
    for index, (directorate, sub, group) in _people():
        email = EMAIL.format(index + 1)
        user = db.session.scalar(db.select(User).filter_by(email=email))
        if user is None:
            user = User(
                username=email,
                email=email,
                auth_provider="local",
                must_change_password=True,
            )
            db.session.add(user)
        user.display_name = _name(index)
        user.employee_id = f"DEMO{index + 1:04d}"
        user.is_active = True
        user.directorate, user.sub_directorate, user.org_group = directorate, sub, group
        user.office_location = OFFICE
        user.city, user.province, user.district = CITY, PROVINCE, DISTRICT
        user.job_title = "Staff (demo)"
        people[index] = user
    db.session.flush()
    for path, (code, description, owner) in DETAILS.items():
        row = db.session.scalar(
            db.select(OrganizationUnit).where(
                *[
                    getattr(OrganizationUnit, f) == v
                    for f, v in zip(org_changes.FIELDS, path, strict=True)
                ]
            )
        ) or OrganizationUnit(**dict(zip(org_changes.FIELDS, path, strict=True)), hr_overlay=True)
        row.code, row.description = code, description
        row.owner_id = people[owner].id if owner is not None else None
        db.session.add(row)
    db.session.flush()
    for prev, cur, when, reference in HISTORY:
        org_changes.record(prev, cur, effective_date=when, reference=reference, actor=actor)
    return {"people": len(people), "details": len(DETAILS), "history": len(HISTORY)}


def reorganised_file() -> bytes:
    """The HR export after the reorganisation (.xlsx, the HR import's columns)."""
    book = Workbook()
    sheet = book.active
    sheet.title = "HR export"
    header = [
        "No",
        "NIP",
        "Emp Name",
        "Directorate",
        "Sub Directorate",
        "Group",
        "Division",
        "Department",
        "Job Name",
        "Organization Level",
        "Location",
        "Town or City",
        "Province",
        "District",
        "Email Address",
        "DS NIP",
        "DS Name",
        "Email DS",
        "Remark",
    ]
    sheet.append(header)
    for number, (index, (directorate, sub, group)) in enumerate(_after(), start=1):
        sheet.append(
            [
                number,
                f"DEMO{index + 1:04d}",
                _name(index),
                directorate,
                sub,
                group,
                None,
                None,
                "Staff (demo)",
                None,
                OFFICE,
                CITY,
                PROVINCE,
                DISTRICT,
                EMAIL.format(index + 1),
                None,
                None,
                None,
                "Demo data",
            ]
        )
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = 22
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
