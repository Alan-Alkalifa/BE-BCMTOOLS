"""Task Management across every module: my tasks (SCCA approvals, RA sign-offs, renewals),
BCM's view of everything, the reminders and the Home overview."""

from datetime import date

import pytest

from app.extensions import db
from app.models import RaAssessment
from app.services.ra import notifications as ra_notifications
from app.services.scca import notifications as scca_notifications
from tests.conftest import ALAN, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers
from tests.scca.test_scca_approval import as_signer, ready, url

TASKS = "/api/tasks"


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(scca_notifications, "send_mail", lambda *args, **kw: True)
    monkeypatch.setattr(ra_notifications.mail, "send", lambda *args, **kw: True)


def keys(client, **query):
    return {row["key"] for row in client.get(TASKS, query_string=query).json["items"]}


def test_an_scca_approval_is_the_signers_task_and_bcm_sees_every_one(signed_in, quiet):
    draft = ready(signed_in)
    assert signed_in.post(url(draft, "submit")).json["status"] == "in_approval"
    key = f"scca_signoff-{draft['id']}"

    # The signer of the waiting step sees it under My tasks; Alan (BCM user) does not.
    assert key not in keys(signed_in)
    as_signer(signed_in, "system_user_lead")
    mine = signed_in.get(TASKS).json
    task = next(row for row in mine["items"] if row["key"] == key)
    assert (task["module"], task["type"], task["mine"]) == ("scca", "signoff", True)
    assert task["url"] == f"/scca/approval/{draft['id']}"
    assert task["detail"] == "Assessment by System User/ User Lead"
    assert mine["can_see_all"] is False
    # "all" is mine for someone who oversees nothing.
    assert signed_in.get(TASKS, query_string={"scope": "all"}).json["scope"] == "mine"
    assert signed_in.get(f"{TASKS}/summary").json["mine"]["signoff"] == 1

    # BCM sees every SCCA in approval, and can remind the approver.
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    everything = signed_in.get(TASKS, query_string={"scope": "all", "module": "scca"}).json
    task = next(row for row in everything["items"] if row["key"] == key)
    assert task["mine"] is False and task["can_remind"] is True
    assert task["url"] == f"/scca/{draft['id']}"
    reminded = signed_in.post(f"{TASKS}/scca_signoff/{draft['id']}/remind")
    assert reminded.status_code == 200, reminded.json
    assert signed_in.post(f"{TASKS}/scca_signoff/{draft['id']}/remind").status_code == 409
    summary = signed_in.get(f"{TASKS}/summary").json
    assert summary["all"]["in_approval"] >= 1 and "scca" in summary["modules"]


def test_an_ra_sign_off_and_renewal_are_tasks(signed_in, quiet):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    assessment = complete_assessment(signed_in)
    assign(signed_in, assessment, ho_signers())
    assert act(signed_in, assessment, "submit").status_code == 200
    key = f"ra_signoff-{assessment['id']}"

    # Alan signs the first step (prepared by): it is his task, with its Sign-off tab.
    task = next(row for row in signed_in.get(TASKS).json["items"] if row["key"] == key)
    assert (task["module"], task["type"], task["mine"]) == ("ra", "signoff", True)
    assert task["url"] == f"/ra/manage/{assessment['id']}?tab=signoff"
    assert task["can_remind"] is False  # nobody reminds themselves

    # Approved, its renewal is overdue: the task of its LIC (Alan), and on BCM's list.
    row = db.session.get(RaAssessment, assessment["id"])
    row.status, row.current_signoff_role = "approved", None
    row.due_date = date(2026, 1, 31)
    db.session.commit()
    renewal = f"ra_renewal-{row.location_id}"
    sign_in(signed_in, ALAN, roles=["bcm_user"])
    task = next(row for row in signed_in.get(TASKS).json["items"] if row["key"] == renewal)
    assert (task["type"], task["level"], task["mine"]) == ("renewal", "overdue", True)
    assert task["url"] == f"/locations/{row.location_id}"
    assert signed_in.get(f"{TASKS}/summary").json["mine"]["overdue_renewals"] == 1
    assert renewal in keys(signed_in, level="overdue")
    assert renewal not in keys(signed_in, level="stuck")

    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    assert renewal in keys(signed_in, scope="all", type="renewal")
    assert signed_in.get(f"{TASKS}/summary").json["all"]["overdue_renewals"] >= 1


def test_task_management_needs_sign_in(client):
    assert client.get(TASKS).status_code == 401
    assert client.get(f"{TASKS}/summary").status_code == 401
