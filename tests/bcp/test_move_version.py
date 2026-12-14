"""BCP > Manage: moving a draft to the active BCP configuration version (Move to V{n}, D66)."""

import pytest

from app.extensions import db
from app.models import BcpWorkaround
from app.services.bcp import config as bcp_config
from app.services.bcp import move_version, plans, ui_names
from tests.bcp.factories import make_active_config, make_final_bia
from tests.conftest import ALAN, make_user


@pytest.fixture
def user(app):
    bcp_config.seed()
    db.session.commit()
    return make_user(ALAN, roles=("bcm_user",))


@pytest.fixture
def plan(user):
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    return plans.create(bia.id, user)


def _condition(payload, code):
    return next(c for c in payload["workaround"]["conditions"] if c["code"] == code)


def add_condition(payload):
    extra = dict(_condition(payload, "k3_staff_shortage"), code="k6_extra", title="Additional 1")
    extra["columns"] = []
    payload["workaround"]["conditions"].append(extra)
    scenario = {
        "code": "k6_scenario",
        "name": "Skenario tambahan",
        "condition_code": "k6_extra",
        "description": "",
        "active": True,
        "procedures": [
            {
                "code": "p1",
                "name": "Prosedur tambahan",
                "procedure": "- Lakukan",
                "form": "",
                "pic": "Ketua RTF",
                "notes": "",
                "active": True,
            }
        ],
    }
    payload["scenarios"].append(scenario)


def test_new_condition_gets_procedures(plan, user):
    version = make_active_config(add_condition)
    assert move_version.preview(plan)["conditions_added"] == ["Additional 1"]
    moved = move_version.run(plan, plan.revision, version.id, user)
    assert moved.config_version_id == version.id
    rows = [w for w in moved.workarounds if w.condition_code == "k6_extra"]
    assert [(w.seq, w.procedure_code) for w in rows] == [(1, "p1")]
    assert moved.events[-1].action == "moved_version"
    assert moved.events[-1].detail == {"from": "V1", "to": "V2"}


def test_hidden_condition_keeps_rows(plan, user):
    version = make_active_config(lambda p: _condition(p, "k3_staff_shortage").update(active=False))
    before = db.session.scalar(
        db.select(db.func.count(BcpWorkaround.id)).where(
            BcpWorkaround.plan_id == plan.id, BcpWorkaround.condition_code == "k3_staff_shortage"
        )
    )
    assert move_version.preview(plan)["conditions_hidden"] == [
        ui_names.english(_condition(version.payload, "k3_staff_shortage")["title"])
    ]
    moved = move_version.run(plan, plan.revision, version.id, user)
    kept = [w for w in moved.workarounds if w.condition_code == "k3_staff_shortage"]
    assert len(kept) == before > 0
    codes = [c["code"] for c in plans.view(moved, user)["conditions"]]
    assert "k3_staff_shortage" not in codes


def test_existing_condition_rows_untouched_and_counted(plan, user):
    def more_procedures(payload):
        scenario = next(s for s in payload["scenarios"] if s["code"] == "k1_alternate_site")
        scenario["procedures"].append(dict(scenario["procedures"][0], code="extra"))

    version = make_active_config(more_procedures)
    rows = len([w for w in plan.workarounds if w.condition_code == "k1_main_site"])
    preview = move_version.preview(plan)
    title = ui_names.english(_condition(version.payload, "k1_main_site")["title"])
    assert {"condition": title, "count": 1} in (preview["new_standard_procedures"])
    moved = move_version.run(plan, plan.revision, version.id, user)
    assert len([w for w in moved.workarounds if w.condition_code == "k1_main_site"]) == rows


def test_signers_of_removed_steps_are_dropped(plan, user):
    plan.signoff_users = {"rcu_head": user.id, "head_of": user.id}
    db.session.commit()
    version = make_active_config(
        lambda p: p.update(
            approval_steps=[s for s in p["approval_steps"] if s["code"] != "rcu_head"]
        )
    )
    assert move_version.preview(plan)["signers_dropped"] == ["Reviewed by Risk Control Unit Head"]
    moved = move_version.run(plan, plan.revision, version.id, user)
    assert moved.signoff_users == {"head_of": user.id}


def test_move_conflicts(plan, user):
    from werkzeug.exceptions import Conflict

    with pytest.raises(Conflict, match="already uses the active configuration"):
        move_version.run(plan, plan.revision, plan.config_version_id, user)
    make_active_config(add_condition)
    with pytest.raises(Conflict, match="Review the changes again"):
        move_version.run(plan, plan.revision, plan.config_version_id, user)


def test_condition_without_rows_stays_empty(plan, user):
    for row in [w for w in plan.workarounds if w.condition_code == "k3_staff_shortage"]:
        plan.workarounds.remove(row)
    db.session.commit()
    version = make_active_config(add_condition)
    assert move_version.preview(plan)["conditions_added"] == ["Additional 1"]
    moved = move_version.run(plan, plan.revision, version.id, user)
    assert [w for w in moved.workarounds if w.condition_code == "k3_staff_shortage"] == []


def test_signers_dropped_lists_only_picked_steps(plan, user):
    plan.signoff_users = {"rcu_head": None, "head_of": user.id}
    db.session.commit()
    make_active_config(
        lambda p: p.update(
            approval_steps=[
                s for s in p["approval_steps"] if s["code"] not in ("rcu_head", "head_of")
            ]
        )
    )
    assert move_version.preview(plan)["signers_dropped"] == ["Approved by the related Head"]


def test_preview_names_a_condition_that_comes_back(plan, user):
    v2 = make_active_config(lambda p: _condition(p, "k3_staff_shortage").update(active=False))
    moved = move_version.run(plan, plan.revision, v2.id, user)
    make_active_config(lambda p: _condition(p, "k3_staff_shortage").update(active=True))
    preview = move_version.preview(moved)
    title = ui_names.english(_condition(v2.payload, "k3_staff_shortage")["title"])
    assert preview["conditions_returning"] == [title]
    assert title not in preview["conditions_added"]


def test_preview_lists_fixed_signers_that_are_the_coordinator(plan, user):
    def coordinator_signs(payload):
        next(s for s in payload["approval_steps"] if s["code"] == "bcm_head")["user_id"] = user.id

    make_active_config(coordinator_signs)
    blocked = move_version.preview(plan)["signers_blocked"]
    assert blocked == ["Reviewed by Business Continuity Management Head"]
