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
    for row in monitoring.load_rows(monitoring.Filters(permissions=["bcp.monitor"])):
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
    rows = monitoring.load_rows(monitoring.Filters(permissions=["bcp.monitor"]))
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
