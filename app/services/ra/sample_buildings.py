"""Five dummy head office buildings with every tab of the building page filled in: details and
organization, map pin, emergency contacts, occupants, recovery team and call tree
(`flask ra seed-buildings`). Never in production.

They are approved and have no RA yet, so each one is ready for a New building RA. Their names
start with "DUMMY ", which keeps them apart from `flask ra seed-demo` (its "DEMO " places):
`reset()` removes exactly these five, with any RA or disaster made on them since. They are added
by the demo BCM officer and approved by the demo BCM head (four-eyes), the demo users of
services/ra/demo.py. Missing divisions are added to RA HO's active version (and its draft, if
there is one); existing ones of the same name are used as they are.
"""

from __future__ import annotations

from ...extensions import db
from ...models import AuditEvent, RaAssessment, RaCrisisEvent, RaLocation, RaVersionDivision
from ...schemas.ra import (
    CallTreeEntryIn,
    ContactIn,
    DivisionIn,
    LocationCreate,
    OccupantIn,
    RecoveryTeamMemberIn,
)
from . import demo, divisions, locations
from .admin_config import draft_version
from .formula import active_version

PREFIX = "DUMMY "

# name, MTD band, critical rating
DIVISIONS = (
    ("Treasury", "0-4 hours", "Critical"),
    ("Information Technology Operations", "0-4 hours", "Critical"),
    ("Customer Care", "0-4 hours", "Critical"),
    ("Retail Banking Operations", "4-12 hours", "Very Important"),
    ("Finance & Accounting", "12-24 hours", "Very Important"),
    ("Human Capital", "24-48 hours", "Important"),
    ("Procurement", "24-48 hours", "Important"),
    ("Legal", "> 48 hours", "Necessary"),
)  # fmt: skip

BUILDINGS = (
    {
        "name": "Wisma Gatot Subroto",
        "address": "Jl. Jend. Gatot Subroto Kav. 36-38, Kuningan Barat",
        "province": "DKI Jakarta", "city": "Jakarta Selatan", "district": "Mampang Prapatan",
        "zip_code": "12710", "pin": (-6.233421, 106.824630),
        "org": ("Operations Directorate", "Operations Support", "Building Management Group",
                "D-2", "Facility Management", "Building Services Jakarta"),
        "wardens": (("Andi Saputra", "0812-3311-0101", "Lantai 1-8", "1"),
                    ("Rina Kusumawati", "0813-4422-0102", "Lantai 9-16", "9"),
                    ("Hendra Wijaya", "0815-5533-0103", "Lantai 17-24", "17")),
        "hospital": ("RS Siloam Semanggi", "(021) 2996 2888",
                     "Jl. Garnisun Dalam No. 2-3, Karet Semanggi, Jakarta Selatan"),
        "police": ("Polsek Mampang Prapatan", "(021) 799 1366",
                   "Jl. Mampang Prapatan Raya No. 1, Jakarta Selatan"),
        "fire": ("Sudin Gulkarmat Jakarta Selatan", "(021) 7590 1515",
                 "Jl. Prapanca Raya No. 2, Jakarta Selatan"),
        "other": ("PLN UP3 Bulungan (gangguan listrik)", "123",
                  "Jl. Sisingamangaraja No. 1, Jakarta Selatan"),
        "units": (
            ("Treasury", "18", 46, 1, 2, "Mar 2027, Mei 2027", False, None, True, True),
            ("Information Technology Operations", "20-21", 120, 2, 3,
             "Feb 2027, Apr 2027, Jun 2027", True, "07.00-15.00, 15.00-23.00, 23.00-07.00",
             True, True),
            ("Finance & Accounting", "12", 64, 0, 1, "Jan 2027", False, None, True, False),
            ("Legal", "10", 22, 0, 0, None, False, None, False, False),
        ),
        "commander": ("Bambang Hartono", "0811-1800-2001"),
        "lic": ("Legiran", "0812-1000-0001"),
    },
    {
        "name": "Graha Rasuna Said",
        "address": "Jl. H.R. Rasuna Said Kav. C-5, Karet Kuningan",
        "province": "DKI Jakarta", "city": "Jakarta Selatan", "district": "Setiabudi",
        "zip_code": "12940", "pin": (-6.221560, 106.831980),
        "org": ("Retail Banking Directorate", "Retail Operations", "Retail Support Group",
                "D-3", "Retail Banking Operations", "Retail Back Office"),
        "wardens": (("Dewi Lestari", "0812-6611-0201", "Lantai 1-6", "1"),
                    ("Yusuf Ramadhan", "0813-7722-0202", "Lantai 7-12", "7")),
        "hospital": ("RS Medistra", "(021) 521 0200",
                     "Jl. Jend. Gatot Subroto Kav. 59, Kuningan Timur, Jakarta Selatan"),
        "police": ("Polsek Setiabudi", "(021) 520 5470",
                   "Jl. Halimun Raya No. 1, Setiabudi, Jakarta Selatan"),
        "fire": ("Pos Damkar Setiabudi", "(021) 829 2112",
                 "Jl. Setiabudi Tengah No. 4, Jakarta Selatan"),
        "other": ("Palang Merah Indonesia DKI Jakarta", "(021) 390 6666",
                  "Jl. Kramat Raya No. 47, Jakarta Pusat"),
        "units": (
            ("Retail Banking Operations", "3-5", 150, 2, 4,
             "Des 2026, Feb 2027, Mar 2027, Jul 2027", False, None, True, True),
            ("Customer Care", "6", 85, 1, 2, "Jan 2027, Apr 2027", True,
             "06.00-14.00, 14.00-22.00", True, True),
            ("Human Capital", "9", 38, 0, 1, "Mei 2027", False, None, True, False),
        ),
        "commander": ("Sri Wahyuni", "0811-1800-2002"),
        "lic": ("Agus Salim", "0812-2200-0202"),
    },
    {
        "name": "Gedung TB Simatupang",
        "address": "Jl. Letjen T.B. Simatupang Kav. 18, Cilandak Barat",
        "province": "DKI Jakarta", "city": "Jakarta Selatan", "district": "Cilandak",
        "zip_code": "12430", "pin": (-6.291820, 106.807640),
        "org": ("Information Technology Directorate", "IT Infrastructure", "Data Center Group",
                "D-2", "Information Technology Operations", "Data Center Operations"),
        "wardens": (("Fajar Nugroho", "0812-8811-0301", "Lantai 1-4", "1"),
                    ("Maya Sari", "0813-9922-0302", "Lantai 5-8", "5")),
        "hospital": ("RS Fatmawati", "(021) 750 1524",
                     "Jl. R.S. Fatmawati Raya No. 4, Cilandak, Jakarta Selatan"),
        "police": ("Polsek Cilandak", "(021) 769 3410",
                   "Jl. R.A. Kartini No. 1, Cilandak Barat, Jakarta Selatan"),
        "fire": ("Pos Damkar Cilandak", "(021) 750 2121",
                 "Jl. Cilandak KKO No. 2, Jakarta Selatan"),
        "other": ("PLN UP3 Lenteng Agung (gangguan listrik)", "123",
                  "Jl. Raya Lenteng Agung No. 1, Jakarta Selatan"),
        "units": (
            ("Information Technology Operations", "2-4", 180, 1, 3,
             "Jan 2027, Mar 2027, Agu 2027", True, "07.00-15.00, 15.00-23.00, 23.00-07.00",
             True, True),
            ("Procurement", "6", 30, 0, 1, "Apr 2027", False, None, True, False),
            ("Finance & Accounting", "7", 42, 1, 0, None, False, None, True, True),
        ),
        "commander": ("Rudi Hermawan", "0811-1800-2003"),
        "lic": ("Taufik Hidayat", "0812-2200-0303"),
    },
    {
        "name": "Menara Kelapa Gading",
        "address": "Jl. Boulevard Raya Blok LA3 No. 1, Kelapa Gading Barat",
        "province": "DKI Jakarta", "city": "Jakarta Utara", "district": "Kelapa Gading",
        "zip_code": "14240", "pin": (-6.157140, 106.906870),
        "org": ("Operations Directorate", "Operations Support", "Building Management Group",
                "D-3", "Facility Management", "Building Services Jakarta Utara"),
        "wardens": (("Bayu Firmansyah", "0812-1212-0401", "Lantai 1-5", "1"),
                    ("Lia Anggraini", "0813-2323-0402", "Lantai 6-10", "6")),
        "hospital": ("RS Mitra Keluarga Kelapa Gading", "(021) 4585 3333",
                     "Jl. Bukit Gading Raya Kav. 2, Kelapa Gading, Jakarta Utara"),
        "police": ("Polsek Kelapa Gading", "(021) 452 5110",
                   "Jl. Boulevard Barat Raya No. 2, Kelapa Gading, Jakarta Utara"),
        "fire": ("Sudin Gulkarmat Jakarta Utara", "(021) 430 2121",
                 "Jl. Yos Sudarso No. 5, Tanjung Priok, Jakarta Utara"),
        "other": ("Posko Banjir Kelurahan Kelapa Gading Barat", "(021) 452 2001",
                  "Jl. Pelepah Kuning No. 1, Kelapa Gading, Jakarta Utara"),
        "units": (
            ("Customer Care", "3", 70, 1, 2, "Feb 2027, Jun 2027", True,
             "07.00-15.00, 15.00-23.00", True, True),
            ("Retail Banking Operations", "4-5", 95, 0, 2, "Mar 2027, Mei 2027", False, None,
             True, False),
            ("Treasury", "8", 18, 0, 0, None, False, None, True, True),
        ),
        "commander": ("Dian Pratiwi", "0811-1800-2004"),
        "lic": ("Joko Susilo", "0812-2200-0404"),
    },
    {
        "name": "Gedung BSD Green Office",
        "address": "Jl. BSD Grand Boulevard Kav. 8, Lengkong Kulon",
        "province": "Banten", "city": "Tangerang Selatan", "district": "Serpong",
        "zip_code": "15345", "pin": (-6.302060, 106.652720),
        "org": ("Finance Directorate", "Finance Operations", "Accounting Group",
                "D-3", "Finance & Accounting", "Shared Service Center"),
        "wardens": (("Galih Pratama", "0812-4545-0501", "Lantai 1-3", "1"),
                    ("Nur Aini", "0813-5656-0502", "Lantai 4-6", "4")),
        "hospital": ("RS Eka Hospital BSD", "(021) 2565 5555",
                     "Central Business District Lot IX, BSD City, Tangerang Selatan"),
        "police": ("Polsek Serpong", "(021) 537 0110",
                   "Jl. Raya Serpong No. 1, Serpong, Tangerang Selatan"),
        "fire": ("Damkar Kota Tangerang Selatan", "(021) 7463 0113",
                 "Jl. Raya Puspiptek No. 1, Setu, Tangerang Selatan"),
        "other": ("BPBD Kota Tangerang Selatan", "(021) 2222 1000",
                  "Jl. Witana Harja No. 1, Pamulang, Tangerang Selatan"),
        "units": (
            ("Finance & Accounting", "2-3", 110, 1, 3, "Jan 2027, Feb 2027, Jun 2027",
             False, None, True, True),
            ("Human Capital", "4", 45, 1, 1, "Apr 2027", False, None, True, False),
            ("Procurement", "5", 28, 0, 0, None, False, None, False, False),
            ("Legal", "6", 16, 0, 1, "Mar 2027", False, None, True, False),
        ),
        "commander": ("Hadi Santoso", "0811-1800-2005"),
        "lic": ("Wawan Setiawan", "0812-2200-0505"),
    },
)  # fmt: skip


class SampleError(Exception):
    pass


def _locations() -> list[RaLocation]:
    return list(db.session.scalars(db.select(RaLocation).where(RaLocation.name.like(f"{PREFIX}%"))))


def reset() -> int:
    """Delete the DUMMY buildings with any RA or disaster made on them. The division list and
    the demo users stay."""
    places = _locations()
    ids = [place.id for place in places]
    if not ids:
        return 0
    for event in db.session.scalars(
        db.select(RaCrisisEvent).where(RaCrisisEvent.location_id.in_(ids))
    ):
        db.session.delete(event)
    rows = list(
        db.session.scalars(db.select(RaAssessment).where(RaAssessment.location_id.in_(ids)))
    )
    assessment_ids = [row.id for row in rows]
    for row in rows:
        db.session.delete(row)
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
    return len(places)


def _divisions() -> dict[str, RaVersionDivision]:
    """The divisions the units pick, by name: RA HO's active version's own, added when missing
    (to its draft too, so publishing the draft keeps them)."""
    found: dict[str, RaVersionDivision] = {}
    versions = (active_version("head_office"), draft_version("head_office"))
    for version in filter(None, versions):
        for name, mtd, rating in DIVISIONS:
            division = next((d for d in version.divisions if d.name.lower() == name.lower()), None)
            if division is None:
                division = divisions.add(
                    version, DivisionIn(name=name, mtd=mtd, critical_rating=rating)
                )
            found.setdefault(name, division)
    db.session.commit()
    return found


def _contacts(spec: dict) -> list[ContactIn]:
    items = [
        ContactIn(kind="floor_warden", name=name, phone=phone, group_name=group, floor=floor)
        for name, phone, group, floor in spec["wardens"]
    ]
    for kind, key in (
        ("hospital", "hospital"),
        ("police", "police"),
        ("fire_brigade", "fire"),
        ("other", "other"),
    ):
        name, phone, address = spec[key]
        items.append(ContactIn(kind=kind, name=name, phone=phone, address=address))
    return items


def _occupants(spec: dict, found: dict[str, RaVersionDivision]) -> list[OccupantIn]:
    directorate = spec["org"][0]
    items = []
    for (
        unit,
        floor,
        employees,
        disabled,
        pregnant,
        due_dates,
        shifts,
        shift_times,
        has_bcp,
        alternate,
    ) in spec["units"]:
        items.append(
            OccupantIn(
                division_id=found[unit].ref,
                floor=floor,
                directorate=directorate,
                company="PT Bank Contoh Indonesia Tbk",
                employee_count=employees,
                disabled_count=disabled,
                pregnant_count=pregnant,
                pregnant_due_dates=due_dates,
                shift_work=shifts,
                shift_times=shift_times,
                has_bcp=has_bcp,
                alternate_site=alternate,
                remarks=(
                    "Alternate site: Disaster Recovery Center Sentul (20 kursi)."
                    if alternate
                    else "Bekerja dari rumah (WFH) bila gedung tidak dapat digunakan."
                ),
            )
        )
    return items


def _team(spec: dict) -> list[RecoveryTeamMemberIn]:
    commander, commander_mobile = spec["commander"]
    lic, lic_mobile = spec["lic"]
    tail = spec["lic"][1][-2:]
    rows = (
        ("location_recovery_team", "Location Incident Commander", commander, commander_mobile,
         "(021) 750 10" + tail),
        ("location_recovery_team", "Location Incident Coordinator (LIC)", lic, lic_mobile, None),
        ("location_recovery_team", "Alternate Location Incident Commander", "Crispina",
         "0812-1000-0002", None),
        ("damage_assessment_team", "Building engineer", "Dedi Kurniawan", "0812-7788-11" + tail,
         None),
        ("damage_assessment_team", "Mechanical & electrical engineer", "Eko Prasetyo",
         "0812-7788-12" + tail, None),
        ("emergency_response_team", "Fire warden coordinator", "Satrio Pinandito",
         "0819-0505-69" + tail, None),
        ("emergency_response_team", "First aider", "Ratna Dewi", "0813-6060-70" + tail, None),
        ("emergency_response_team", "Security chief", "Slamet Riyadi", "0812-9090-80" + tail,
         None),
        ("core_support_team", "IT support", "Kevin Halim", "0811-3030-90" + tail, None),
        ("core_support_team", "Human Capital liaison", "Fitri Handayani", "0813-4040-91" + tail,
         None),
        ("core_support_team", "Corporate communication", "Arief Budiman",
         "0812-5050-92" + tail, None),
    )  # fmt: skip
    return [
        RecoveryTeamMemberIn(team=team, role=role, name=name, mobile=mobile, home_phone=home)
        for team, role, name, mobile, home in rows
    ]


def _call_tree(spec: dict) -> list[CallTreeEntryIn]:
    commander, _ = spec["commander"]
    lic, lic_mobile = spec["lic"]
    tail = lic_mobile[-2:]
    lic_label = f"{lic} (LIC)"
    rows = (
        (1, commander, lic_label, "Location Incident Coordinator", lic_mobile),
        (1, commander, "Crispina (LICOM)", "Alternate Location Incident Commander",
         "0812-1000-0002"),
        (2, lic_label, "Dedi Kurniawan", "Damage assessment team", "0812-7788-11" + tail),
        (2, lic_label, "Satrio Pinandito", "Emergency response team", "0819-0505-69" + tail),
        (2, lic_label, "Kevin Halim", "Core support team", "0811-3030-90" + tail),
    )  # fmt: skip
    entries = [
        CallTreeEntryIn(level=level, caller=caller, contact_name=name, division=division,
                        mobile=mobile)
        for level, caller, name, division, mobile in rows
    ]  # fmt: skip
    # Level 3: every unit head in the building, called by the floor warden of their floor.
    warden = spec["wardens"][0][0]
    for index, unit in enumerate(spec["units"]):
        entries.append(
            CallTreeEntryIn(
                level=3,
                caller=warden,
                contact_name=f"Kepala {unit[0]}",
                division=unit[0],
                mobile=f"0817-77{tail}-{index + 1:02d}00",
                home_phone=f"(021) 8800 {index + 1}{tail}0",
            )
        )
    return entries


def seed() -> list[RaLocation]:
    """Create the five DUMMY buildings, every tab filled in."""
    if _locations():
        raise SampleError("The dummy buildings already exist. Run with --reset to make them again.")
    # The demo BCM officer adds them and the demo BCM head approves them (four-eyes).
    ctx = demo.Context(signer=None)
    demo._users(ctx, None)
    officer, head = ctx.users["officer"], ctx.users["bcmhead"]
    found = _divisions()
    made = []
    for spec in BUILDINGS:
        directorate, sub_directorate, group, level, division, department = spec["org"]
        location = locations.create(
            LocationCreate(
                kind="head_office",
                name=f"{PREFIX}{spec['name']}",
                address=spec["address"],
                province=spec["province"],
                city=spec["city"],
                district=spec["district"],
                zip_code=spec["zip_code"],
                directorate=directorate,
                sub_directorate=sub_directorate,
                org_group=group,
                org_level=level,
                division=division,
                department=department,
                latitude=spec["pin"][0],
                longitude=spec["pin"][1],
            ),
            officer,
            notify=False,
        )
        locations.approve(location, "Dummy building: address checked.", head)
        locations.set_contacts(location, _contacts(spec), officer)
        locations.set_occupants(location, _occupants(spec, found), officer)
        locations.set_recovery_team(location, _team(spec), officer)
        locations.set_call_tree(location, _call_tree(spec), officer)
        made.append(location)
    return made
