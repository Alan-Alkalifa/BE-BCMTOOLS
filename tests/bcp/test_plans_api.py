"""BCP > Manage over HTTP: list, Waiting to start, create, open, save the summary and the
conditions."""

import pytest

from app.extensions import db
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/bcp/plans"


@pytest.fixture
def coordinator(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    return client, user


def created(client, user, **kwargs):
    bia = make_final_bia(
        user,
        functions=(
            ("Kliring", "4 hours", ()),
            ("Laporan", "1 day", ()),
            ("Setelmen", "2 hours", ()),
        ),
        **kwargs,
    )
    response = client.post(BASE, json={"bia_id": bia.id})
    assert response.status_code == 201, response.json
    return response.json


def test_create_and_list(coordinator):
    client, user = coordinator
    bia = make_final_bia(user)
    waiting = client.get("/api/bcp/eligible").json["items"]
    assert [row["bia_id"] for row in waiting] == [bia.id]
    plan = client.post(BASE, json={"bia_id": bia.id}).json
    assert plan["status"] == "draft" and plan["permissions"]["can_edit"] is True
    listing = client.get(BASE).json
    assert listing["total"] == 1 and listing["items"][0]["ref_no"] == plan["ref_no"]
    assert listing["items"][0]["critical"] == 1
    assert listing["items"][0]["next_step"] == "Fill in the BCP"
    assert client.get("/api/bcp/eligible").json["items"] == []


def test_view_shape(coordinator):
    client, user = coordinator
    plan = created(client, user)
    assert plan["group"]["org_group"] == "Trade Operations"
    assert plan["bia"]["ref_no"] == "BIA-2026-0001" and plan["bia"]["version"] == 1
    assert plan["coordinator"]["name"] == "Alan Alkalifa"
    assert [c["code"] for c in plan["conditions"]][:2] == ["k1_main_site", "k2_system_network"]
    k2 = next(c for c in plan["conditions"] if c["code"] == "k2_system_network")
    assert [col["code"] for col in k2["columns"]] == ["core_banking", "other_system"]
    k4 = next(c for c in plan["conditions"] if c["code"] == "k4_pandemic")
    assert k4["show_pandemic_levels"] is True and plan["pandemic_levels"]
    assert [f["critical"] for f in plan["functions"]] == [True, False, True]


def test_access_rules(coordinator):
    client, user = coordinator
    plan = created(client, user)
    url = f"{BASE}/{plan['id']}"
    sign_in(client, RINA, roles=("bcm_user",))
    assert client.get(url).status_code == 403
    assert client.get(f"{BASE}/999").status_code == 404
    sign_in(client, RINA, roles=("bcm_management",))
    viewed = client.get(url).json
    assert viewed["permissions"] == {"can_edit": False, "can_view": True}
    response = client.put(url + "/summary", json={"revision": viewed["revision"], "name": "x"})
    assert response.status_code == 403
    assert client.post(BASE, json={"bia_id": 1}).status_code == 403  # no bcp.create


def test_a_bcm_admin_creates_and_edits_the_bcp_of_a_group_they_do_not_coordinate(client):
    bcp_config.seed()
    db.session.commit()
    bia = make_final_bia(make_user(ALAN, roles=("bcm_user",)))
    sign_in(client, RINA, roles=("bcm_admin",))
    assert [row["bia_id"] for row in client.get("/api/bcp/eligible").json["items"]] == [bia.id]
    response = client.post(BASE, json={"bia_id": bia.id})
    assert response.status_code == 201, response.json
    plan = response.json
    # The BIA's coordinator stays the BCP's coordinator; BCM Admin works beside them.
    assert plan["coordinator"]["name"] == "Alan Alkalifa"
    assert plan["permissions"] == {"can_edit": True, "can_view": True}
    assert plan["can_submit"] is True
    assert [row["id"] for row in client.get(BASE).json["items"]] == [plan["id"]]
    saved = client.put(
        f"{BASE}/{plan['id']}/summary", json={"revision": plan["revision"], "name": "By BCM"}
    )
    assert saved.status_code == 200, saved.json


def test_an_administrator_creates_and_edits_the_bcp_of_a_group_they_do_not_coordinate(client):
    bcp_config.seed()
    db.session.commit()
    bia = make_final_bia(make_user(ALAN, roles=("bcm_user",)))
    sign_in(client, RINA, roles=("administrator",))
    assert [row["bia_id"] for row in client.get("/api/bcp/eligible").json["items"]] == [bia.id]
    response = client.post(BASE, json={"bia_id": bia.id})
    assert response.status_code == 201, response.json
    plan = response.json
    # The BIA's coordinator stays the BCP's coordinator; the Administrator only acts for them.
    assert plan["coordinator"]["name"] == "Alan Alkalifa"
    assert plan["permissions"] == {"can_edit": True, "can_view": True}
    assert [row["id"] for row in client.get(BASE).json["items"]] == [plan["id"]]
    saved = client.put(
        f"{BASE}/{plan['id']}/summary", json={"revision": plan["revision"], "name": "By admin"}
    )
    assert saved.status_code == 200, saved.json


def test_a_bcm_user_still_cannot_create_the_bcp_of_a_group_they_do_not_coordinate(client):
    bcp_config.seed()
    db.session.commit()
    bia = make_final_bia(make_user(ALAN, roles=("bcm_user",)))
    sign_in(client, RINA, roles=("bcm_user",))
    assert client.get("/api/bcp/eligible").json["items"] == []
    assert client.post(BASE, json={"bia_id": bia.id}).status_code == 403
    assert client.get(BASE).json["items"] == []


def test_save_summary_and_revision(coordinator):
    client, user = coordinator
    plan = created(client, user)
    url = f"{BASE}/{plan['id']}/summary"
    saved = client.put(url, json={"revision": plan["revision"], "name": "BCP Trade Ops"})
    assert saved.status_code == 200 and saved.json["name"] == "BCP Trade Ops"
    assert saved.json["revision"] == plan["revision"] + 1
    stale = client.put(url, json={"revision": plan["revision"], "name": "Lain"})
    assert stale.status_code == 409 and "Reload" in stale.json["message"]


def _rows(condition):
    return [
        {
            "id": row["id"],
            "scenario_code": row["scenario_code"],
            "scenario_name": row["scenario_name"],
            "procedure": row["procedure"],
            "form": row["form"],
            "pic": row["pic"],
            "functions": row["functions"],
        }
        for row in condition["rows"]
    ]


def test_save_condition_rows(coordinator):
    client, user = coordinator
    plan = created(client, user)
    k3 = next(c for c in plan["conditions"] if c["code"] == "k3_staff_shortage")
    rows = _rows(k3)
    rows[0]["procedure"] = "- Laporkan ke IMT dalam 1 jam"
    critical = [f["id"] for f in plan["functions"] if f["critical"]]
    rows.append(
        {
            "id": None,
            "scenario_code": None,
            "scenario_name": "Cuti massal",
            "procedure": "- Atur jadwal piket",
            "form": "",
            "pic": "Ketua RTF",
            "functions": critical[:1],
        }
    )
    del rows[1]
    url = f"{BASE}/{plan['id']}/conditions/k3_staff_shortage"
    saved = client.put(url, json={"revision": plan["revision"], "rows": rows})
    assert saved.status_code == 200, saved.json
    k3 = next(c for c in saved.json["conditions"] if c["code"] == "k3_staff_shortage")
    assert [r["scenario_name"] for r in k3["rows"]] == ["Kekurangan karyawan", "Cuti massal"]
    assert k3["rows"][0]["procedure"] == "- Laporkan ke IMT dalam 1 jam"
    assert k3["rows"][0]["procedure_code"] == "report"
    assert k3["rows"][1]["procedure_code"] is None
    assert k3["rows"][1]["functions"] == critical[:1]


def test_condition_fields_follow_active_columns(coordinator):
    client, user = coordinator
    plan = created(client, user)
    k2 = next(c for c in plan["conditions"] if c["code"] == "k2_system_network")
    url = f"{BASE}/{plan['id']}/conditions/k2_system_network"
    kliring = plan["functions"][0]["id"]
    bad = client.put(
        url,
        json={
            "revision": plan["revision"],
            "rows": _rows(k2),
            "fields": [{"function_id": kliring, "values": {"procedure": "x"}}],
        },
    )
    assert bad.status_code == 422
    good = client.put(
        url,
        json={
            "revision": plan["revision"],
            "rows": _rows(k2),
            "fields": [{"function_id": kliring, "values": {"core_banking": "SIBS-ETP"}}],
        },
    )
    assert good.status_code == 200, good.json
    assert good.json["functions"][0]["fields"] == {
        "k2_system_network": {"core_banking": "SIBS-ETP"}
    }


def test_condition_rows_with_unknown_functions_are_kept(coordinator):
    client, user = coordinator
    plan = created(client, user)
    k1 = next(c for c in plan["conditions"] if c["code"] == "k1_main_site")
    rows = _rows(k1)
    non_critical = plan["functions"][1]["id"]
    rows[0]["functions"] = [non_critical]
    url = f"{BASE}/{plan['id']}/conditions/k1_main_site"
    assert client.put(url, json={"revision": plan["revision"], "rows": rows}).status_code == 422
    critical = plan["functions"][2]["id"]
    rows[0]["functions"] = [critical]
    saved = client.put(url, json={"revision": plan["revision"], "rows": rows}).json
    from app.models import BcpFunction

    db.session.get(BcpFunction, critical).in_bia = False
    db.session.commit()
    again = client.get(f"{BASE}/{plan['id']}").json
    k1 = next(c for c in again["conditions"] if c["code"] == "k1_main_site")
    assert k1["rows"][0]["functions"] == [critical]
    assert saved["revision"] == again["revision"]


def test_unknown_or_inactive_condition_is_404(coordinator):
    client, user = coordinator
    plan = created(client, user)
    url = f"{BASE}/{plan['id']}/conditions/k9_flood"
    assert client.put(url, json={"revision": plan["revision"], "rows": []}).status_code == 404


def test_list_sort_and_filter(coordinator):
    client, user = coordinator
    rina = make_user(RINA, roles=("bcm_user",))
    created(client, user)
    created(client, user, group=("Finance", "Accounting", "Accounting Ops"), ref_no="BIA-2026-0009")
    make_final_bia(rina, group=("Risk", "ORM", "ORM Group"), ref_no="BIA-2026-0010")
    names = [row["org_group"] for row in client.get(f"{BASE}?sort=org_group&dir=asc").json["items"]]
    assert names == ["Accounting Ops", "Trade Operations"]
    found = client.get(f"{BASE}?q=Accounting").json["items"]
    assert [row["org_group"] for row in found] == ["Accounting Ops"]


def test_condition_row_functions_need_one_function(coordinator):
    client, user = coordinator
    plan = created(client, user)
    k3 = next(c for c in plan["conditions"] if c["code"] == "k3_staff_shortage")
    rows = _rows(k3)
    url = f"{BASE}/{plan['id']}/conditions/k3_staff_shortage"
    rows[0]["functions"] = []
    empty = client.put(url, json={"revision": plan["revision"], "rows": rows})
    assert empty.status_code == 422, empty.json
    critical = [f["id"] for f in plan["functions"] if f["critical"]]
    rows[0]["functions"] = [critical[0], critical[0]]
    saved = client.put(url, json={"revision": plan["revision"], "rows": rows})
    assert saved.status_code == 200, saved.json
    k3 = next(c for c in saved.json["conditions"] if c["code"] == "k3_staff_shortage")
    assert k3["rows"][0]["functions"] == [critical[0]]


def test_procedure_code_is_kept_once(coordinator):
    client, user = coordinator
    plan = created(client, user)
    k3 = next(c for c in plan["conditions"] if c["code"] == "k3_staff_shortage")
    rows = _rows(k3)
    rows.append(dict(rows[0]))
    url = f"{BASE}/{plan['id']}/conditions/k3_staff_shortage"
    saved = client.put(url, json={"revision": plan["revision"], "rows": rows})
    assert saved.status_code == 200, saved.json
    k3 = next(c for c in saved.json["conditions"] if c["code"] == "k3_staff_shortage")
    assert [r["procedure_code"] for r in k3["rows"]] == ["report", "facilitate", None]


def test_fields_of_inactive_columns_are_kept(coordinator):
    client, user = coordinator
    plan = created(client, user)
    fn = next(f for f in plan["functions"] if f["critical"])
    url = f"{BASE}/{plan['id']}/conditions/k2_system_network"
    k2 = next(c for c in plan["conditions"] if c["code"] == "k2_system_network")
    first, second = (c["code"] for c in k2["columns"])
    body = {
        "revision": plan["revision"],
        "rows": _rows(k2),
        "fields": [{"function_id": fn["id"], "values": {first: "A", second: "B"}}],
    }
    plan = client.put(url, json=body).json
    version = bcp_config.active_version()
    payload = {**version.payload}
    workaround = {**payload["workaround"]}
    workaround["conditions"] = [
        {
            **c,
            "columns": [{**col, "active": col["code"] != second} for col in c["columns"]],
        }
        for c in workaround["conditions"]
    ]
    version.payload = {**payload, "workaround": workaround}
    db.session.commit()
    body = {
        "revision": plan["revision"],
        "rows": _rows(k2),
        "fields": [{"function_id": fn["id"], "values": {first: "A2"}}],
    }
    assert client.put(url, json=body).status_code == 200
    from app.models import BcpFunction

    assert db.session.get(BcpFunction, fn["id"]).fields["k2_system_network"] == {
        first: "A2",
        second: "B",
    }


def test_list_marks_and_filters_needs_sync(coordinator):
    from datetime import datetime

    client, user = coordinator
    first = created(client, user)
    created(
        client,
        user,
        group=(
            "Operations, Technology, Analytics & AI",
            "Central Operations",
            "Treasury Operations",
        ),
        ref_no="BIA-2026-0005",
    )
    make_final_bia(user, ref_no="BIA-2026-0009", finalised_at=datetime(2026, 11, 28))
    rows = {row["id"]: row for row in client.get(BASE).json["items"]}
    assert rows[first["id"]]["needs_sync"] is True
    assert rows[first["id"]]["next_step"] == "Review and sync"
    assert [row["needs_sync"] for row in rows.values()].count(False) == 1
    needed = client.get(BASE, query_string={"sync": "needed"}).json
    assert needed["total"] == 1 and needed["items"][0]["id"] == first["id"]
    plan = client.get(f"{BASE}/{first['id']}").json
    assert plan["sync"]["reasons"] == ["newer_bia"]
    assert plan["config"]["can_move"] is False


def test_list_has_the_inquiry_columns(coordinator):
    client, user = coordinator
    first = created(client, user)
    row = client.get(BASE).json["items"][0]
    assert row["bia_version"] == 1 and row["doc_version"] == 1
    assert row["sub_directorate"] == "Central Operations"
    assert row["submitted_by"] is None and row["submitted_at"] is None
    assert (
        client.get(BASE, query_string={"sub_directorate": "Central Operations"}).json["total"] == 1
    )
    assert client.get(BASE, query_string={"sub_directorate": "Elsewhere"}).json["total"] == 0
    assert first["bia"]["version"] == 1


def test_export_to_excel(coordinator):
    from io import BytesIO

    from openpyxl import load_workbook

    client, user = coordinator
    created(client, user)
    response = client.get(f"{BASE}/export.xlsx", query_string={"q": "Trade"})
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].startswith("attachment; filename=BCP-manage-")
    sheet = load_workbook(BytesIO(response.data)).active
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert values[0][0] == "BCP Manage"
    assert "q: Trade" in values[1][0]
    header = values[4]
    assert header[:3] == ["Current BCP ref. no.", "BCP name", "Group"]
    assert "BIA version" in header and "Submitted by" in header
    assert len(values) == 6 and values[5][0].startswith("BCP-")


def _returned(plan_id: int, note: str) -> None:
    """An approver returned the BCP for changes two hours ago (as approval.reject leaves it)."""
    from datetime import timedelta

    from app.models import BcpEvent, BcpPlan, BcpSignoff
    from app.services.scca.workdays import now_utc

    at = now_utc() - timedelta(hours=2)
    row = db.session.get(BcpPlan, plan_id)
    row.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="head_of",
            step_group="approval",
            title="Approval by: Head of terkait",
            signer_mode="chosen",
            name="Rina Head",
            status="rejected",
            decided_at=at,
            note=note,
        )
    )
    row.events.append(BcpEvent(action="rejected", created_at=at, detail={"note": note}))
    db.session.commit()


def test_a_returned_draft_says_who_returned_it_and_why_until_it_is_resubmitted(coordinator):
    client, user = coordinator
    plan = created(client, user)
    _returned(plan["id"], "Lengkapi Kondisi 2")

    row = client.get(BASE).json["items"][0]
    assert row["status"] == "draft" and row["revision_state"] == "need_revision"
    assert row["next_step"] == "Revise as the approver asked"
    detail = client.get(f"{BASE}/{plan['id']}").json
    assert detail["in_revision"] is True and detail["revision_state"] == "need_revision"
    assert detail["last_rejection"]["by"] == "Rina Head"
    assert detail["last_rejection"]["note"] == "Lengkapi Kondisi 2"

    # Once the coordinator changes it, it is In revision, as BCP Monitoring says.
    saved = client.put(
        f"{BASE}/{plan['id']}/summary", json={"revision": detail["revision"], "name": "BCP Trade"}
    )
    assert saved.status_code == 200 and saved.json["revision_state"] == "in_revision"
    row = client.get(BASE).json["items"][0]
    assert row["revision_state"] == "in_revision"
    assert row["next_step"] == "Finish the revision and resubmit"


def test_a_draft_never_returned_has_no_revision_state(coordinator):
    client, user = coordinator
    plan = created(client, user)
    row = client.get(BASE).json["items"][0]
    assert row["revision_state"] is None and row["next_step"] == "Fill in the BCP"
    assert client.get(f"{BASE}/{plan['id']}").json["revision_state"] is None


def test_export_shows_the_revision_state(coordinator):
    from io import BytesIO

    from openpyxl import load_workbook

    client, user = coordinator
    plan = created(client, user)
    _returned(plan["id"], "Lengkapi Kondisi 2")
    sheet = load_workbook(BytesIO(client.get(f"{BASE}/export.xlsx").data)).active
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    header = values[4]
    assert values[5][header.index("Revision")] == "Need revision"
