"""`flask bcp seed-monitoring-demo`: every BCP Monitoring status has a Group, removable with
--reset, and it leaves `flask bcp seed-demo`'s data alone."""

import pytest

from app.extensions import db
from app.models import BcpPlan
from app.services.bcp import demo, demo_monitoring, monitoring
from tests.conftest import ALAN, RINA, make_user


@pytest.fixture
def owner(app):
    make_user(RINA, roles=("viewer",))
    return make_user(ALAN, roles=("bcm_user",))


def details() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for row in monitoring.load_rows(monitoring.Filters(permissions=["bcp.view_all"])):
        found.setdefault(row["status_detail"], []).append(row["org_group"])
    return found


def test_every_monitoring_status_has_a_group(owner):
    lines = demo_monitoring.seed(owner)
    assert len(lines) == 18
    found = details()
    assert set(found) == set(monitoring.DETAILS)
    # A cancelled or invalid BCP leaves its Group waiting for a new one.
    assert sorted(found["waiting_submission"]) == [
        "Archive Management",
        "Branch Service Jakarta",
        "Branch Service Medan",
        "Branch Service Surabaya",
        "Trade Services",
    ]
    assert found["need_revision"] == ["Clearing Operations"]
    assert found["in_revision"] == ["Custody Operations"]
    assert found["escalated"] == ["Contact Center"]
    assert sorted(found["waiting_approval"]) == ["Cash Management", "Settlement Operations"]
    assert found["expired"] == ["Treasury Services"]
    assert found["due_90"] == ["Wealth Operations"]
    assert found["due_60"] == ["Fund Transfer Operations"]
    assert found["due_30"] == ["Supply Chain Financing"]
    assert found["overdue"] == ["ATM Operations"]
    rows = monitoring.load_rows(monitoring.Filters(permissions=["bcp.view_all"]))
    assert [r["org_group"] for r in rows if r["needs_sync"]] == ["Trade Services"]
    directorates = {r["directorate"] for r in rows}
    assert len(directorates) == 3


def test_reset_and_the_manage_demo_stay_apart(owner):
    demo.seed(owner)
    manage = db.session.scalar(db.select(db.func.count(BcpPlan.id)))
    demo_monitoring.seed(owner)
    with pytest.raises(ValueError):
        demo_monitoring.seed(owner)
    assert demo_monitoring.reset() == 17
    assert db.session.scalar(db.select(db.func.count(BcpPlan.id))) == manage
    assert demo_monitoring.demo_bias() == []


TESTER = "tester@gmail.com"
BOSS = {"email": "boss@bank.co.id", "name": "BCM Boss"}


def recipients(outbox) -> set[str]:
    return {address.strip() for m in outbox for address in m["To"].split(",")}


def test_reminder_test_writes_to_the_tester_only(owner, outbox):
    from app.services.bcp import reminders

    make_user(BOSS, roles=("bcm_admin",))  # BCM: copied on escalations and overdue notices
    target = demo_monitoring.reminder_target(TESTER)
    lines = demo_monitoring.seed(owner, target)
    assert [line.split(":")[0] for line in lines[-2:]] == [
        "Reminder Test - Approval",
        "Reminder Test - Renewal",
    ]
    result = reminders.run(ignore_window=True)
    assert result.escalated == 0 and result.overdue_notices == 0
    subjects = [m["Subject"] for m in outbox if TESTER in m["To"]]
    assert any(s.startswith("Reminder: BCP waiting for your approval") for s in subjects)
    assert any(
        s.startswith("BCP review due in") and "Reminder Test - Renewal" in s for s in subjects
    )
    # Every BCP in approval waits on the tester; the owner only hears about their own reviews.
    assert recipients(outbox) <= {TESTER, ALAN["email"]}
    rows = {r["org_group"]: r for r in monitoring.load_rows(monitoring.Filters())}
    assert rows["Reminder Test - Approval"]["level"] == "reminder"
    assert rows["Settlement Operations"]["status_detail"] == "waiting_approval"
    assert rows["Contact Center"]["status_detail"] == "escalated"


def test_with_escalation_copies_bcm(owner, outbox):
    from app.services.bcp import reminders

    make_user(BOSS, roles=("bcm_admin",))
    target = demo_monitoring.reminder_target(TESTER)
    lines = demo_monitoring.seed(owner, target, with_escalation=True)
    assert lines[-1].startswith("Reminder Test - Escalation")
    result = reminders.run(ignore_window=True)
    assert result.escalated >= 2 and result.overdue_notices >= 1
    escalation = next(
        m
        for m in outbox
        if "Reminder Test - Escalation" in m["Subject"] and "Escalated" in m["Subject"]
    )
    assert TESTER in escalation["To"] and BOSS["email"] in escalation["To"]


def test_reminder_target_needs_a_real_address(owner):
    with pytest.raises(ValueError):
        demo_monitoring.reminder_target("someone@example.co.id")
    made = demo_monitoring.reminder_target(" Tester@Gmail.com ")
    assert made.email == TESTER and made.is_active
    assert demo_monitoring.reminder_target(TESTER).id == made.id
