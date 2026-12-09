"""BCP > Manage: the plans, created from a Group's final BIA."""

from app.extensions import db
from app.models import BcpEvent, BcpFunction, BcpPlan, BcpSignoff, BcpWorkaround, Menu, Role


def test_bcp_menu_and_grants(app):
    menus = {m.code: m for m in db.session.scalars(db.select(Menu))}
    assert menus["bcp"].route is None
    assert menus["bcp.manage"].route == "/bcp/manage"
    assert menus["bcp.manage"].parent_id == menus["bcp"].id
    roles = {r.code: {p.code for p in r.permissions} for r in db.session.scalars(db.select(Role))}
    assert {"bcp.access", "bcp.create", "bcp.report.download"} <= roles["bcm_user"]
    assert "bcp.view_all" in roles["bcm_admin"]
    assert "bcp.create" not in roles["bcm_admin"]
    assert roles["viewer"] >= {"bcp.access"}


def test_plan_cascade(app):
    plan = BcpPlan(
        ref_no="BCP-2026-0001",
        name="Trade Operations",
        directorate="Ops",
        sub_directorate="Central",
        org_group="Trade Operations",
    )
    plan.functions.append(BcpFunction(seq=1, name="Kliring", category="Business Critical"))
    plan.workarounds.append(
        BcpWorkaround(
            condition_code="k1_main_site",
            seq=1,
            scenario_code="k1_alternate_site",
            scenario_name="Lokasi alternatif",
            procedure="- Pindah",
            pic="Ketua RTF",
            functions="all",
        )
    )
    plan.events.append(BcpEvent(action="created"))
    plan.signoffs.append(
        BcpSignoff(
            seq=1,
            step_code="rtf_lead",
            step_group="prepared",
            title="Disiapkan oleh: Ketua RTF",
            signer_mode="plan_role",
            required=True,
            status="pending",
        )
    )
    plan.signoff_users = {"rtf_lead": None}
    db.session.add(plan)
    db.session.commit()
    assert plan.status == "draft" and plan.revision == 1 and plan.doc_version == 1
    db.session.delete(plan)
    db.session.commit()
    assert db.session.scalar(db.select(db.func.count(BcpFunction.id))) == 0
    assert db.session.scalar(db.select(db.func.count(BcpWorkaround.id))) == 0
    assert db.session.scalar(db.select(db.func.count(BcpEvent.id))) == 0
    assert db.session.scalar(db.select(db.func.count(BcpSignoff.id))) == 0


# --- Eligible Groups and creating a BCP from the final BIA ------------------------------------

from datetime import date, datetime  # noqa: E402

import pytest  # noqa: E402
from werkzeug.exceptions import Conflict, Forbidden  # noqa: E402

from app.services.bcp import config as bcp_config  # noqa: E402
from app.services.bcp import copy, plans, template  # noqa: E402
from tests.bcp.factories import application, make_final_bia  # noqa: E402
from tests.conftest import ALAN, RINA, make_user  # noqa: E402

OTHER = ("Finance", "Accounting", "Tax")
THIRD = ("Risk", "Operational Risk", "ORM")


@pytest.fixture
def coordinator(app):
    bcp_config.seed()
    db.session.commit()
    return make_user(ALAN, roles=("bcm_user",))


def test_eligible_lists_only_my_groups_with_a_critical_function(coordinator):
    rina = make_user(RINA, roles=("bcm_user",))
    make_final_bia(coordinator, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    make_final_bia(
        coordinator, group=OTHER, ref_no="BIA-2026-0002", functions=(("Pajak", "1 day", ()),)
    )
    make_final_bia(rina, group=THIRD, ref_no="BIA-2026-0003")
    items = plans.eligible(coordinator)
    assert [(i["org_group"], i["functions"], i["critical"]) for i in items] == [
        ("Trade Operations", 2, 1)
    ]


def test_eligible_uses_the_latest_final_bia_per_group(coordinator):
    old = make_final_bia(coordinator, ref_no="BIA-2025-0001", finalised_at=datetime(2025, 11, 1))
    make_final_bia(coordinator, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 1))
    assert [i["bia_ref_no"] for i in plans.eligible(coordinator)] == ["BIA-2026-0002"]
    with pytest.raises(Conflict, match="latest final BIA"):
        plans.create(old.id, coordinator)


def test_create_takes_the_next_number_when_another_create_took_it(coordinator, monkeypatch):
    """Two coordinators creating at once may pick the same reference: the loser retries."""
    year = date.today().year
    taken = BcpPlan(ref_no=f"BCP-{year}-0007", name="Other", status="draft")
    db.session.add(taken)
    db.session.commit()
    picks = iter([f"BCP-{year}-0007"])
    real = plans.next_ref_no
    monkeypatch.setattr(plans, "next_ref_no", lambda on: next(picks, None) or real(on))
    plan = plans.create(make_final_bia(coordinator).id, coordinator)
    assert plan.ref_no == f"BCP-{year}-0008"
    assert db.session.get(BcpPlan, plan.id).functions


def test_create_copies_functions_apps_and_rto(coordinator):
    murex = application("MRX", "Murex", "2-6")
    blank = application("BLK", "Blank RTO", None)
    bia = make_final_bia(
        coordinator,
        functions=(
            ("Kliring", "4 hours", (murex, ("Excel lokal", "8 hrs"))),
            ("Laporan", "4 hours", ()),
            ("Arsip", "1 week", (blank,)),
        ),
    )
    plan = plans.create(bia.id, coordinator)
    assert plan.ref_no == f"BCP-{date.today().year}-0001"
    assert plan.name == "Trade Operations" and plan.bia_ref_no == "BIA-2026-0001"
    assert plan.coordinator_id == coordinator.id and plan.config_version_id is not None
    kliring, laporan, arsip = plan.functions
    assert [a["name"] for a in kliring.apps] == ["Murex", "Excel lokal"]
    assert kliring.apps[0]["rto"] == "2-6" and kliring.apps[0]["is_other"] is False
    assert kliring.apps[1]["rto"] == "8 hrs" and kliring.apps[1]["is_other"] is True
    assert float(kliring.mtd_hours) == 4
    assert copy.rto_over_mtd(kliring) is True
    assert copy.rto_over_mtd(laporan) is None
    assert arsip.apps[0]["rto"] == "6-12 hrs"  # empty in the master: the BIA's text


def test_create_copies_scenario_rows(coordinator):
    plan = plans.create(make_final_bia(coordinator).id, coordinator)
    rows = [w for w in plan.workarounds if w.condition_code == "k3_staff_shortage"]
    assert [(w.scenario_code, w.procedure_code) for w in rows] == [
        ("k3_staff_shortage", "report"),
        ("k3_staff_shortage", "facilitate"),
    ]
    assert all(w.functions == "all" for w in plan.workarounds)
    assert {w.condition_code for w in plan.workarounds} == {
        "k1_main_site",
        "k2_system_network",
        "k3_staff_shortage",
        "k4_pandemic",
        "k5_cyber",
    }
    assert [e.action for e in plan.events] == ["created"]


def test_inactive_conditions_are_not_copied(coordinator):
    version = bcp_config.active_version()
    payload = {**version.payload}
    workaround = {**payload["workaround"]}
    workaround["conditions"] = [
        {**c, "active": c["code"] != "k5_cyber"} for c in workaround["conditions"]
    ]
    version.payload = {**payload, "workaround": workaround}
    db.session.commit()
    plan = plans.create(make_final_bia(coordinator).id, coordinator)
    assert "k5_cyber" not in {w.condition_code for w in plan.workarounds}


def test_create_twice_for_one_group_conflicts(coordinator):
    bia = make_final_bia(coordinator)
    plans.create(bia.id, coordinator)
    with pytest.raises(Conflict, match="This Group already has a BCP."):
        plans.create(bia.id, coordinator)
    assert plans.eligible(coordinator) == []


def test_a_group_with_two_final_bias_still_gets_one_bcp(coordinator):
    # Until BIA allows one BIA per Group, a Group may have two final BIAs: the newer one doesn't
    # open a second BCP.
    first = make_final_bia(coordinator)
    plan = plans.create(first.id, coordinator)
    newer = make_final_bia(coordinator, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    with pytest.raises(Conflict, match=f"already has a BCP: {plan.ref_no} is being written"):
        plans.create(newer.id, coordinator)
    assert plans.eligible(coordinator) == []


def test_a_group_whose_bcp_is_final_renews_it_instead_of_making_another(coordinator):
    plan = plans.create(make_final_bia(coordinator).id, coordinator)
    plan.status = "final"
    db.session.commit()
    newer = make_final_bia(coordinator, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    with pytest.raises(Conflict, match=f"{plan.ref_no} is in force. Renew it instead."):
        plans.create(newer.id, coordinator)
    assert plans.eligible(coordinator) == []


def test_other_system_of_kondisi_2_starts_with_the_bias_applications(coordinator):
    apps = (("SWIFT Gateway", "4 hrs"), ("NA", ""), ("RTGS", "2 hrs"))
    bia = make_final_bia(coordinator, functions=(("Kliring", "4 hours", apps),))
    plan = plans.create(bia.id, coordinator)
    kliring = plan.functions[0]
    assert kliring.fields["k2_system_network"] == {"other_system": "SWIFT Gateway, RTGS"}
    # Core System (A) stays to type, and what the coordinator typed is never replaced.
    kliring.fields = {"k2_system_network": {"other_system": "SWIFT only"}}
    payload = bcp_config.active_version().payload
    assert template.prefill_systems([kliring], payload) is False
    assert kliring.fields["k2_system_network"] == {"other_system": "SWIFT only"}


def test_create_needs_coordinator(coordinator):
    rina = make_user(RINA, roles=("bcm_user",))
    bia = make_final_bia(coordinator)
    with pytest.raises(Forbidden, match="BCM coordinator"):
        plans.create(bia.id, rina)


def test_create_needs_a_critical_function(coordinator):
    bia = make_final_bia(coordinator, functions=(("Laporan", "1 day", ()),))
    with pytest.raises(Conflict, match="no business critical function"):
        plans.create(bia.id, coordinator)


def test_group_with_empty_sub_directorate_has_one_bcp(coordinator):
    bia = make_final_bia(coordinator, group=("Dir", None, "Grp"))
    plan = plans.create(bia.id, coordinator)
    assert (plan.directorate, plan.sub_directorate, plan.org_group) == ("Dir", "", "Grp")
    assert plans.eligible(coordinator) == []
    with pytest.raises(Conflict, match="This Group already has a BCP."):
        plans.create(bia.id, coordinator)
    assert plans.bia_version(plan) == 1  # D61: the first final BIA is version 1
