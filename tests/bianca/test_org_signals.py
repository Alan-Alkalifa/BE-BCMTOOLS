"""Organization structure, 10 Dec 2026: every recorded change sends one signal to the modules
that use the units (D98 Q10; docs/dev-plan/specs/2026-12-10-struktur-organisasi-fase-3.md)."""

import pytest

from app.extensions import db
from app.models import AuditEvent, BiancaAssessment, OrganizationChange
from app.services.bianca import org_signals, organization
from tests.conftest import ALAN, sign_in

API = "/api/masterdata/organization"


def path(directorate="", sub_directorate="", org_group=""):
    return {"directorate": directorate, "sub_directorate": sub_directorate, "org_group": org_group}


def unit_id(*names) -> int:
    row = organization.unit_at((*names, *("",) * (3 - len(names))))
    assert row is not None, names
    return row.id


@pytest.fixture
def admin(client):
    org_signals.reset()
    owner = sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Bank", "Ops", "Net"), ("Bank", "Ops", "Pay")):
        assert client.post(API, json=path(*names)).status_code == 201
    yield client, owner
    org_signals.reset()


def heard() -> list:
    signals: list = []
    org_signals.subscribe("test", lambda signal, change: signals.append(signal))
    return signals


def change(client, previous, current):
    body = {"previous": previous, "current": current, "effective_date": "2026-12-10"}
    response = client.post(f"{API}/changes", json=body)
    assert response.status_code == 201, response.json
    return response


def test_a_renamed_unit_signals_the_same_id_and_the_units_under_it(admin):
    client, _ = admin
    ops, net, pay = (
        unit_id("Bank", "Ops"),
        unit_id("Bank", "Ops", "Net"),
        unit_id("Bank", "Ops", "Pay"),
    )
    signals = heard()
    change(client, path("Bank", "Ops"), path("Bank", "Operations"))
    (signal,) = signals
    assert (signal.kind, signal.level, signal.unit_id) == ("rename", "sub_directorate", ops)
    assert set(signal.unit_ids) == {ops, net, pay}
    assert signal.previous == ("Bank", "Ops", "") and signal.current == ("Bank", "Operations", "")
    assert signal.business_functions_same is None
    assert unit_id("Bank", "Operations") == ops


def test_a_new_and_a_closed_unit_signal_too(admin):
    client, _ = admin
    signals = heard()
    change(client, path(), path("Bank", "Ops", "Tax"))
    change(client, path("Bank", "Ops", "Pay"), path())
    new, closed = signals
    assert (new.kind, new.unit_id) == ("new", unit_id("Bank", "Ops", "Tax"))
    assert (closed.kind, closed.unit_ids) == ("closed", (unit_id("Bank", "Ops", "Pay"),))


def test_the_business_function_check_is_asked_for_renames_and_moves_only(admin):
    client, _ = admin
    asked: list = []

    def same(signal):
        asked.append(signal.kind)
        return True

    org_signals.set_function_check(same)
    signals = heard()
    change(client, path("Bank", "Ops", "Net"), path("Bank", "Ops", "Network"))
    change(client, path("Bank", "Ops", "Pay"), path())
    assert asked == ["rename"]
    assert [signal.business_functions_same for signal in signals] == [True, None]


def test_the_bia_listener_can_be_replaced_and_the_default_still_flags_need_update(admin):
    client, owner = admin
    bias = [
        BiancaAssessment(
            ref_no=f"BIA-2026-00{i}",
            status="draft",
            created_by_id=owner.id,
            **path("Bank", "Ops", name),
        )
        for i, name in ((1, "Net"), (2, "Pay"))
    ]
    db.session.add_all(bias)
    db.session.commit()
    net_id, pay_id = (bia.id for bia in bias)

    change(client, path("Bank", "Ops", "Net"), path("Bank", "Ops", "Network"))
    net_row = db.session.get(BiancaAssessment, net_id)
    assert net_row.status == "draft" and net_row.needs_update is True

    replaced: list = []
    org_signals.subscribe("bia", lambda signal, change: replaced.append(signal.unit_id))
    change(client, path("Bank", "Ops", "Pay"), path("Bank", "Ops", "Payments"))
    pay_row = db.session.get(BiancaAssessment, pay_id)
    assert pay_row.status == "draft" and pay_row.needs_update is False
    assert replaced == [unit_id("Bank", "Ops", "Payments")]


def test_a_failing_listener_rolls_the_change_back(admin):
    client, _ = admin

    def refuse(signal, change):
        raise RuntimeError("listener failed")

    org_signals.subscribe("test", refuse)
    body = {
        "previous": path("Bank", "Ops", "Net"),
        "current": path("Bank", "Ops", "Network"),
        "effective_date": "2026-12-10",
    }
    assert client.post(f"{API}/changes", json=body).status_code == 500
    db.session.rollback()
    assert (
        db.session.scalar(
            db.select(db.func.count())
            .select_from(OrganizationChange)
            .where(OrganizationChange.kind == "rename")
        )
        == 0
    )
    assert organization.unit_at(("Bank", "Ops", "Net")) is not None


def test_the_audit_keeps_the_signal(admin):
    client, _ = admin
    change(client, path("Bank", "Ops", "Net"), path("Bank", "Ops", "Network"))
    events = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "admin.organization.change_recorded")
    ).all()
    (event,) = [row for row in events if row.detail["signal"]["kind"] == "rename"]
    assert event.detail["signal"]["unit_id"] == unit_id("Bank", "Ops", "Network")
    assert event.detail["signal"]["kind"] == "rename"
    assert event.detail["signal"]["effective_date"] == "2026-12-10"
