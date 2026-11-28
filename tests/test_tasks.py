"""Task Management: one tab per module by role (SCCA approvals, RA sign-offs, renewals; all of
them for the module's BCM), no reminders, and the Home overview (each module at a glance)."""

from datetime import date

import pytest

from app.extensions import db
from app.models import Menu, RaAssessment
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
    scca = {"module": "scca"}

    # Alan (BCM user) created it: it is in approval for him, not waiting for him.
    started = signed_in.get(TASKS, query_string=scca).json
    task = next(row for row in started["items"] if row["key"] == key)
    assert (task["mine"], task["involved"]) == (False, True)
    assert (started["counts"]["mine"], started["counts"]["in_approval"]) == (0, 1)
    assert "stuck" not in started["counts"]
    assert key not in keys(signed_in, **scca, view="mine")
    assert key in keys(signed_in, **scca, view="approval")
    # The signer of the waiting step sees it as waiting for them.
    as_signer(signed_in, "system_user_lead")
    mine = signed_in.get(TASKS, query_string=scca).json
    task = next(row for row in mine["items"] if row["key"] == key)
    assert (task["module"], task["type"], task["mine"]) == ("scca", "signoff", True)
    assert task["url"] == f"/scca/approval/{draft['id']}"
    assert task["detail"] == "Assessment by System User/ User Lead"
    assert "can_remind" not in task and mine["oversees"] is False
    glance = next(
        row for row in signed_in.get(f"{TASKS}/summary").json["modules"] if row["module"] == "scca"
    )
    assert (glance["mine"], glance["oversees"]) == (1, False)
    # Home and the tab count the same cards; the admin tasks only for the module's BCM.
    assert set(glance) == {"module", "oversees", "mine", "in_approval"}
    assert key in keys(signed_in, **scca, view="mine")

    # BCM sees every SCCA in approval on the tab, and there is nothing to remind from here.
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    everything = signed_in.get(TASKS, query_string=scca).json
    assert everything["oversees"] is True
    task = next(row for row in everything["items"] if row["key"] == key)
    assert task["mine"] is False and task["url"] == f"/scca/{draft['id']}"
    assert signed_in.post(f"{TASKS}/scca_signoff/{draft['id']}/remind").status_code in (404, 405)
    glance = next(
        row for row in signed_in.get(f"{TASKS}/summary").json["modules"] if row["module"] == "scca"
    )
    assert glance["oversees"] is True and glance["in_approval"] >= 1
    assert {"stuck", "overdue_renewals", "due_renewals"} <= set(glance)
    counts = everything["counts"]
    assert {key: counts[key] for key in ("in_approval", "stuck", "overdue_renewals")} == {
        key: glance[key] for key in ("in_approval", "stuck", "overdue_renewals")
    }


def test_tabs_follow_the_roles(signed_in):
    """SCCA, RA HO, RA Branch and BIA for their access; Sites for whoever approves disasters."""
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    tabs = [tab["module"] for tab in signed_in.get(TASKS).json["tabs"]]
    assert tabs == ["scca", "ra", "ra_branch", "bia", "sites"]
    # A module the user can't open falls back to the first tab.
    sign_in(signed_in, ALAN, roles=["bcm_user"])
    data = signed_in.get(TASKS, query_string={"module": "sites"}).json
    assert "sites" not in [tab["module"] for tab in data["tabs"]]
    assert data["module"] == data["tabs"][0]["module"]
    modules = [row["module"] for row in signed_in.get(f"{TASKS}/summary").json["modules"]]
    assert modules == [tab["module"] for tab in data["tabs"]]


def test_hiding_the_sites_menu_takes_sites_out_of_task_management_and_home(signed_in):
    """Administration > Menus: Sites hidden is gone from the Home overview and the tabs too."""
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    summary = signed_in.get(f"{TASKS}/summary").json["modules"]
    assert "sites" in [row["module"] for row in summary]
    menu = db.session.scalars(db.select(Menu).filter_by(code="locations")).one()
    menu.is_active = False
    db.session.commit()
    data = signed_in.get(TASKS, query_string={"module": "sites"}).json
    assert "sites" not in [tab["module"] for tab in data["tabs"]]
    assert data["module"] != "sites"
    summary = signed_in.get(f"{TASKS}/summary").json["modules"]
    assert "sites" not in [row["module"] for row in summary]
    menu.is_active = True
    db.session.commit()
    assert "sites" in [tab["module"] for tab in signed_in.get(TASKS).json["tabs"]]


def test_an_ra_sign_off_and_renewal_are_tasks(signed_in, quiet):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    assessment = complete_assessment(signed_in)
    assign(signed_in, assessment, ho_signers())
    assert act(signed_in, assessment, "submit").status_code == 200
    key = f"ra_signoff-{assessment['id']}"
    ra = {"module": "ra"}

    # Alan signs the first step (prepared by): it is his task, with its Sign-off tab.
    rows = signed_in.get(TASKS, query_string=ra).json["items"]
    task = next(row for row in rows if row["key"] == key)
    assert (task["module"], task["type"], task["mine"]) == ("ra", "signoff", True)
    assert task["url"] == f"/ra/manage/{assessment['id']}?tab=signoff"

    # Approved, its renewal is overdue: the task of its LIC (Alan), and on BCM's list.
    row = db.session.get(RaAssessment, assessment["id"])
    row.status, row.current_signoff_role = "approved", None
    row.due_date = date(2026, 1, 31)
    db.session.commit()
    renewal = f"ra_renewal-{row.location_id}"
    sign_in(signed_in, ALAN, roles=["bcm_user"])
    rows = signed_in.get(TASKS, query_string=ra).json["items"]
    task = next(row for row in rows if row["key"] == renewal)
    assert (task["type"], task["level"], task["mine"]) == ("renewal", "overdue", True)
    assert task["url"] == f"/ra/manage/new?location_id={row.location_id}"
    # Overdue renewals are an admin task: not on a BCM user's overview.
    glance = next(
        row for row in signed_in.get(f"{TASKS}/summary").json["modules"] if row["module"] == "ra"
    )
    assert "overdue_renewals" not in glance
    assert renewal in keys(signed_in, **ra, level="overdue")
    assert renewal not in keys(signed_in, **ra, level="stuck")

    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    assert renewal in keys(signed_in, **ra, type="renewal")
    glance = next(
        row for row in signed_in.get(f"{TASKS}/summary").json["modules"] if row["module"] == "ra"
    )
    assert glance["oversees"] is True and glance["overdue_renewals"] >= 1


def test_task_management_needs_sign_in(client):
    assert client.get(TASKS).status_code == 401
    assert client.get(f"{TASKS}/summary").status_code == 401
