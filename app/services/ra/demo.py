"""Ten demo buildings and branches for RA and RA Branch, one per use case
(`flask ra seed-demo`). Never in production.

Everything it makes is marked: building and branch names start with "DEMO ", users are
demo.ra.*@example.com. `reset()` removes exactly the DEMO buildings with their RAs and disasters.
Dates are relative to the day it runs, so the renewal buckets and waiting times stay right.
The signer (the user who runs the demo) sees the Approval and approval-request cases.

D01  Menara Sudirman     HO      Approved RA, renewal overdue; an open flood disaster (1 km)
D02  Graha Thamrin       HO      Approved RA, renewal due within 30 days
D03  Wisma Kuningan      HO      Approved RA due in 31-90 days, and the next cycle in draft
D04  Plaza Senayan       HO      In sign-off, waiting for the signer (their Approval inbox)
D05  Gedung Bintaro      HO      In sign-off, stuck 8 working days at Reviewed by: escalated
D06  Tower Kemang        HO      Returned for changes by the BCM head
D07  KCP Bogor Pajajaran Branch  Approved branch RA with a High residual; a pending earthquake
                                 (M5.1, 10 km)
D08  KC Bandung          Branch  Draft, 12 of 33 hazards rated
D09  Menara Cikini       HO      New building waiting for approval; its RA is complete and,
                                 submitted, is signed by the building approver too
D10  KCP Depok Margonda  Branch  Approved branch RA; making the branch inactive waits for
                                 approval

Each place rates the hazards its location and work expose it to (HAZARDS), each with its own
mitigation, and has its occupant units, on-site capacity and evacuee allowance (PEOPLE), which
the Sites app's Evacuation card reads: Menara Sudirman's 750 people fit in the places nearby
outside the flood; the Bogor branch's 28 have no place within the evacuation distance.

Assessment windows (left out with --no-windows): New building and Annual review are made
"Windows only" in RA HO's active version, New building in RA Branch's, with these windows:

W1  RA HO      Annual review open now (renewals due within 90 days): D03's draft is in it
W2  RA HO      New building closed 3 days ago, 7 grace days: D09's draft can still be changed
W3  RA HO      New building next, in a month
W4  RA Branch  New building closed long ago: D08's draft is read-only
Window exceptions: a Structural change on D01 (overdue), a New building not registered yet
("DEMO Menara Kebon Sirih"), and a revoked one.

Organization and access scope, as SCCA's demo: every place has its Organization (directorate,
Sub Directorate, Group, level, division, department). The head office buildings belong to two
directorates, OTAAI (D01, D03, D05) and CEBB (D02, D04, D06, D09), the names SCCA's demo uses;
the branches to the region directory's directorate (Network & Digital Banking) with their
region and area. The demo users get HR profiles (NIP, directorate, Sub Directorate, Group,
division, level, supervisor), with a D-1 and a D-2 head for OTAAI, a D-2 head for CEBB and a
D-3 in OTAAI. The default rule (Directorate heads: D-1 and D-2, their own directorate) is added
when there is none, and the example D-3 rule opens OTAAI's overdue and due-in-30 head office
renewals (D01) to its D-3 for an Annual review. The signer becomes OTAAI's D-2 only when their
HR fields are empty (as SCCA's demo).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    AuditEvent,
    RaAccessRule,
    RaAssessment,
    RaAssessmentWindow,
    RaCrisisEvent,
    RaFormulaVersion,
    RaLocation,
    RaWindowException,
    RaWindowNotice,
    Role,
    User,
)
from ...models.ra import KIND_INPUTS, KINDS
from ...schemas.ra import (
    AssessmentCreate,
    CallTreeEntryIn,
    ContactIn,
    CrisisCreate,
    LocationCreate,
    LocationUpdate,
    OccupantIn,
    RatingIn,
    RecoveryTeamMemberIn,
    SignoffIn,
)
from ..admin import rbac
from ..assessment_windows import WINDOWS, run_of
from ..auth import users as user_service
from ..scca.demo import HEAD_OFFICE, _add_working, _at_nine, _sub_working
from ..scca.workdays import local_today, now_utc
from . import assessments, crisis, locations, regions, signoff, windows
from .formula import active_version

PREFIX = "DEMO "
EMAIL_DOMAIN = "example.com"
# The directorates of the head office buildings (the names SCCA's demo uses) and the branches'
# (the region directory's, regions.DIRECTORATE).
OTAAI = "Operations, Technology, Analytics & AI"
CEBB = "Consumer & Emerging Business Banking"
RISK = "Risk Management"
NETWORK = regions.DIRECTORATE
D3_RULE = "D-3 overdue annual reviews (demo)"
# Ends the names of the demo windows and the notes of the demo window exceptions.
TAG = "(demo)"

# key, display name, job title, department, role, mobile
USERS = (
    ("lic", "Legiran LIC (demo)", "Location Incident Coordinator", "Building Management",
     "bcm_user", "0812-1000-0001"),
    ("licom", "Crispina LICOM (demo)", "Alternate Location Incident Commander",
     "Building Management", "bcm_user", "0812-1000-0002"),
    ("unit", "Utami Unit Head (demo)", "Unit Critical Business Function Head", "Operations",
     "bcm_user", "0812-1000-0003"),
    ("bcmhead", "Bambang BCM Head (demo)", "Business Continuity Management Head",
     "Business Continuity", "bcm_admin", "0812-1000-0004"),
    ("bosm", "Bonita BOSM (demo)", "Branch Operations & Service Manager", "Branch Network",
     "bcm_user", "0812-1000-0005"),
    ("bm", "Bagus Branch Manager (demo)", "Branch Manager", "Branch Network", "bcm_user",
     "0812-1000-0006"),
    ("nrsoh", "Nadia NRSOH (demo)", "Network Region Sales & Operations Head", "Branch Network",
     "bcm_user", "0812-1000-0007"),
    ("officer", "Rizky BCM Officer (demo)", "BCM Officer", "Business Continuity",
     "bcm_management", "0812-1000-0008"),
    ("d1_ot", "Darma Director OTAAI (demo)",
     "Director of Operations, Technology, Analytics & AI", "Directorate Office", "bcm_user",
     "0812-1000-0009"),
    ("d2_ot", "Dewi Head OTAAI (demo)", "Head of Operations Support", "Operations Support",
     "bcm_user", "0812-1000-0010"),
    ("d3_ot", "Dodi Group Head OTAAI (demo)", "Head of Facility Management",
     "Facility Management", "bcm_user", "0812-1000-0011"),
    ("d2_ce", "Candra Head CEBB (demo)", "Head of Retail Banking", "Retail Banking", "bcm_user",
     "0812-1000-0012"),
)  # fmt: skip

# The users' HR profile (Administration > Users > Import from HR file fills the same):
# directorate, Sub Directorate, Group, division, level, NIP, supervisor (a key above).
USER_ORG = {
    "d1_ot": (OTAAI, "Operations", "OTAAI Office", "Directorate Office", "D-1", None),
    "d2_ot": (OTAAI, "Operations", "Operations Support", "Operations Support", "D-2", "d1_ot"),
    "d3_ot": (OTAAI, "Operations", "Operations Support", "Facility Management", "D-3", "d2_ot"),
    "lic": (OTAAI, "Operations", "Operations Support", "Facility Management", "D-4", "d3_ot"),
    "licom": (OTAAI, "Operations", "Operations Support", "Facility Management", "D-4", "d3_ot"),
    "d2_ce": (CEBB, "Consumer Banking", "Retail Banking", "Retail Banking", "D-2", None),
    "unit": (CEBB, "Consumer Banking", "Retail Banking", "Retail Banking Operations", "D-3",
             "d2_ce"),
    "bcmhead": (RISK, "Operational Risk", "Business Continuity Management",
                "Business Continuity", "D-2", None),
    "officer": (RISK, "Operational Risk", "Business Continuity Management",
                "Business Continuity", "D-4", "bcmhead"),
    "nrsoh": (NETWORK, "Network - Jabar & Jateng Region",
              "Network Region Service & Operations - Jabar & Jateng Region", "Branch Network",
              "D-2", None),
    "bm": (NETWORK, "Network - Jabar & Jateng Region",
           "Network - Jabar & Jateng Region - Jabar Area II", "Branch Network", "D-3", "nrsoh"),
    "bosm": (NETWORK, "Network - Jabar & Jateng Region",
             "Network - Jabar & Jateng Region - Jabar Area II", "Branch Network", "D-4", "bm"),
}  # fmt: skip
# Where they work. The branch network's users are in Jawa Barat: the region head in Bandung
# (D08), the Bogor area's manager and BOSM at their branch (D07). The others are at head office.
BANDUNG = {
    "city": "Bandung",
    "province": "Jawa Barat",
    "district": "Sumur Bandung",
    "office_location": "KC Bandung Asia Afrika",
}
BOGOR = {
    "city": "Bogor",
    "province": "Jawa Barat",
    "district": "Bogor Timur",
    "office_location": "KCP Bogor Pajajaran",
}
USER_PLACE = {"nrsoh": BANDUNG, "bm": BOGOR, "bosm": BOGOR}

# Each head office building's Organization: directorate, Sub Directorate, Group, level,
# division, department.
PLACE_ORG = {
    "D01": (OTAAI, "Operations", "Operations Support", "D-2", "Facility Management",
            "Building Services Sudirman"),
    "D02": (CEBB, "Consumer Banking", "Retail Banking", "D-2", "Retail Banking Operations",
            "Retail Back Office"),
    "D03": (OTAAI, "Information Technology", "IT Infrastructure", "D-3",
            "IT Infrastructure", "Data Center Operations"),
    "D04": (CEBB, "Consumer Banking", "Retail Operations", "D-3", "Customer Care",
            "Contact Center"),
    "D05": (OTAAI, "Information Technology", "IT Application", "D-2", "IT Application",
            "Core Banking Application"),
    "D06": (CEBB, "Emerging Business", "SME Banking", "D-3", "SME Operations",
            "SME Back Office"),
    "D09": (CEBB, "Consumer Banking", "Retail Banking", "D-3", "Retail Banking Operations",
            "Retail Back Office Cikini"),
}  # fmt: skip
# A branch's own words for its region (the Cabang workbook's), its level and division; its
# directorate, Sub Directorate (region) and Group (area) come from the region directory.
BRANCH_ORG = {
    "D07": "Jabar Area II (Bogor)",
    "D08": "Jabar Area I (Bandung)",
    "D10": "Jakarta Area I (Depok)",
}

# Ratings of a rated hazard per level, head office: gross historical, probability and the four
# impacts; residual probability and impacts.
HO_LEVELS = {
    "high": dict(historical=4, probability=4, monetary=5, human=4, reputation=4,
                 infrastructure=5, residual_probability=4, residual_monetary=4,
                 residual_human=4, residual_reputation=3, residual_infrastructure=4),
    "medium": dict(historical=2, probability=3, monetary=3, human=3, reputation=2,
                   infrastructure=3, residual_probability=2, residual_monetary=3,
                   residual_human=2, residual_reputation=2, residual_infrastructure=3),
    "low": dict(historical=1, probability=2, monetary=2, human=1, reputation=1, infrastructure=2,
                residual_probability=1, residual_monetary=1, residual_human=1,
                residual_reputation=1, residual_infrastructure=1),
}  # fmt: skip
BRANCH_LEVELS = {
    "high": dict(historical=4, probability=4, residual_monetary=4, residual_human=4,
                 residual_reputation=3, residual_infrastructure=4),
    "medium": dict(historical=2, probability=3, residual_monetary=3, residual_human=2,
                   residual_reputation=2, residual_infrastructure=2),
    "low": dict(historical=1, probability=1, residual_monetary=1, residual_human=1,
                residual_reputation=1, residual_infrastructure=1),
}  # fmt: skip
# What each rated hazard's controls are (the workbook's "Mitigasi"), in the workbook's language,
# so a hazard's mitigation reads as a control for that hazard whatever its level.
MITIGATION = {
    "H01": "Pompa air dan pintu air di basement, panel listrik di atas muka banjir, karung pasir "
    "disiapkan; peringatan dini BPBD dan pintu air Manggarai dipantau.",
    "H02": "Dinding penahan tanah diperiksa setiap awal musim hujan; drainase lereng di belakang "
    "kantor dibersihkan.",
    "H03": "Struktur gedung sesuai SNI 1726 (gempa); jalur evakuasi dan titik kumpul ditandai; "
    "simulasi evakuasi dua kali setahun.",
    "H05": "Atap, kanopi dan papan nama diperiksa sebelum musim hujan; pohon di sekitar kantor "
    "dipangkas.",
    "H07": "Penangkal petir diuji setiap tahun; perangkat jaringan dan ATM dilindungi arrester.",
    "H08": "Masker dan alat pembersih abu vulkanik disiapkan; status Gunung Tangkuban Parahu dari "
    "PVMBG dipantau.",
    "H10": "Masker N95 tersedia; filter AC diganti setiap triwulan; kerja dari rumah saat ISPU "
    "tidak sehat.",
    "H11": "Protokol kesehatan, kerja dari rumah bergilir dan desinfeksi ruang kerja.",
    "H14": "APAR dan hidran di setiap lantai, sprinkler diuji setiap triwulan, floor warden "
    "terlatih.",
    "H16": "CCTV 24 jam, satpam dan alarm yang terhubung ke Polsek; uang tunai di teller dan ATM "
    "dibatasi.",
    "H19": "Koordinasi dengan aparat setempat; akses gedung ditutup saat demonstrasi; karyawan "
    "bekerja dari lokasi alternatif.",
    "H22": "Genset dan UPS dengan bahan bakar untuk 24 jam; uji beban genset setiap bulan.",
    "H25": "Dua penyedia jaringan (dual link) dengan failover otomatis.",
    "H28": "Firewall, SOC 24 jam, MFA untuk akses sistem dan uji penetrasi setiap tahun.",
    "H29": "Server cadangan di DRC, pemantauan sistem 24 jam dan SLA vendor perangkat keras.",
}
# The follow-up of a hazard rated High (the workbook's "Action plan").
ACTION_PLAN = {
    "H01": "Pindahkan panel listrik basement ke lantai 1 dan tambah satu pompa sebelum musim "
    "hujan berikutnya.",
    "H03": "Audit struktur oleh konsultan bersertifikat dan perkuatan dinding lantai 2.",
    "H28": "Lengkapi pemisahan jaringan core banking dan uji pemulihan siber dua kali setahun.",
}
# Which hazards each place rates, and how: what its location and its work expose it to. Every
# other hazard is N/A (or left blank in a draft). The highest residual follows the case: High
# for Gedung Bintaro and KCP Bogor Pajajaran, Low or Medium elsewhere. The Historical ratings
# agree with what the hazard page shows from the Sites demo (`flask sites seed-demo`): the
# robbery at Graha Thamrin, last month's fire at Wisma Kuningan, last year's flood at KC Bandung.
HAZARDS = {
    # Sudirman: a basement that floods, demonstrations on the avenue.
    "Menara Sudirman": {"H01": "medium", "H03": "low", "H14": "medium", "H19": "low",
                        "H22": "medium"},
    # Thamrin: near the National Monument and the palace, where demonstrations gather; an ATM on
    # the ground floor.
    "Graha Thamrin": {"H01": "low", "H14": "low", "H16": "medium", "H19": "medium",
                      "H22": "low"},
    # Kuningan: the data centre's operations; a pantry fire last month.
    "Wisma Kuningan": {"H01": "low", "H03": "low", "H14": "medium", "H22": "medium",
                       "H29": "medium"},
    # Senayan: the contact centre runs on its phone lines.
    "Plaza Senayan": {"H01": "medium", "H11": "low", "H14": "medium", "H22": "low",
                      "H25": "medium"},
    # Bintaro: the core banking team, by the Pesanggrahan river.
    "Gedung Bintaro": {"H01": "high", "H14": "low", "H22": "medium", "H28": "high",
                       "H29": "medium"},
    # Kemang: the Krukut river floods the street.
    "Tower Kemang": {"H01": "medium", "H05": "low", "H14": "medium", "H22": "low"},
    # Bogor: the rain city, its lightning, hills and the Cimandiri fault.
    "KCP Bogor Pajajaran": {"H02": "medium", "H03": "high", "H05": "medium", "H07": "medium",
                            "H16": "medium"},
    # Bandung: the Lembang fault, Tangkuban Parahu and last year's flood (a draft: only H01-H12
    # are rated yet).
    "KC Bandung Asia Afrika": {"H01": "medium", "H03": "medium", "H05": "low", "H07": "low",
                               "H08": "low", "H10": "low", "H16": "medium"},
    # Cikini: by the Ciliwung.
    "Menara Cikini": {"H01": "medium", "H14": "low", "H22": "low"},
    "KCP Depok Margonda": {"H01": "low", "H14": "low", "H16": "low", "H22": "low"},
}  # fmt: skip
# Who works in each place (LCP-Profil Pengguna Gedung: unit, floor, employees, of which disabled
# and pregnant, MTD) and what it can hold: on-site capacity and how many evacuees from other
# buildings it can receive. The Sites app's Evacuation card reads them: the people of the
# buildings a disaster affects, and the places nearby that can take them.
PEOPLE = {
    "D01": (1200, 150, [("Facility Management", "Lantai 3", 120, 1, 2, "4 jam"),
                        ("Operations Support", "Lantai 5-8", 480, 3, 6, "1 hari"),
                        ("Treasury Operations", "Lantai 9", 150, 0, 2, "2 jam")]),
    "D02": (900, 200, [("Retail Back Office", "Lantai 2-6", 420, 2, 5, "1 hari"),
                       ("Wealth Management", "Lantai 7", 160, 0, 2, "2 hari")]),
    "D03": (700, 250, [("Data Center Operations", "Lantai 1-2", 90, 0, 1, "2 jam"),
                       ("IT Infrastructure", "Lantai 3-5", 230, 1, 3, "4 jam")]),
    "D04": (800, 120, [("Contact Center", "Lantai 2-5", 520, 4, 8, "2 jam"),
                       ("Customer Care", "Lantai 6", 140, 1, 2, "1 hari")]),
    "D05": (1000, 300, [("Core Banking Application", "Lantai 2-4", 380, 2, 4, "2 jam"),
                        ("IT Application Support", "Lantai 5-6", 210, 1, 3, "4 jam")]),
    "D06": (500, 150, [("SME Back Office", "Lantai 3-6", 260, 1, 3, "1 hari")]),
    "D07": (60, None, [("Kantor Cabang Pembantu", "Lantai 1-2", 28, 0, 1, "1 hari")]),
    "D08": (120, 40, [("Kantor Cabang", "Lantai 1-3", 54, 1, 2, "1 hari")]),
    "D09": (600, 200, [("Retail Back Office Cikini", "Lantai 2-8", 310, 1, 4, "1 hari")]),
    "D10": (50, 20, [("Kantor Cabang Pembantu", "Lantai 1", 22, 0, 1, "1 hari")]),
}  # fmt: skip


class DemoError(Exception):
    pass


@dataclass
class Context:
    signer: User
    users: dict[str, User] = field(default_factory=dict)
    places: dict[str, RaLocation] = field(default_factory=dict)
    cases: dict[str, str] = field(default_factory=dict)


def email(key: str) -> str:
    return f"demo.ra.{key}@{EMAIL_DOMAIN}"


# --- reset -------------------------------------------------------------------------------------


def _demo_locations() -> list[RaLocation]:
    return list(db.session.scalars(db.select(RaLocation).where(RaLocation.name.like(f"{PREFIX}%"))))


def reset() -> dict[str, int]:
    """Delete the DEMO buildings and branches with their RAs and disasters, and the example
    access rule, the demo assessment windows and window exceptions. The demo users stay, so
    their passwords keep working."""
    # Before the places: the demo exceptions point at them.
    _reset_windows()
    places = _demo_locations()
    ids = [place.id for place in places]
    removed = {"locations": len(places), "assessments": 0, "incidents": 0, "rules": _reset_rules()}
    if not ids:
        return removed
    events = list(
        db.session.scalars(db.select(RaCrisisEvent).where(RaCrisisEvent.location_id.in_(ids)))
    )
    for event in events:
        db.session.delete(event)
    removed["incidents"] = len(events)
    rows = list(
        db.session.scalars(db.select(RaAssessment).where(RaAssessment.location_id.in_(ids)))
    )
    assessment_ids = [row.id for row in rows]
    for row in rows:
        db.session.delete(row)
    removed["assessments"] = len(rows)
    db.session.flush()
    for table, targets in (("ra_assessments", assessment_ids), ("ra_locations", ids)):
        if targets:
            db.session.execute(
                db.delete(AuditEvent).where(
                    AuditEvent.target_type == table, AuditEvent.target_id.in_(targets)
                )
            )
    for place in places:
        db.session.delete(place)
    db.session.commit()
    return removed


def _reset_rules() -> int:
    """The example access rules the demo added (named "… (demo)"); the default rule stays."""
    rules = list(
        db.session.scalars(db.select(RaAccessRule).where(RaAccessRule.name.like("%(demo)")))
    )
    for rule in rules:
        db.session.delete(rule)
    db.session.commit()
    return len(rules)


def _demo_windows() -> list[RaAssessmentWindow]:
    return list(
        db.session.scalars(
            db.select(RaAssessmentWindow).where(RaAssessmentWindow.name.like(f"%{TAG}"))
        )
    )


def _reset_windows() -> None:
    """Remove the demo windows, their emails and the demo window exceptions. A reason left
    "Windows only" with no window at all could never be started: it goes back to All year."""
    ids = [place.id for place in _demo_locations()]
    db.session.execute(
        db.delete(RaWindowException).where(
            db.or_(
                RaWindowException.note.like(f"%{TAG}"),
                RaWindowException.location_id.in_(ids),
                RaWindowException.location_name.like(f"{PREFIX}%"),
            )
        )
    )
    found = _demo_windows()
    keys = [row.key for row in found]
    if keys:
        db.session.execute(db.delete(RaWindowNotice).where(RaWindowNotice.window_key.in_(keys)))
    versions = {}
    for row in found:
        version = db.session.get(RaFormulaVersion, row.formula_version_id)
        if version is None:
            continue
        version.windows.remove(row)
        versions[version.id] = version
    db.session.flush()
    for kept in versions.values():
        covered = {reason for row in kept.windows for reason in (row.reasons or [])}
        kept.availability = {
            reason: mode for reason, mode in (kept.availability or {}).items() if reason in covered
        } or None
    db.session.commit()


# --- building blocks ---------------------------------------------------------------------------


def _users(ctx: Context, password: str | None) -> None:
    roles = {role.code: role for role in db.session.scalars(db.select(Role))}
    for key, name, title, department, role_code, mobile in USERS:
        user = user_service.get_by_username(email(key))
        if user is None:
            user, _sent = user_service.create(
                {
                    "email": email(key),
                    "display_name": name,
                    "job_title": title,
                    "department": department,
                },
                [roles[role_code].id],
                None,
                password or user_service.temporary_password(),
            )
        elif password:
            try:
                user_service.set_password(user, password, temporary=False)
            except ValidationFailed:
                pass  # the same password as before: keep it
        if password:
            user.must_change_password = False
        user.is_active = True
        user.mobile_phone = mobile
        ctx.users[key] = user
    db.session.flush()
    for number, (key, *_rest) in enumerate(USERS, start=1):
        directorate, sub_directorate, group, division, level, _boss = USER_ORG[key]
        _profile(ctx.users[key], directorate, sub_directorate, group, division, level,
                 f"DEMO-RA-{number:03d}", USER_PLACE.get(key, HEAD_OFFICE))  # fmt: skip
    for key, (*_org, boss) in USER_ORG.items():
        _supervise(ctx.users[key], ctx.users[boss] if boss else None)
    db.session.commit()


def _profile(
    user: User, directorate, sub_directorate, group, division, level, nip, place=HEAD_OFFICE
) -> None:
    """The HR fields Monitoring, the access scope and the user search read (as SCCA's demo)."""
    user.directorate, user.sub_directorate, user.org_group = directorate, sub_directorate, group
    user.division, user.org_level = division, level
    for name, value in place.items():
        setattr(user, name, value)
    # Clear the NIP from any other user that may have inherited it from a previous partial run
    # (e.g. fill_dummy_profiles or a reset that left users intact) to avoid uq_employee_id.
    if nip:
        db.session.execute(
            db.update(User)
            .where(User.employee_id == nip, User.id != user.id)
            .values(employee_id=None)
        )
        user.employee_id = nip


def _supervise(user: User, boss: User | None) -> None:
    user.supervisor = boss
    user.supervisor_nip = boss.employee_id if boss else None
    user.supervisor_name = boss.display_name if boss else None
    user.supervisor_email = boss.email if boss else None


def _signer_profile(signer: User) -> str:
    """The signer becomes OTAAI's D-2 only when their HR fields are empty (as SCCA's demo), so
    the Directorate heads rule opens OTAAI's renewals to them outside BCM."""
    if any((signer.directorate, signer.sub_directorate, signer.division, signer.org_level)):
        return f"kept ({signer.directorate or 'no directorate'}, {signer.org_level or 'no level'})"
    _profile(signer, *USER_ORG["d2_ot"][:5], signer.employee_id)
    db.session.commit()
    return f"set to {OTAAI} D-2"


def _rules() -> None:
    """The default rule (as the migration seeds it) when there is none, and the example D-3
    rule: OTAAI's D-3 may start an Annual review of an overdue or due-in-30 head office
    building of their directorate."""
    if db.session.scalar(db.select(db.func.count(RaAccessRule.id))) == 0:
        db.session.add(
            RaAccessRule(
                name="Directorate heads",
                levels=["D-1", "D-2"],
                directorates=[],
                kinds=[],
                reasons=["annual_review", "structural_change"],
                renewal_statuses=[],
                can_generate=True,
                user_ids=[],
                is_active=True,
                sort_order=0,
            )
        )
    if not db.session.scalars(db.select(RaAccessRule).filter_by(name=D3_RULE)).first():
        db.session.add(
            RaAccessRule(
                name=D3_RULE,
                levels=["D-3"],
                directorates=[],
                kinds=["head_office"],
                reasons=["annual_review"],
                renewal_statuses=["overdue", "due_30"],
                can_generate=False,
                user_ids=[],
                is_active=True,
                sort_order=10,
            )
        )
    db.session.commit()


# The demo branches' areas in the sample region directory (regions.SAMPLE).
DEMO_AREAS = {
    "D07": "Network - Jabar & Jateng Region - Jabar Area II",
    "D08": "Network - Jabar & Jateng Region - Jabar Area I",
    "D10": "Jakarta Region Area I",
}


def _branch_area(key: str) -> dict:
    """A demo branch's region and area: its own in the sample directory, else the first area
    of whatever directory was imported. An empty directory gets the sample."""
    if not regions.units():
        regions.replace(regions.sample_rows())
    pairs = [(item["region"], area["area"]) for item in regions.tree() for area in item["areas"]]
    wanted = DEMO_AREAS.get(key)
    region, area = next((pair for pair in pairs if pair[1] == wanted), pairs[0])
    return {"region": region, "area": area}


def _organization(key: str, kind: str) -> dict:
    """A place's Organization: a building's from PLACE_ORG; a branch's region and area from the
    region directory (which sets its directorate), its own words for the region, its level and
    division."""
    if kind == "branch":
        return {
            **_branch_area(key),
            "region_description": BRANCH_ORG[key],
            "org_level": "D-3",
            "division": "Branch Network",
        }
    directorate, sub_directorate, group, level, division, department = PLACE_ORG[key]
    return {
        "directorate": directorate,
        "sub_directorate": sub_directorate,
        "org_group": group,
        "org_level": level,
        "division": division,
        "department": department,
    }


def _place(ctx: Context, key: str, kind: str, name: str, address: dict, pin: tuple) -> RaLocation:
    """Added by the BCM officer and, unless a case says otherwise, approved by the BCM head."""
    capacity, allowance, units = PEOPLE[key]
    location = locations.create(
        LocationCreate(
            kind=kind,
            name=f"{PREFIX}{name}",
            latitude=pin[0],
            longitude=pin[1],
            onsite_capacity=capacity,
            evacuee_allowance=allowance,
            **address,
            **_organization(key, kind),
        ),
        ctx.users["officer"],
    )
    locations.set_occupants(
        location,
        [
            OccupantIn(unit_name=unit, floor=floor, employee_count=employees,
                       disabled_count=disabled, pregnant_count=pregnant, mtd=mtd, has_bcp=True,
                       alternate_site=kind == "head_office")
            for unit, floor, employees, disabled, pregnant, mtd in units
        ],
        ctx.users["officer"],
    )  # fmt: skip
    ctx.places[key] = location
    return location


def _approve_place(ctx: Context, location: RaLocation) -> None:
    locations.approve(location, "Address checked (demo).", ctx.users["bcmhead"])


def _contacts(location: RaLocation, ctx: Context) -> None:
    city = location.city or "Jakarta"
    locations.set_contacts(
        location,
        [
            ContactIn(kind="floor_warden", name="Satrio Pinandito", phone="0819-0505-6947",
                      group_name="Lantai 1-5", floor="1"),
            ContactIn(kind="floor_warden", name="Wahyu Prasetyo", phone="0813-2244-8890",
                      group_name="Lantai 6-10", floor="6"),
            ContactIn(kind="hospital", name=f"RS Umum {city}", phone="(021) 2762 5500",
                      address=f"Jl. Kesehatan No. 1, {city}"),
            ContactIn(kind="police", name=f"Polsek {location.district}", phone="110",
                      address=f"Jl. Bhayangkara No. 7, {city}"),
            ContactIn(kind="fire_brigade", name=f"Damkar {city}", phone="113",
                      address=f"Jl. Pemadam No. 3, {city}"),
        ],
        ctx.users["officer"],
    )  # fmt: skip


def _team(location: RaLocation, ctx: Context) -> None:
    locations.set_recovery_team(
        location,
        [
            RecoveryTeamMemberIn(team="location_recovery_team", role="Location Incident Commander",
                                 name="Albert Suhandinata", mobile="0811-1216-754"),
            RecoveryTeamMemberIn(team="location_recovery_team",
                                 role="Location Incident Coordinator (LIC)",
                                 name="Legiran", mobile="0812-1000-0001"),
            RecoveryTeamMemberIn(team="damage_assessment_team", role="Building engineer",
                                 name="Dedi Kurniawan", mobile="0812-7788-1100"),
        ],
        ctx.users["officer"],
    )  # fmt: skip
    locations.set_call_tree(
        location,
        [
            CallTreeEntryIn(level=1, caller="Albert Suhandinata", contact_name="Legiran (LIC)",
                            division="Building Management", mobile="0812-1000-0001"),
            CallTreeEntryIn(level=2, caller="Legiran (LIC)", contact_name="Utami",
                            division="Operations", mobile="0812-1000-0003"),
        ],
        ctx.users["officer"],
    )  # fmt: skip


def _ratings(kind: str, place: str, rated: int | None = None) -> list[RatingIn]:
    """Every hazard of the version: the place's hazards (HAZARDS) rated with their own
    mitigation, the rest N/A. With `rated`, only the first `rated` hazards are filled in (a
    draft in progress)."""
    version = active_version(kind)
    levels = BRANCH_LEVELS if kind == "branch" else HO_LEVELS
    plan = HAZARDS[place]
    items = []
    for index, hazard in enumerate(sorted(version.hazards, key=lambda h: h.no)):
        if rated is not None and index >= rated:
            break
        level = plan.get(hazard.code)
        if level is None:
            items.append(RatingIn(code=hazard.code, **dict.fromkeys(KIND_INPUTS[kind], "N/A")))
            continue
        extra = {}
        if level == "high":
            extra = {"action_plan": ACTION_PLAN[hazard.code]}
        items.append(
            RatingIn(code=hazard.code, **levels[level], mitigation=MITIGATION[hazard.code], **extra)
        )
    return items


def _assessment(
    ctx: Context,
    location: RaLocation,
    *,
    assessment_date: date,
    due_date: date | None = None,
    rated: int | None = None,
    signers: dict[str, str] | None = None,
    team: tuple[str, str] = ("lic", "licom"),
) -> RaAssessment:
    """An RA with its LIC/LICOM and signers. `signers` maps the other roles to user keys
    ("signer" is the user running the demo)."""
    kind = location.kind
    lic, licom = (ctx.signer if key == "signer" else ctx.users[key] for key in team)
    defaults = (
        {"approved_by": "bm"}
        if kind == "branch"
        else {"acknowledged_by_unit": "unit", "acknowledged_by_bcm": "bcmhead"}
    )
    picked = {**defaults, **(signers or {})}
    data = AssessmentCreate(
        location_id=location.id,
        period_year=assessment_date.year,
        assessment_date=assessment_date,
        lic_user_id=lic.id,
        lic_phone=lic.mobile_phone or "0812-0000-0000",
        licom_user_id=licom.id,
        licom_phone=licom.mobile_phone or "0812-0000-0000",
        signoffs=[
            SignoffIn(role=role, signer_id=(ctx.signer if key == "signer" else ctx.users[key]).id)
            for role, key in picked.items()
        ],
    )
    # The LIC makes the RA (the assessor is always the LIC).
    # Demo RAs are history: the windows the active version may already have don't apply.
    row = assessments.create(data, active_version(kind), lic, check_window=False)
    if due_date is not None:
        # Demo renewal dates (overdue, due soon) are set directly; the app gives one year.
        row.due_date = due_date
        db.session.commit()
    place = location.name.removeprefix(PREFIX)
    assessments.set_ratings(row, _ratings(kind, place, rated), lic)
    return row


def _signer(row: RaAssessment, role: str) -> User:
    return signoff.signoff(row, role).signer


def _sign_until(row: RaAssessment, stop_before: str | None = None) -> None:
    """Submit, then approve each step in order until `stop_before` (None: to the end)."""
    signoff.submit(row, assessments.evaluate(row).summary.complete, row.created_by)
    for role in signoff.signing_order(row):
        if role == stop_before:
            return
        user = _signer(row, role)
        signoff.approve(row, "Checked (demo).", user, rbac.permission_codes(user))


def _retime(row: RaAssessment, start: datetime, step_days: float = 1.5) -> None:
    """Spread the sign-off from `start`: submitted, then each approval `step_days` working days
    after the one before. The RA itself was created a week before it was submitted."""
    moment = start
    for event in sorted(row.signoff_events, key=lambda item: item.id):
        if event.action == "submitted":
            moment = start
            row.submitted_at = moment
        elif event.action in {"approved", "returned"}:
            moment = _add_working(moment, step_days)
            item = signoff.signoff(row, event.role) if event.role else None
            if event.action == "approved" and item is not None:
                item.approved_at = moment
                item.signed_on = moment.date()
            if event.action == "returned":
                row.returned_at = moment
        event.created_at = moment
    if row.status == "approved":
        row.approved_at = moment
    row.created_at = start - timedelta(days=7)
    row.updated_at = moment
    db.session.commit()


def _waiting(row: RaAssessment, working_days: float, step_days: float = 1.5) -> None:
    """Retime an RA in sign-off so its current step has waited `working_days`."""
    approvals = sum(1 for event in row.signoff_events if event.action == "approved")
    start = _sub_working(now_utc(), working_days)
    for _ in range(approvals):
        start = _sub_working(start, step_days)
    _retime(row, start, step_days)


# --- assessment windows ------------------------------------------------------------------------


def _add_window(
    kind: str,
    name: str,
    reason: str,
    starts_on: date,
    ends_on: date,
    grace: int = 0,
    due_by: date | None = None,
) -> RaAssessmentWindow:
    """A demo window in the module's active version, its reason made "Windows only"."""
    version = active_version(kind)
    if version is None:
        raise DemoError(f"No active RA configuration version for {kind}.")
    for row in version.windows:
        if reason in (row.reasons or []) and row.starts_on <= ends_on and starts_on <= row.ends_on:
            raise DemoError(
                f"The active version's window {row.name} overlaps the demo windows. Run with"
                " --no-windows."
            )
    row = RaAssessmentWindow(
        name=f"{name} {TAG}",
        reasons=[reason],
        starts_on=starts_on,
        ends_on=ends_on,
        grace_days=grace,
        reminder_days=[30, 14, 3] if due_by else [],
        due_by=due_by,
        sort_order=len(version.windows),
    )
    version.windows.append(row)
    version.availability = {**(version.availability or {}), reason: WINDOWS}
    db.session.commit()
    return row


def _started_in(assessment: RaAssessment, window: RaAssessmentWindow) -> None:
    """Record that a seeded RA was started in a window (as if it was, back then)."""
    edit_until = windows.grace_end(run_of(window, None))
    windows.stamp(assessment, windows.Start(window=window, edit_until=edit_until))
    db.session.commit()


def _exception(
    ctx: Context,
    kind: str,
    reason: str,
    ends_on: date,
    note: str,
    *,
    location: RaLocation | None = None,
    name: str | None = None,
    revoked: bool = False,
) -> None:
    bcm = ctx.users["officer"]
    row = RaWindowException(
        kind=kind,
        reason=reason,
        location=location,
        location_name=None if location else name,
        ends_on=ends_on,
        note=f"{note} {TAG}",
        granted_by=bcm,
        granted_at=now_utc() - timedelta(days=3),
    )
    if revoked:
        row.revoked_by = bcm
        row.revoked_at = now_utc() - timedelta(hours=6)
    db.session.add(row)
    db.session.commit()


def _draft_of(location: RaLocation) -> RaAssessment:
    return next(row for row in location.assessments if row.status == "draft")


def _window_cases(ctx: Context, today: date, d01, d03, d08, d09) -> None:
    def days(count: int) -> date:
        return today + timedelta(days=count)

    annual = _add_window(
        "head_office", "Annual review now", "annual_review", days(-20), days(25), 5, days(90)
    )
    past = _add_window("head_office", "New buildings last", "new_building", days(-40), days(-3), 7)
    _add_window("head_office", "New buildings next", "new_building", days(30), days(60))
    earlier = _add_window("branch", "New branches earlier", "new_building", days(-100), days(-70))
    _started_in(_draft_of(d03), annual)
    _started_in(_draft_of(d09), past)
    _started_in(_draft_of(d08), earlier)
    _exception(
        ctx,
        "head_office",
        "structural_change",
        days(7),
        "Renovation of two floors; the annual review follows in the window.",
        location=d01,
    )
    _exception(
        ctx,
        "head_office",
        "new_building",
        days(14),
        "Lease signed early; the building opens before the next window.",
        name=f"{PREFIX}Menara Kebon Sirih",
    )
    _exception(
        ctx,
        "head_office",
        "annual_review",
        days(30),
        "Asked for an early review; it moved into the open window instead.",
        location=d01,
        revoked=True,
    )
    ctx.cases["W1"] = f"Annual review window open until {days(25).isoformat()} (D03's draft)"
    ctx.cases["W2"] = "New building window closed, in its grace days (D09's draft)"
    ctx.cases["W3"] = f"New building window next on {days(30).isoformat()}"
    ctx.cases["W4"] = "RA Branch: New building window closed (D08's draft is read-only)"


# --- the cases ---------------------------------------------------------------------------------


def seed(signer_email: str, password: str | None = None, with_windows: bool = True) -> dict:
    """Create the ten demo places. `signer_email` is the user who sees the Approval cases.
    `with_windows`: turn on the assessment windows in the active versions (W1-W4)."""
    if _demo_locations() or _demo_windows():
        raise DemoError("Demo data already exists. Run with --reset to make it again.")
    signer = user_service.get_by_username(signer_email)
    if signer is None:
        raise DemoError(f"No user {signer_email}. Pick a user who can sign in.")
    if "ra.access" not in rbac.permission_codes(signer):
        raise DemoError(f"{signer_email} has no RA access. Give them a role first.")
    for kind in KINDS:
        if active_version(kind) is None:
            raise DemoError(f"No active RA configuration version for {kind}.")

    ctx = Context(signer=signer)
    today = local_today()
    jakarta = {"province": "DKI Jakarta", "city": "Jakarta Selatan"}
    # The RA services send no email while seeding (reminders and alerts run separately).
    _users(ctx, password)
    ctx.cases["signer"] = f"HR profile {_signer_profile(signer)}"
    _rules()

    # D01: approved last cycle, renewal overdue; an open flood disaster at the building.
    d01 = _place(ctx, "D01", "head_office", "Menara Sudirman",
                 {"address": "Jl. Jend. Sudirman Kav. 25", **jakarta, "district": "Setiabudi",
                  "zip_code": "12920"}, (-6.2146, 106.8183))  # fmt: skip
    _approve_place(ctx, d01)
    _contacts(d01, ctx)
    _team(d01, ctx)
    ra = _assessment(ctx, d01, assessment_date=today - timedelta(days=400),
                     due_date=today - timedelta(days=35),
                     signers={"acknowledged_by_unit": "signer"})  # fmt: skip
    _sign_until(ra)
    _retime(ra, _at_nine(today - timedelta(days=395)))
    flood = crisis.create(
        CrisisCreate(
            hazard_code="H01",
            location_id=d01.id,
            radius_m=1000,
            description="Banjir setinggi 40 cm di sekitar gedung dan basement; jalan di depan "
            "gedung ditutup.",
            started_at=now_utc() - timedelta(hours=5),
            note="Reported by building management (demo).",
        ),
        ctx.users["officer"],
    )
    crisis.approve(flood, "Confirmed by the BCM head (demo).", ctx.users["bcmhead"])
    ctx.cases["D01"] = f"{ra.ref_no} approved, renewal overdue; disaster {flood.ref_no} open"

    # D02: approved, renewal due within 30 days.
    d02 = _place(ctx, "D02", "head_office", "Graha Thamrin",
                 {"address": "Jl. M.H. Thamrin No. 59", "province": "DKI Jakarta",
                  "city": "Jakarta Pusat", "district": "Menteng", "zip_code": "10350"},
                 (-6.1951, 106.8231))  # fmt: skip
    _approve_place(ctx, d02)
    _contacts(d02, ctx)
    ra = _assessment(ctx, d02, assessment_date=today - timedelta(days=345),
                     due_date=today + timedelta(days=20))  # fmt: skip
    _sign_until(ra)
    _retime(ra, _at_nine(today - timedelta(days=340)))
    ctx.cases["D02"] = f"{ra.ref_no} approved, renewal due in 20 days"

    # D03: approved, due in 31-90 days; next cycle in draft (copied, half done).
    d03 = _place(ctx, "D03", "head_office", "Wisma Kuningan",
                 {"address": "Jl. H.R. Rasuna Said Kav. C-11", **jakarta,
                  "district": "Setiabudi", "zip_code": "12940"},
                 (-6.2224, 106.8323))  # fmt: skip
    _approve_place(ctx, d03)
    _contacts(d03, ctx)
    # One RA per building per year (the period is the assessment date's year): the draft is
    # this year's, the approved RA last year's, whatever today's date is.
    draft_date = max(today - timedelta(days=3), date(today.year, 1, 1))
    last_cycle = min(today - timedelta(days=300), date(draft_date.year - 1, 12, 31))
    ra = _assessment(ctx, d03, assessment_date=last_cycle,
                     due_date=today + timedelta(days=65))  # fmt: skip
    _sign_until(ra)
    _retime(ra, _at_nine(today - timedelta(days=295)))
    draft = _assessment(ctx, d03, assessment_date=draft_date, rated=16)
    ctx.cases["D03"] = f"{ra.ref_no} approved, due in 65 days; {draft.ref_no} draft (16/33)"

    # D04: in sign-off, waiting for the signer (Acknowledged by, unit head).
    d04 = _place(ctx, "D04", "head_office", "Plaza Senayan",
                 {"address": "Jl. Asia Afrika No. 8", "province": "DKI Jakarta",
                  "city": "Jakarta Pusat", "district": "Tanah Abang", "zip_code": "10270"},
                 (-6.2253, 106.7997))  # fmt: skip
    _approve_place(ctx, d04)
    _contacts(d04, ctx)
    ra = _assessment(ctx, d04, assessment_date=today - timedelta(days=10),
                     signers={"acknowledged_by_unit": "signer"})  # fmt: skip
    _sign_until(ra, stop_before="acknowledged_by_unit")
    _waiting(ra, 2)
    ctx.cases["D04"] = f"{ra.ref_no} waiting for you (Acknowledged by), 2 working days"

    # D05: in sign-off, stuck at Reviewed by for 8 working days: escalated.
    d05 = _place(ctx, "D05", "head_office", "Gedung Bintaro",
                 {"address": "Jl. Jend. Sudirman Sektor 7", "province": "Banten",
                  "city": "Tangerang Selatan", "district": "Pondok Aren",
                  "zip_code": "15224"}, (-6.2716, 106.7194))  # fmt: skip
    _approve_place(ctx, d05)
    _contacts(d05, ctx)
    ra = _assessment(ctx, d05, assessment_date=today - timedelta(days=25))
    _sign_until(ra, stop_before="reviewed_by")
    _waiting(ra, 8)
    ctx.cases["D05"] = f"{ra.ref_no} waiting 8 working days at Reviewed by: escalated"

    # D06: returned for changes by the BCM head.
    d06 = _place(ctx, "D06", "head_office", "Tower Kemang",
                 {"address": "Jl. Kemang Raya No. 2", **jakarta,
                  "district": "Mampang Prapatan", "zip_code": "12730"},
                 (-6.2607, 106.8136))  # fmt: skip
    _approve_place(ctx, d06)
    _contacts(d06, ctx)
    ra = _assessment(ctx, d06, assessment_date=today - timedelta(days=20))
    _sign_until(ra, stop_before="acknowledged_by_bcm")
    head = ctx.users["bcmhead"]
    signoff.return_to_draft(
        ra,
        "H14 (Kebakaran): describe the sprinkler test and the APAR inspection, then submit again.",
        head,
        rbac.permission_codes(head),
    )
    _retime(ra, _at_nine(today - timedelta(days=12)))
    ctx.cases["D06"] = f"{ra.ref_no} returned for changes by the BCM head"

    # D07: branch, approved with a High residual; a pending disaster (signer approves).
    d07 = _place(ctx, "D07", "branch", "KCP Bogor Pajajaran",
                 {"address": "Jl. Pajajaran No. 27", "province": "Jawa Barat",
                  "city": "Bogor", "district": "Bogor Timur", "zip_code": "16143"},
                 (-6.5944, 106.8060))  # fmt: skip
    _approve_place(ctx, d07)
    _contacts(d07, ctx)
    ra = _assessment(ctx, d07, assessment_date=today - timedelta(days=150),
                     team=("bosm", "nrsoh"))  # fmt: skip
    _sign_until(ra)
    _retime(ra, _at_nine(today - timedelta(days=145)))
    quake = crisis.create(
        CrisisCreate(
            hazard_code="H03",
            location_id=d07.id,
            radius_m=10000,
            description="Gempa M5,1 terasa kuat di kantor cabang; retakan di dinding lantai 2, "
            "struktur sedang diperiksa.",
            started_at=now_utc() - timedelta(hours=1),
            note="Declared by the BCM officer (demo). Waiting for approval.",
        ),
        ctx.users["officer"],
    )
    ctx.cases["D07"] = (
        f"{ra.ref_no} approved with a High residual; disaster {quake.ref_no} pending approval"
    )

    # D08: branch draft, 12 of 33 hazards rated.
    d08 = _place(ctx, "D08", "branch", "KC Bandung Asia Afrika",
                 {"address": "Jl. Asia Afrika No. 120", "province": "Jawa Barat",
                  "city": "Bandung", "district": "Sumur Bandung", "zip_code": "40112"},
                 (-6.9218, 107.6070))  # fmt: skip
    _approve_place(ctx, d08)
    _contacts(d08, ctx)
    draft = _assessment(ctx, d08, assessment_date=today - timedelta(days=5), rated=12,
                        team=("bosm", "nrsoh"))  # fmt: skip
    ctx.cases["D08"] = f"{draft.ref_no} draft (12/33)"

    # D09: new building waiting for approval; its RA is complete (the building approver signs
    # it too once submitted).
    d09 = _place(ctx, "D09", "head_office", "Menara Cikini",
                 {"address": "Jl. Cikini Raya No. 60", "province": "DKI Jakarta",
                  "city": "Jakarta Pusat", "district": "Menteng", "zip_code": "10330"},
                 (-6.1889, 106.8394))  # fmt: skip
    _contacts(d09, ctx)
    draft = _assessment(ctx, d09, assessment_date=today - timedelta(days=2))
    ctx.cases["D09"] = f"new building waiting for approval; {draft.ref_no} complete draft"

    # D10: branch approved; making it inactive waits for approval.
    d10 = _place(ctx, "D10", "branch", "KCP Depok Margonda",
                 {"address": "Jl. Margonda Raya No. 358", "province": "Jawa Barat",
                  "city": "Depok", "district": "Beji", "zip_code": "16424"},
                 (-6.3693, 106.8326))  # fmt: skip
    _approve_place(ctx, d10)
    _contacts(d10, ctx)
    ra = _assessment(ctx, d10, assessment_date=today - timedelta(days=200),
                     team=("bosm", "nrsoh"))  # fmt: skip
    _sign_until(ra)
    _retime(ra, _at_nine(today - timedelta(days=195)))
    locations.update(d10, LocationUpdate(is_active=False), ctx.users["officer"])
    ctx.cases["D10"] = f"{ra.ref_no} approved; deactivation of the branch pending approval"

    if with_windows:
        _window_cases(ctx, today, d01, d03, d08, d09)

    ctx.cases["scope"] = (
        f"{OTAAI}: D01, D03, D05; {CEBB}: D02, D04, D06, D09; {NETWORK}: D07, D08, D10."
        f" Directorate heads (D-1, D-2) see their directorate's renewals; the D-3 rule opens"
        f" D01 (overdue) to {ctx.users['d3_ot'].display_name}"
    )
    return {
        "locations": len(ctx.places),
        "cases": ctx.cases,
        "users": [user.email for user in ctx.users.values()],
    }
