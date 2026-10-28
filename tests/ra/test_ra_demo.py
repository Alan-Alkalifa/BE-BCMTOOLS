"""flask ra seed-demo: ten demo buildings and branches, one per RA use case."""

from datetime import date

import pytest

from app.extensions import db
from app.models import RaLocation
from app.services.ra import demo
from tests.conftest import ALAN, sign_in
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
    assert set(result["cases"]) == {f"D{n:02d}" for n in range(1, 11)}

    # Monitoring (RA): renewals overdue, due in 30 and in 31-90 days.
    renewals = ra.get(f"{MONITORING}/renewals").json["counts"]
    assert renewals == {"overdue": 1, "due_30": 1, "due_90": 1}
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
    assert removed == {"locations": 10, "assessments": 11, "incidents": 2}
    assert not db.session.scalars(
        db.select(RaLocation).where(RaLocation.name.like("DEMO %"))
    ).first()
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
