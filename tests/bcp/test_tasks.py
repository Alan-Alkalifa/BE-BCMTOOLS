"""Task Management and the Home overview, BCP tab: the signer's approval (Waiting for me), the
coordinator's BCP in approval (In approval), its renewal, and for Administrator and BCM
Administrator every BCP in approval with the admin tasks (stuck sign-offs, overdue renewals)."""

from datetime import timedelta

import pytest

from app.extensions import db
from app.models import BcpPlan, BcpSignoff
from app.services.scca.workdays import now_utc
from tests.bcp.test_monitoring import finalise, new_plan
from tests.conftest import ALAN, RINA, make_user, sign_in

TASKS = "/api/tasks"
BCP = {"module": "bcp"}
SIGNER = {"email": "sari.signer@example.co.id", "name": "Sari Signer"}
EKO = {"email": "eko@example.co.id", "name": "Eko Elsewhere"}


@pytest.fixture
def setup(client):
    from app.services.bcp import config as bcp_config

    bcp_config.seed()
    db.session.commit()
    coordinator = sign_in(client, ALAN, roles=("bcm_user",))
    return client, coordinator


def in_approval(plan: BcpPlan, signer_id: int | None, days: int = 0) -> None:
    """The BCP waits on one approval step, for `days` days."""
    plan.status = "in_approval"
    plan.submitted_at = now_utc() - timedelta(days=days)
    plan.pending_step = "rcu_head"
    plan.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rcu_head",
            step_group="approval",
            title="RCU Head",
            signer_mode="chosen",
            user_id=signer_id,
            name="Sari Signer" if signer_id else None,
            status="pending",
            pending_since=now_utc() - timedelta(days=days),
        )
    )
    db.session.commit()


def tab(client, **query) -> dict:
    response = client.get(TASKS, query_string={**BCP, **query})
    assert response.status_code == 200, response.json
    return response.json


def keys(client, **query) -> set[str]:
    return {row["key"] for row in tab(client, **query)["items"]}


def glance(client) -> dict:
    modules = client.get(f"{TASKS}/summary").json["modules"]
    return next(row for row in modules if row["module"] == "bcp")


def test_bcp_is_a_tab_next_to_bia_for_whoever_opens_bcp(setup):
    client, _coordinator = setup
    sign_in(client, ALAN, roles=("bcm_user",))
    modules = [row["module"] for row in client.get(f"{TASKS}/summary").json["modules"]]
    assert modules.index("bcp") == modules.index("bia") + 1
    assert glance(client) == {"module": "bcp", "oversees": False, "mine": 0, "in_approval": 0}
    # Without bcp.access there is no BCP tab.
    sign_in(client, EKO, roles=())
    assert "bcp" not in [row["module"] for row in client.get(f"{TASKS}/summary").json["modules"]]


def test_a_bcp_in_approval_is_the_signers_task_and_bcm_admin_sees_every_one(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    signer = make_user(SIGNER, roles=("viewer",))
    in_approval(plan, signer.id)
    key = f"bcp_signoff-{plan.id}"

    # The coordinator made it: in approval for them, not waiting for them.
    data = tab(client)
    assert data["module"] == "bcp" and data["oversees"] is False
    (task,) = [row for row in data["items"] if row["key"] == key]
    assert (task["type"], task["mine"], task["involved"]) == ("signoff", False, True)
    assert task["title"] == "Trade Operations" and task["detail"] == "RCU Head"
    assert task["url"] == f"/bcp/monitoring/{plan.id}"
    assert (data["counts"]["mine"], data["counts"]["in_approval"]) == (0, 1)
    assert "stuck" not in data["counts"]

    # The signer of the waiting step: waiting for them, opened on BCP Approval.
    sign_in(client, SIGNER, roles=("viewer",))
    (task,) = tab(client, view="mine")["items"]
    assert (task["key"], task["mine"], task["assignee"]) == (key, True, "Sari Signer")
    assert task["url"] == f"/bcp/approval/{plan.id}"
    assert glance(client) == {"module": "bcp", "oversees": False, "mine": 1, "in_approval": 1}

    # Someone outside it sees nothing.
    sign_in(client, EKO, roles=("viewer",))
    assert keys(client) == set()

    # BCM Administrator oversees it: past the escalation it is a stuck sign-off.
    plan.signoffs[0].pending_since = now_utc() - timedelta(days=30)
    db.session.commit()
    sign_in(client, RINA, roles=("bcm_admin",))
    data = tab(client)
    assert data["oversees"] is True
    assert key in keys(client, level="stuck") and key in keys(client, view="approval")
    assert (data["counts"]["stuck"], data["counts"]["in_approval"]) == (1, 1)
    summary = glance(client)
    assert summary["oversees"] is True and summary["stuck"] == 1
    assert summary["overdue_renewals"] == data["counts"]["overdue_renewals"] == 0

    # BCM Management reads every BCP but doesn't oversee their admin tasks.
    sign_in(client, RINA, roles=("bcm_management",))
    data = tab(client)
    assert data["oversees"] is False and "stuck" not in data["counts"]
    assert "stuck" not in glance(client)


def test_a_waiting_step_without_a_user_is_stuck_for_bcm(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    in_approval(plan, None)
    sign_in(client, RINA, roles=("administrator",))
    (task,) = tab(client, level="stuck")["items"]
    assert (task["key"], task["assignee"], task["level"]) == (
        f"bcp_signoff-{plan.id}",
        "No user picked",
        "escalated",
    )


def test_a_final_bcp_due_for_review_is_a_renewal_of_its_coordinator(setup):
    client, coordinator = setup
    plan = new_plan(client, coordinator)
    # Its BIA was final 350 days ago: the BCP is due within 30 days, as the BIA.
    finalise(plan, 350)
    key = f"bcp_renewal-{plan.id}"

    data = tab(client, type="renewal")
    (task,) = data["items"]
    assert (task["key"], task["mine"], task["level"]) == (key, True, "due_30")
    assert task["detail"] == "Renewal not started"
    assert task["url"] == f"/bcp/monitoring/{plan.id}"
    # A renewal waits for nobody's signature: not on the cards everyone sees.
    assert (data["counts"]["mine"], data["counts"]["in_approval"]) == (0, 0)

    # Past its date it is an overdue renewal for BCM Administrator.
    finalise(plan, 400)
    sign_in(client, RINA, roles=("bcm_admin",))
    assert keys(client, type="renewal", level="overdue") == {key}
    assert glance(client)["overdue_renewals"] == 1
