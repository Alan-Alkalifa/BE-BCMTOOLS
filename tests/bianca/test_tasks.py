"""Task Management, BIA tab: the signer's approval (Waiting for me), the coordinator's BIA in
approval (In approval), and for BCM every BIA in approval with the admin tasks."""

from datetime import timedelta

from app.extensions import db
from app.models import BiancaAssessment, BiancaSignoff
from tests.bianca import test_import as workbook
from tests.bianca.test_approval import BH, GH, HO, submitted
from tests.conftest import ALAN, sign_in

client_a = workbook.client_a
TASKS = "/api/tasks"
BIA = {"module": "bia"}
EKO = {"email": "eko@example.co.id", "name": "Eko Elsewhere"}


def keys(client, **query):
    return {row["key"] for row in client.get(TASKS, query_string={**BIA, **query}).json["items"]}


def test_a_bia_in_approval_is_the_signers_task_and_bcm_sees_every_one(client_a):
    bia = submitted(client_a)
    key = f"bia_signoff-{bia['id']}"

    # Alan (the coordinator) started it: in approval for him, not waiting for him.
    data = client_a.get(TASKS, query_string=BIA).json
    assert "bia" in [tab["module"] for tab in data["tabs"]] and data["module"] == "bia"
    (task,) = [row for row in data["items"] if row["key"] == key]
    assert (task["type"], task["mine"], task["involved"]) == ("signoff", False, True)
    assert task["url"] == f"/bianca/monitoring/{bia['id']}"
    assert (data["counts"]["mine"], data["counts"]["in_approval"]) == (0, 1)
    assert data["oversees"] is False and "stuck" not in data["counts"]

    # The Group Head signs the step now: waiting for her, on Approval.
    sign_in(client_a, GH)
    data = client_a.get(TASKS, query_string={**BIA, "view": "mine"}).json
    (task,) = data["items"]
    assert (task["key"], task["mine"]) == (key, True)
    assert task["url"] == f"/bianca/approval/{bia['id']}"
    glance = next(
        row for row in client_a.get(f"{TASKS}/summary").json["modules"] if row["module"] == "bia"
    )
    assert glance == {"module": "bia", "oversees": False, "mine": 1, "in_approval": 1}

    # A later signer has nothing waiting yet, but follows it: in approval for them.
    sign_in(client_a, HO)
    assert key not in keys(client_a, view="mine")
    assert key in keys(client_a, view="approval")

    # BCM sees it; waiting past the escalation, it is a stuck sign-off.
    step = db.session.scalars(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"], BiancaSignoff.role == "group_head"
        )
    ).one()
    step.pending_since -= timedelta(days=30)
    db.session.commit()
    sign_in(client_a, ALAN, roles=["bcm_admin"])
    data = client_a.get(TASKS, query_string=BIA).json
    assert data["oversees"] is True
    assert key in keys(client_a, level="stuck") and key in keys(client_a, view="approval")
    assert (data["counts"]["stuck"], data["counts"]["in_approval"]) == (1, 1)
    glance = next(
        row for row in client_a.get(f"{TASKS}/summary").json["modules"] if row["module"] == "bia"
    )
    assert glance["oversees"] is True and glance["stuck"] == 1
    assert glance["overdue_renewals"] == data["counts"]["overdue_renewals"]
    assert db.session.get(BiancaAssessment, bia["id"]).status == "in_approval"

    # Administrator also sees Overview Administrator / Admin Task on BIA.
    sign_in(client_a, ALAN, roles=["administrator"])
    admin_data = client_a.get(TASKS, query_string=BIA).json
    assert admin_data["oversees"] is True and admin_data["counts"]["stuck"] == 1
    admin_glance = next(
        row for row in client_a.get(f"{TASKS}/summary").json["modules"] if row["module"] == "bia"
    )
    assert admin_glance["oversees"] is True and admin_glance["stuck"] == 1

    # Roles other than Administrator / BCM Administrator (e.g. BCM Management with bianca.monitor)
    # do NOT see BIA admin tasks on Home or Task Management.
    sign_in(client_a, ALAN, roles=["bcm_management"])
    mgmt_data = client_a.get(TASKS, query_string=BIA).json
    assert mgmt_data["oversees"] is False
    assert "stuck" not in mgmt_data["counts"]
    assert "overdue_renewals" not in mgmt_data["counts"]
    mgmt_glance = next(
        row for row in client_a.get(f"{TASKS}/summary").json["modules"] if row["module"] == "bia"
    )
    assert mgmt_glance["oversees"] is False
    assert "stuck" not in mgmt_glance
    assert "overdue_renewals" not in mgmt_glance


def cards(client) -> tuple[int, int]:
    """Waiting for me and In approval, the same on Home and on the tab."""
    counts = client.get(TASKS, query_string=BIA).json["counts"]
    glance = next(
        row for row in client.get(f"{TASKS}/summary").json["modules"] if row["module"] == "bia"
    )
    assert (glance["mine"], glance["in_approval"]) == (counts["mine"], counts["in_approval"])
    assert (len(keys(client, view="mine")), len(keys(client, view="approval"))) == (
        counts["mine"],
        counts["in_approval"],
    )
    return counts["mine"], counts["in_approval"]


def test_every_bia_signer_sees_it_in_approval_and_only_the_current_one_waiting(client_a):
    bia = submitted(client_a)
    key = f"bia_signoff-{bia['id']}"
    assert cards(client_a) == (0, 1)  # the coordinator who created and submitted it
    sign_in(client_a, BH)  # signs last
    assert cards(client_a) == (0, 1)
    sign_in(client_a, GH)  # signs now
    assert cards(client_a) == (1, 1)
    assert client_a.post(f"/api/bianca/assessments/{bia['id']}/approve").status_code == 200
    assert cards(client_a) == (0, 1)  # already approved
    assert client_a.get(f"/api/bianca/assessments/{bia['id']}").status_code == 200
    sign_in(client_a, EKO)
    assert cards(client_a) == (0, 0)
    sign_in(client_a, EKO, roles=["bcm_admin"])
    assert cards(client_a) == (0, 1)

    # The waiting step without a user is stuck for BCM.
    assert key not in keys(client_a, level="stuck")
    step = db.session.scalars(
        db.select(BiancaSignoff).where(
            BiancaSignoff.assessment_id == bia["id"], BiancaSignoff.role == "head_of"
        )
    ).one()
    step.user_id = None
    db.session.commit()
    assert key in keys(client_a, level="stuck")
