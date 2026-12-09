"""BCP > Manage: the renewal (pengkinian) of a final BCP as a new draft (decision 7 Dec 2026)."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import AuditEvent, BcpAttachment, BcpPlan
from app.services.bcp import attachments, renewal
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, sign_in

BASE = "/api/bcp/plans"


def _final(client, user) -> dict:
    """A BCP made from a final BIA and then finalised, as the approval module leaves it."""
    bia = make_final_bia(user, functions=(("Kliring", "4 hours", ()), ("Laporan", "1 day", ())))
    response = client.post(BASE, json={"bia_id": bia.id})
    assert response.status_code == 201, response.json
    plan = db.session.get(BcpPlan, response.json["id"])
    kliring = next(fn for fn in plan.functions if fn.name == "Kliring")
    plan.workarounds[0].functions = [kliring.id]
    for purpose in (attachments.APPENDIX, attachments.ON_BEHALF_EVIDENCE):
        plan.attachments.append(
            BcpAttachment(
                purpose=purpose,
                filename=f"{purpose}.pdf",
                content_type="application/pdf",
                size=4,
                sha256="0" * 64,
                data=b"%PDF",
            )
        )
    plan.status, plan.finalised_at = "final", datetime(2026, 11, 30, 3)
    db.session.commit()
    return client.get(f"{BASE}/{plan.id}").json


def _renew(client, plan: dict):
    return client.post(f"{BASE}/{plan['id']}/renew", json={"revision": plan["revision"]})


@pytest.fixture
def final(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    return client, user, _final(client, user)


def test_renewal_makes_the_next_version_as_a_new_draft_with_a_copy_of_the_final_one(final):
    client, _user, old = final
    assert old["can_renew"] is True and old["renewal_refusal"] is None
    response = _renew(client, old)
    assert response.status_code == 201, response.json
    new = response.json
    assert new["ref_no"] != old["ref_no"] and new["status"] == "draft"
    assert new["doc_version"] == 2 and new["renewal_of"]["ref_no"] == old["ref_no"]
    assert new["permissions"]["can_edit"] is True and new["can_discard"] is True
    assert [fn["name"] for fn in new["functions"]] == [fn["name"] for fn in old["functions"]]
    assert {fn["id"] for fn in new["functions"]}.isdisjoint(fn["id"] for fn in old["functions"])
    # A procedure row for some functions points at the copied functions, not the final one's.
    kliring = next(fn["id"] for fn in new["functions"] if fn["name"] == "Kliring")
    rows = [row for c in new["conditions"] for row in c["rows"]]
    assert [kliring] in [row["functions"] for row in rows]
    assert len(rows) == sum(len(c["rows"]) for c in old["conditions"])
    # The history keeps the earlier versions and starts this one; the proposal starts empty.
    labels = [h["version_label"] for h in new["history"]]
    assert labels == ["1.0", "2.0"]
    assert old["ref_no"] in new["history"][-1]["changed_sections"]
    assert new["proposal"] == {"rational": "", "changes": []}
    # The appendix comes along; an approval's on-behalf evidence does not.
    plan = db.session.get(BcpPlan, new["id"])
    assert [a.purpose for a in plan.attachments] == [attachments.APPENDIX]
    assert (
        db.session.scalar(db.select(AuditEvent).where(AuditEvent.event == "bcp.renewal_started"))
        is not None
    )


def test_the_final_bcp_stays_in_force_and_says_it_is_being_renewed(final):
    client, _user, old = final
    new = _renew(client, old).json
    again = client.get(f"{BASE}/{old['id']}").json
    assert again["status"] == "final" and again["renewal"]["ref_no"] == new["ref_no"]
    assert again["can_renew"] is False
    assert again["renewal_refusal"] == f"{new['ref_no']} is already being written for this Group."
    items = {row["id"]: row for row in client.get(BASE).json["items"]}
    assert items[old["id"]]["next_step"] == f"Being renewed in {new['ref_no']}"
    assert items[old["id"]]["can_renew"] is False
    assert items[new["id"]]["renewal_of"]["ref_no"] == old["ref_no"]
    assert items[new["id"]]["can_discard"] is True


def test_only_one_renewal_runs_per_group(final):
    client, _user, old = final
    assert _renew(client, old).status_code == 201
    again = client.get(f"{BASE}/{old['id']}").json
    assert _renew(client, again).status_code == 409


def test_a_bcp_that_is_not_final_is_not_renewed(final):
    client, _user, old = final
    new = _renew(client, old).json
    response = _renew(client, new)
    assert response.status_code == 409
    assert response.json["message"] == "Only a final BCP is renewed."


def test_a_stale_revision_is_refused(final):
    client, _user, old = final
    response = client.post(f"{BASE}/{old['id']}/renew", json={"revision": old["revision"] + 5})
    assert response.status_code == 409


def test_a_renewal_draft_can_be_discarded_and_the_final_one_renewed_again(final):
    client, _user, old = final
    new = _renew(client, old).json
    response = client.post(f"{BASE}/{new['id']}/discard", json={"revision": new["revision"]})
    assert response.status_code == 200, response.json
    assert response.json["status"] == "cancelled"
    again = client.get(f"{BASE}/{old['id']}").json
    assert again["status"] == "final" and again["renewal"] is None and again["can_renew"] is True
    assert new["id"] not in [row["id"] for row in client.get(BASE).json["items"]]
    assert _renew(client, again).status_code == 201


def test_a_first_bcp_is_not_discarded(final):
    client, user, _old = final
    first = make_final_bia(user, group=("Dir", "Sub", "Other group"), ref_no="BIA-2026-0009")
    draft = client.post(BASE, json={"bia_id": first.id}).json
    response = client.post(f"{BASE}/{draft['id']}/discard", json={"revision": draft["revision"]})
    assert response.status_code == 409
    assert draft["can_discard"] is False


def test_someone_who_does_not_coordinate_the_group_cannot_renew_or_discard(final):
    client, _user, old = final
    sign_in(client, RINA, roles=("bcm_management",))
    assert client.get(f"{BASE}/{old['id']}").json["can_renew"] is False
    assert _renew(client, old).status_code == 403  # no bcp.create
    sign_in(client, RINA, roles=("bcm_user",))
    assert _renew(client, old).status_code == 403  # can't open another Group's BCP
    # A coordinator of another Group who may open it (a signer) still may not renew it.
    plan = db.session.get(BcpPlan, old["id"])
    rina = sign_in(client, RINA, roles=("bcm_user",))
    plan.created_by_id = rina.id
    db.session.commit()
    response = _renew(client, old)
    assert response.status_code == 403
    assert response.json["message"] == renewal.RIGHTS


@pytest.mark.parametrize("role", ["bcm_admin", "administrator"])
def test_bcm_admin_and_administrator_renew_any_group(client, role):
    bcp_config.seed()
    db.session.commit()
    alan = sign_in(client, ALAN, roles=("bcm_user",))
    old = _final(client, alan)
    sign_in(client, RINA, roles=(role,))
    response = _renew(client, old)
    assert response.status_code == 201, response.json
    # The Group's coordinator stays the renewal's coordinator.
    assert response.json["coordinator"]["name"] == "Alan Alkalifa"
    discard = client.post(
        f"{BASE}/{response.json['id']}/discard", json={"revision": response.json["revision"]}
    )
    assert discard.status_code == 200, discard.json


def test_renewal_is_refused_when_the_latest_final_bia_has_no_critical_function(final):
    client, user, old = final
    make_final_bia(
        user,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 12, 1, 9),
        functions=(("Laporan", "1 day", ()),),
    )
    again = client.get(f"{BASE}/{old['id']}").json
    assert again["can_renew"] is False
    response = _renew(client, again)
    assert response.status_code == 409
    assert response.json["message"] == (
        "The Group's latest final BIA has no business critical function."
    )


def test_a_sync_of_a_renewal_numbers_its_history_within_the_new_version(final):
    client, user, old = final
    new = _renew(client, old).json
    bia = make_final_bia(
        user,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 12, 1, 9),
        functions=(("Kliring", "2 hours", ()),),
    )
    response = client.post(
        f"{BASE}/{new['id']}/sync", json={"revision": new["revision"], "bia_id": bia.id}
    )
    assert response.status_code == 200, response.json
    assert [h["version_label"] for h in response.json["history"]] == ["1.0", "2.0", "2.1"]


def test_supersede_previous_ends_the_bcp_a_final_renewal_replaces(final):
    client, _user, old = final
    new = _renew(client, old).json
    plan = db.session.get(BcpPlan, new["id"])
    plan.status = "final"
    previous = renewal.supersede_previous(plan)
    db.session.commit()
    assert previous is not None and previous.id == old["id"]
    assert db.session.get(BcpPlan, old["id"]).status == "superseded"
    # A BCP that renews nothing has nothing to supersede.
    assert renewal.supersede_previous(db.session.get(BcpPlan, old["id"])) is None
