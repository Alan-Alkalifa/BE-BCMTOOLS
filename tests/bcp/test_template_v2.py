"""The draft that brings BCP configuration closer to template ver.23 (Rencana 4b, D68): the
migration adds the template's condition fields, the priority-unit option of Kondisi 5 and the
BCM role of the BCM Head step to a draft made from the active version (or to the draft there is)."""

import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest

from app.extensions import db
from app.models import BcpConfigVersion
from app.schemas.bcp.config import BcpConfigPayload
from app.services.bcp import config
from app.services.bcp.defaults import default_payload

MIGRATION = next(
    (Path(__file__).parents[2] / "migrations" / "versions").glob("*_bcp_template_v23_draft.py")
)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("bcp_template_v23_draft", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _condition(payload, code):
    return next(c for c in payload["workaround"]["conditions"] if c["code"] == code)


def test_template_update_adds_the_template_fields(migration):
    updated = migration.template_update(deepcopy(default_payload()))
    k1 = _condition(updated, "k1_main_site")["columns"]
    assert [(c["code"], c["required_for"]) for c in k1] == [("business_process", "none")]
    k2 = _condition(updated, "k2_system_network")["columns"]
    assert [(c["code"], c.get("required_for", "critical")) for c in k2] == [
        ("core_banking", "critical"),
        ("other_system", "critical"),
        ("scenario_1", "critical"),
        ("scenario_2", "critical"),
        ("scenario_other", "none"),
        ("rto_gap", "rto_over_mtd"),
    ]
    option = _condition(updated, "k5_cyber")["priority_option"]
    assert "B.04.07.P.07" in option["text"]
    head = next(s for s in updated["approval_steps"] if s["code"] == "bcm_head")
    assert head["bcm_role"] == "bcm_head" and head.get("user_id") is None
    BcpConfigPayload.model_validate(updated)


def test_template_update_is_idempotent_and_keeps_edits(migration):
    payload = deepcopy(default_payload())
    _condition(payload, "k2_system_network")["columns"].append(
        {"code": "scenario_1", "label": "Skenario 1 unit", "example": "", "active": False}
    )
    once = migration.template_update(payload)
    twice = migration.template_update(deepcopy(once))
    assert once == twice
    k2 = _condition(once, "k2_system_network")["columns"]
    kept = next(c for c in k2 if c["code"] == "scenario_1")
    assert kept["label"] == "Skenario 1 unit" and kept["active"] is False
    assert [c["code"] for c in k2].count("scenario_1") == 1


def test_apply_creates_a_draft_from_the_active_version(app, migration):
    active = config.seed()
    db.session.commit()
    migration.apply_to(db.session.connection())
    db.session.commit()
    draft = db.session.scalar(db.select(BcpConfigVersion).where(BcpConfigVersion.slot == "draft"))
    assert draft.code == "V2" and draft.based_on_id == active.id and draft.status == "draft"
    assert "scenario_1" in [
        c["code"] for c in _condition(draft.payload, "k2_system_network")["columns"]
    ]
    found = config.problems(draft)
    assert found and all(p.startswith("Approval template: pick the user who signs") for p in found)
    # Again: nothing changes and no second draft is made.
    revision = draft.revision
    migration.apply_to(db.session.connection())
    db.session.commit()
    db.session.refresh(draft)
    assert draft.revision == revision
    assert db.session.scalar(db.select(db.func.count(BcpConfigVersion.id))) == 2


def test_apply_extends_the_draft_there_is_and_withdraws_its_request(app, migration):
    from datetime import datetime

    from tests.conftest import ALAN, make_user

    active = config.seed()
    asker = make_user(ALAN, roles=("administrator",))
    draft = BcpConfigVersion(
        code="V2",
        name="Admin draft",
        status="draft",
        slot="draft",
        revision=3,
        payload=deepcopy(active.payload),
        based_on_id=active.id,
        requested_by_id=asker.id,
        requested_at=datetime(2026, 11, 29, 9, 0),
    )
    db.session.add(draft)
    db.session.commit()
    migration.apply_to(db.session.connection())
    db.session.commit()
    db.session.refresh(draft)
    assert draft.name == "Admin draft" and draft.revision == 4
    assert _condition(draft.payload, "k5_cyber")["priority_option"]
    assert draft.requested_by_id is None and draft.requested_at is None


def test_demo_runs_on_the_template_version(app, migration):
    from app.services.bcp import demo, plans
    from tests.bcp.factories import make_active_config
    from tests.conftest import ALAN, RINA, make_user

    config.seed()
    owner = make_user(ALAN, roles=("bcm_user",))
    head = make_user(RINA, roles=("viewer",))

    def template(payload):
        payload.update(migration.template_update(payload))
        for step in payload["approval_steps"]:
            if step["signer_mode"] == "fixed":
                step["user_id"] = head.id
                step["bcm_role"] = None

    make_active_config(template)
    demo.seed(owner)
    ready = next(
        p
        for p in db.session.scalars(db.select(plans.BcpPlan))
        if p.org_group == "Payment Operations"
    )
    view = plans.view(ready, owner)
    assert not any(view["missing"].values()), view["missing"]
    k2 = next(fn for fn in ready.functions if fn.fields).fields["k2_system_network"]
    assert k2["scenario_1"] == "Proses manual dengan bank koresponden"
