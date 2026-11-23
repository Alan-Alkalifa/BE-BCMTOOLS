"""Master data > Master MTD: edited live, copied into each BIA configuration version."""

from copy import deepcopy

from app.extensions import db
from app.models import AuditEvent, Permission, Role
from app.models.bianca import constants as c
from tests.bianca.test_config import BASE, GROUP, admin, draft, publish, save  # noqa: F401
from tests.conftest import ALAN, RINA, sign_in

MASTER = "/api/masterdata/mtd"


def _option(value, **extra):
    return {
        "code": value.replace(" ", ""),
        "value": value,
        "label": value,
        "category": None if value in ("NA", "SLA") else "Others",
        "use_it": value not in ("NA", "SLA"),
        "use_non_it": True,
        **extra,
    }


def test_first_read_takes_the_active_configuration(admin):  # noqa: F811
    client, _ = admin
    master = client.get(MASTER)
    assert master.status_code == 200, master.json
    body = master.json
    assert [row["value"] for row in body["suggested"]] == list(c.SUGGESTED_MTD)
    options = {row["value"]: row for row in body["options"]}
    assert list(options) == list(c.DEPENDENCY_MTD)
    assert options["4 hours"]["category"] == c.BF_CATEGORY_BY_MTD["4 hours"]
    assert options["NA"]["use_it"] is False and options["NA"]["use_non_it"] is True
    assert body["active_version"] == "V1" and body["draft_version"] is None
    # A second read does not add the rows again.
    assert len(client.get(MASTER).json["options"]) == len(options)


def test_a_change_reaches_new_bias_with_the_next_published_version(admin):  # noqa: F811
    client, _ = admin
    before = client.post("/api/bianca/assessments", json=GROUP).json
    options = client.get(MASTER).json["options"]
    options.append(_option("5 weeks", label="Five weeks"))
    saved = client.put(MASTER + "/options", json={"items": options})
    assert saved.status_code == 200, saved.json
    assert saved.json["options"][-1]["label"] == "Five weeks"
    assert db.session.scalar(
        db.select(AuditEvent.id).where(AuditEvent.event == "masterdata.mtd.updated")
    )

    # No draft: the published version, and so new BIAs, still offer the old choices.
    assert "5 weeks" not in client.get("/api/bianca/lookups").json["dependency_mtd"]

    # A draft copies the master; edits to the MTD made in the draft are ignored.
    version = draft(client)
    assert "5 weeks" in version["payload"]["dependency_mtd"]
    payload = deepcopy(version["payload"])
    payload["mtd_options"] = [row for row in payload["mtd_options"] if row["value"] != "5 weeks"]
    changed = save(client, version, payload)
    assert changed.status_code == 200, changed.json
    assert "5 weeks" in changed.json["payload"]["dependency_mtd"]

    # A master change while the draft is open shows in the draft at once.
    options[-1]["label"] = "Lima minggu"
    assert client.put(MASTER + "/options", json={"items": options}).status_code == 200
    reread = client.get(f"{BASE}/{version['id']}").json
    assert reread["payload"]["mtd_options"][-1]["label"] == "Lima minggu"
    assert reread["revision"] == changed.json["revision"]

    publish(client, reread)
    sign_in(client, ALAN, roles=("administrator",))
    assert "5 weeks" in client.get("/api/bianca/lookups").json["dependency_mtd"]
    old = client.get("/api/bianca/lookups", query_string={"assessment_id": before["id"]}).json
    assert "5 weeks" not in old["dependency_mtd"]


def test_suggested_mtd_used_by_the_rule_stays_active(admin):  # noqa: F811
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["suggested_mtd_by_period"] = {"Day 2": "1 week"}
    saved = save(client, version, payload)
    assert saved.status_code == 200, saved.json

    suggested = client.get(MASTER).json["suggested"]
    assert client.get(MASTER).json["rule_users"] == {"1 week": saved.json["code"]}
    for row in suggested:
        row["active"] = row["value"] != "1 week"
    refused = client.put(MASTER + "/suggested", json={"items": suggested})
    assert refused.status_code == 422
    assert "Suggested MTD rule" in str(refused.json)

    # Another Suggested MTD may go; a new one may be added with its own label.
    suggested = [row for row in client.get(MASTER).json["suggested"] if row["value"] != "2 days"]
    suggested.append({"value": "6 weeks", "label": "Six weeks", "description": "Long"})
    ok = client.put(MASTER + "/suggested", json={"items": suggested})
    assert ok.status_code == 200, ok.json
    reread = client.get(f"{BASE}/{version['id']}").json
    assert "2 days" not in reread["payload"]["suggested_mtd"]
    assert reread["list_items"]["suggested_mtd"][-1]["label"] == "Six weeks"


def test_master_rules_and_permissions(admin):  # noqa: F811
    client, _ = admin
    options = client.get(MASTER).json["options"]
    for broken, message in [
        ([*options, _option("4 hours", code="FOUR")], "own workbook value"),
        ([*options, _option("5 weeks", code="4HOURS")], "codes must be unique"),
        ([{**_option("NA"), "use_it": True}], "non-IT only"),
        ([_option("2 hours", category=None)], "category"),
        ([_option("SLA")], "at least one active MTD for IT"),
        ([_option("tomorrow")], "positive MTD duration"),
    ]:
        response = client.put(MASTER + "/options", json={"items": broken})
        assert response.status_code == 422 and message in str(response.json), response.json
    duplicate = [{"value": "1 day", "label": "a"}, {"value": "1 day", "label": "b"}]
    assert client.put(MASTER + "/suggested", json={"items": duplicate}).status_code == 422

    sign_in(client, RINA, roles=("bcm_user",))
    assert client.get(MASTER).status_code == 403
    role = Role(code="mtd_reader", name="MTD reader")
    role.permissions = [
        db.session.scalar(db.select(Permission).where(Permission.code == "masterdata.mtd.view"))
    ]
    db.session.add(role)
    db.session.commit()
    sign_in(client, RINA, roles=("mtd_reader",))
    assert client.get(MASTER).status_code == 200
    assert client.put(MASTER + "/options", json={"items": options}).status_code == 403
