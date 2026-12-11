"""flask ra seed-demo: ten demo buildings and branches, one per RA use case."""

from datetime import date

import pytest

from app.extensions import db
from app.models import RaAssessment, RaLocation, RaWindowException
from app.services.ra import demo, windows
from app.services.ra.formula import active_version
from tests.conftest import ALAN, assert_search_filters_filled, sign_in
from tests.ra.ra_seed import seed_playbook, seed_ra_formula

MONITORING = "/api/ra/monitoring"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    seed_playbook()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def test_seed_makes_every_case_and_reset_removes_it(ra):
    result = demo.seed(ALAN["email"], "Demo-Check-2026-x")
    assert result["locations"] == 10
    assert set(result["cases"]) == (
        {f"D{n:02d}" for n in range(1, 11)} | {f"W{n}" for n in range(1, 5)} | {"signer", "scope"}
    )

    # Assessment windows: the drafts show an open window, grace days and a closed window.
    phases = {}
    for row in db.session.scalars(db.select(RaAssessment).where(RaAssessment.status == "draft")):
        state = windows.state(row)
        if state:
            phases[row.location.name] = state["phase"]
    assert phases == {
        "DEMO Wisma Kuningan": "open",
        "DEMO Menara Cikini": "grace",
        "DEMO KC Bandung Asia Afrika": "closed",
    }
    assert windows.current("head_office")["reasons"]
    exceptions = ra.get("/api/ra/window-exceptions?status=all").json["items"]
    assert sorted((row["reason"], row["active"]) for row in exceptions) == [
        ("annual_review", False),
        ("new_building", True),
        ("structural_change", True),
    ]

    # Monitoring (RA): renewals overdue, due in 30 and in 31-90 days (here 61-90, BIA's split).
    renewals = ra.get(f"{MONITORING}/renewals").json["counts"]
    assert renewals == {
        "overdue": 1, "due_30": 1, "due_90": 1, "due_31_60": 0, "due_61_90": 1,
    }  # fmt: skip
    register = {
        row["location"]["name"]: row for row in ra.get(f"{MONITORING}/register").json["items"]
    }
    kuningan = register["DEMO Wisma Kuningan"]
    assert kuningan["approved"] and kuningan["open"]["status"] == "draft"
    assert len(kuningan["history"]) == 2
    assert register["DEMO Tower Kemang"]["open"]["is_returned"] is True

    # Approval: one RA waits for Alan; the BCM board has the escalated one.
    inbox = ra.get("/api/ra/approvals/inbox").json["items"]
    assert [row["location"]["name"] for row in inbox] == ["DEMO Plaza Senayan"]
    board = {
        row["location"]["name"]: row["level"]
        for row in ra.get("/api/ra/approvals/board").json["items"]
    }
    assert board == {"DEMO Plaza Senayan": "ok", "DEMO Gedung Bintaro": "escalated"}
    history = ra.get("/api/ra/approvals/history").json["items"]
    assert any(row["action"] == "approved" for row in history)

    # Approvals of buildings and incidents, waiting for Alan (someone other than who asked).
    pending = ra.get("/api/ra/locations?kind=all&approval=pending&page=1").json["items"]
    assert sorted((row["name"], row["approval"]["action"]) for row in pending) == [
        ("DEMO KCP Depok Margonda", "deactivate"),
        ("DEMO Menara Cikini", "register"),
    ]
    assert all(row["approval_can"]["approve"] for row in pending)
    crises = {row["status"] for row in ra.get("/api/ra/map").json["crises"]}
    assert crises == {"open", "pending"}

    # RA Branch: a draft and two approved RAs.
    branch = ra.get(f"{MONITORING}/register?kind=branch").json["items"]
    assert {row["location"]["name"] for row in branch} >= {
        "DEMO KCP Bogor Pajajaran",
        "DEMO KC Bandung Asia Afrika",
    }

    with pytest.raises(demo.DemoError):
        demo.seed(ALAN["email"])
    removed = demo.reset()
    assert removed == {"locations": 10, "assessments": 11, "incidents": 2, "rules": 1}
    assert not db.session.scalars(
        db.select(RaLocation).where(RaLocation.name.like("DEMO %"))
    ).first()
    for kind in ("head_office", "branch"):
        version = active_version(kind)
        assert (list(version.windows), version.availability) == ([], None)
    assert db.session.query(RaWindowException).count() == 0
    # The demo can be made again.
    assert demo.seed(ALAN["email"])["locations"] == 10


@pytest.mark.parametrize("today", [date(2026, 10, 28), date(2027, 1, 2), date(2026, 12, 31)])
def test_seed_works_on_any_date(ra, monkeypatch, today):
    """Wisma Kuningan has last year's approved RA and this year's draft, on every date (from
    27 October both used to fall in the same year, which is refused)."""
    monkeypatch.setattr(demo, "local_today", lambda *args: today)
    result = demo.seed(ALAN["email"], "Demo-Check-2026-x")
    assert result["locations"] == 10
    kuningan = db.session.scalars(db.select(RaLocation).filter_by(name="DEMO Wisma Kuningan")).one()
    periods = sorted(assessment.period_year for assessment in kuningan.assessments)
    assert periods == [today.year - 1, today.year]


def test_seed_fills_the_organization_and_the_access_scope_like_sccas(ra):
    """Every place has its Organization, the demo users their HR profile, and the Directorate
    heads and example D-3 rules open renewals by directorate, as in SCCA's demo."""
    from app.models import RaAccessRule
    from app.services.admin import rbac
    from app.services.auth import users as user_service
    from app.services.ra import scope

    result = demo.seed(ALAN["email"])
    places = {
        place.name.removeprefix("DEMO "): place
        for place in db.session.scalars(db.select(RaLocation).where(RaLocation.name.like("DEMO %")))
    }
    for place in places.values():
        for field in ("directorate", "sub_directorate", "org_group", "org_level", "division"):
            assert getattr(place, field), (place.name, field)
    assert places["Menara Sudirman"].directorate == demo.OTAAI
    assert places["Graha Thamrin"].department == "Retail Back Office"
    bogor = places["KCP Bogor Pajajaran"]
    # A branch's directorate, Sub Directorate and Group come from the region directory.
    assert (bogor.directorate, bogor.region, bogor.area) == (
        demo.NETWORK,
        "Network - Jabar & Jateng Region",
        "Network - Jabar & Jateng Region - Jabar Area II",
    )
    assert (bogor.sub_directorate, bogor.org_group) == (bogor.region, bogor.area)
    assert bogor.region_description == "Jabar Area II (Bogor)"

    # The demo users' HR profile, with their supervisor.
    d3 = user_service.get_by_username(demo.email("d3_ot"))
    assert (d3.directorate, d3.org_level, d3.supervisor.email) == (
        demo.OTAAI,
        "D-3",
        demo.email("d2_ot"),
    )
    assert_search_filters_filled("demo.ra.%@example.com")
    # The branch network's users are in Bandung and Bogor, the others at head office.
    cities = {
        key: user_service.get_by_username(demo.email(key)).city
        for key in ("nrsoh", "bm", "bosm", "lic")
    }
    assert cities == {"nrsoh": "Bandung", "bm": "Bogor", "bosm": "Bogor", "lic": "Jakarta"}
    lic = user_service.get_by_username(demo.email("lic"))
    assert lic.employee_id.startswith("DEMO-RA-") and lic.supervisor_id == d3.id
    # The signer keeps their own HR fields (Alan is OPS's D-2).
    assert result["cases"]["signer"] == "HR profile kept (OPS, D-2)"

    # Directorate heads: OTAAI's D-2 picks OTAAI's buildings, CEBB's D-2 CEBB's.
    names = {place.id: name for name, place in places.items()}

    def picks(key, reason="annual_review", kind="head_office"):
        user = user_service.get_by_username(demo.email(key))
        ids = scope.scoped_location_ids(user, rbac.permission_codes(user), kind, reason)
        return {names[i] for i in ids if i in names}

    otaai = {"Menara Sudirman", "Wisma Kuningan", "Gedung Bintaro"}
    cebb = {"Graha Thamrin", "Plaza Senayan", "Tower Kemang", "Menara Cikini"}
    assert picks("d2_ot") == otaai
    assert picks("d2_ce") == cebb
    assert picks("nrsoh", kind="branch") == {
        "KCP Bogor Pajajaran",
        "KC Bandung Asia Afrika",
        "KCP Depok Margonda",
    }
    # The D-3 rule: OTAAI's overdue and due-in-30 buildings, for an Annual review only.
    assert picks("d3_ot") == {"Menara Sudirman"}
    assert picks("d3_ot", reason="structural_change") == set()
    assert db.session.scalars(db.select(RaAccessRule).filter_by(name=demo.D3_RULE)).one()


def test_a_signer_without_hr_fields_becomes_otaais_d2(ra):
    from app.services.auth import users as user_service

    alan = user_service.get_by_username(ALAN["email"])
    alan.directorate = alan.sub_directorate = alan.division = alan.org_level = None
    db.session.commit()
    result = demo.seed(ALAN["email"])
    assert result["cases"]["signer"] == f"HR profile set to {demo.OTAAI} D-2"
    assert (alan.directorate, alan.org_level, alan.org_group) == (
        demo.OTAAI,
        "D-2",
        "Operations Support",
    )


def test_each_place_rates_its_own_hazards_and_has_the_people_sites_evacuates(ra):
    """The Hazards tab reads as the place's own (a mitigation for that hazard, an action plan
    for a High one), and every place has its occupant units, capacity and evacuee allowance for
    the Sites app's Evacuation card."""
    from app.models import RaCrisisEvent

    demo.seed(ALAN["email"], "Demo-Check-2026-x")
    places = {
        row.name.removeprefix(demo.PREFIX): row
        for row in db.session.scalars(db.select(RaLocation).where(RaLocation.name.like("DEMO %")))
    }

    bintaro = places["Gedung Bintaro"].assessments[0]
    rated = {row.hazard.code: row for row in bintaro.ratings if row.mitigation}
    assert set(rated) == set(demo.HAZARDS["Gedung Bintaro"])
    assert rated["H28"].mitigation == demo.MITIGATION["H28"]
    assert rated["H28"].action_plan == demo.ACTION_PLAN["H28"]
    assert rated["H14"].action_plan is None
    assert bintaro.highest_residual_level == "High"
    bogor = places["KCP Bogor Pajajaran"].assessments[0]
    assert bogor.highest_residual_level == "High"
    # The draft in Bandung rates only the first 12 hazards: its own among them.
    bandung = places["KC Bandung Asia Afrika"].assessments[0]
    assert {row.hazard.code for row in bandung.ratings if row.mitigation} == {
        "H01", "H03", "H05", "H07", "H08", "H10",
    }  # fmt: skip

    names = dict(zip(demo.PEOPLE, demo.HAZARDS, strict=True))
    for key, (capacity, allowance, units) in demo.PEOPLE.items():
        place = places[names[key]]
        employees = sum(unit[2] for unit in units)
        assert place.onsite_capacity == capacity and place.evacuee_allowance == allowance
        assert employees == sum(row.employee_count for row in place.occupants) < capacity
        assert allowance is None or allowance <= capacity - employees
    assert sum(row.employee_count for row in places["Menara Sudirman"].occupants) == 750

    # The disasters: a local flood at Sudirman, an earthquake (not a landslide) at Bogor.
    crises = {
        row.location.name: (row.hazard_code, row.radius_m)
        for row in db.session.scalars(db.select(RaCrisisEvent))
    }
    assert crises == {
        "DEMO Menara Sudirman": ("H01", 1000),
        "DEMO KCP Bogor Pajajaran": ("H03", 10000),
    }
