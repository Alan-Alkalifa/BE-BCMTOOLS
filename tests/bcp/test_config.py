"""BCP configuration: versions, payload parts, four-eyes publication and the template baseline."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.extensions import db
from app.models import Menu, Permission, Role
from app.schemas.bcp.config import STANDARD_TEXT_KEYS, BcpConfigPayload, validate_part
from app.services.bcp import config
from app.services.bcp.defaults import default_payload
from tests.bcp.factories import make_final_bia, sign_fixed_steps
from tests.conftest import ALAN, RINA, sign_in


def test_baseline_follows_template_v23():
    payload = default_payload()
    BcpConfigPayload.model_validate(payload)
    assert [x["code"] for x in payload["lod"]["levels"]] == [
        "black",
        "red",
        "amber",
        "yellow",
        "green",
    ]
    assert [x["code"] for x in payload["lod"]["criteria"]] == [
        "system_downtime",
        "pii_disclosure",
        "financial_loss",
        "system_availability",
        "mdo",
        "health_safety",
        "regulatory",
        "reputation",
        "customer",
    ]
    assert [x["code"] for x in payload["lod"]["activation"]] == [
        "plans",
        "authority",
        "approval",
        "notification",
    ]
    conditions = {c["code"]: c for c in payload["workaround"]["conditions"]}
    assert list(conditions) == [
        "k1_main_site",
        "k2_system_network",
        "k3_staff_shortage",
        "k4_pandemic",
        "k5_cyber",
    ]
    k2 = conditions["k2_system_network"]
    assert [c["code"] for c in k2["columns"]] == ["core_banking", "other_system"]
    assert conditions["k3_staff_shortage"]["columns"] == []
    assert conditions["k1_main_site"]["columns"] == []
    assert conditions["k4_pandemic"]["show_pandemic_levels"] is True
    scenarios = {row["code"]: row for row in payload["scenarios"]}
    assert list(scenarios)[:3] == ["k1_alternate_site", "k1_work_from_home", "k2_bankwide_a_b_down"]
    assert "A↓B↓" in scenarios["k2_bankwide_a_b_down"]["name"]
    assert conditions["k5_cyber"]["scope"] == "all_critical"
    assert [p["code"] for p in payload["workaround"]["pandemic_levels"]] == [
        "normal",
        "siaga_3",
        "siaga_2",
        "siaga_1",
    ]
    assert len(payload["contacts"]["emergency"]) == 15
    assert len(payload["contacts"]["checklist"]) == 14
    assert [n["code"] for n in payload["contacts"]["needs_categories"]] == [
        "furniture",
        "network",
        "applications",
        "documents",
        "stationery",
        "others",
    ]
    assert payload["scope"]["required_categories"] == ["Business Critical"]
    assert payload["scope"]["workaround_categories"] == ["Business Critical"]
    assert [s["code"] for s in payload["approval_steps"]] == [
        "rtf_lead",
        "imt_lead",
        "bcm_head",
        "dw_bcm_head",
        "rcu_head",
        "compliance",
        "orm",
        "legal",
        "aml",
        "head_of",
    ]
    assert [s["group"] for s in payload["approval_steps"]][:2] == ["prepared", "prepared"]
    assert payload["document"] == {
        "review_period_months": 12,
        "test_period_months": 12,
        "template_label": "ver.23_2026",
    }
    assert set(payload["standard_text"]) == set(STANDARD_TEXT_KEYS)
    assert any(g["term"].startswith("Maximum Tolerable Downtime") for g in payload["glossary"])


def test_frozen_seed_equals_defaults():
    frozen = json.loads(
        (Path(__file__).parents[2] / "migrations/data/bcp_config_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert frozen == default_payload()


@pytest.mark.parametrize(
    "text, ok",
    [
        ("Unit {unit_name} wajib", True),
        ("100% {unit_name}", True),
        ("Skenario {lainnya", True),
        ("Halo {foo}", False),
    ],
)
def test_placeholders(text, ok):
    value = {**default_payload()["standard_text"], "tujuan": text}
    if ok:
        validate_part("standard_text", value)
    else:
        with pytest.raises(ValidationError):
            validate_part("standard_text", value)


def _without_lead(value):
    value["imt"] = [r for r in value["imt"] if r["code"] != "lead"]


@pytest.mark.parametrize(
    "part, mutate",
    [
        ("lod", lambda v: v["criteria"][0]["descriptions"].pop("green")),
        ("crisis_teams", _without_lead),
        ("approval_steps", lambda v: v.insert(0, {**v[2], "code": "x"})),
        ("glossary", lambda v: v.append(dict(v[0]))),
        ("scope", lambda v: v.update(required_categories=["Unknown"])),
        ("workaround", lambda v: v["conditions"].append(dict(v["conditions"][0]))),
        ("standard_text", lambda v: v.pop("tujuan")),
    ],
)
def test_invalid_parts_are_rejected(part, mutate):
    value = deepcopy(default_payload()[part])
    mutate(value)
    with pytest.raises(ValidationError):
        validate_part(part, value)


def test_bcp_config_permissions_and_menu(client):
    codes = set(db.session.scalars(db.select(Permission.code)))
    assert {"bcp.config.view", "bcp.config.manage", "bcp.config.publish"} <= codes
    menus = {m.code: m for m in db.session.scalars(db.select(Menu).order_by(Menu.sort_order))}
    assert menus["admin.bcp-config"].route is None
    assert menus["bcp_config.lod"].route == "/admin/bcp-config?tab=lod"
    assert menus["bcp_config.lod"].parent_id == menus["admin.bcp-config"].id
    assert [code for code in menus if code.startswith("bcp_config.")] == [
        f"bcp_config.{tab}"
        for tab in (
            "versions",
            "scope",
            "text",
            "glossary",
            "teams",
            "lod",
            "workaround",
            "contacts",
            "steps",
            "rules",
            "reminders",
            "email-templates",
            "changes",
        )
    ]
    # Reminders and escalation are live rules for whoever runs the approval board (as BIA's).
    assert menus["bcp_config.reminders"].permission.code == "bcp.reminders.manage"


# --- Versions, parts and publication (API) ---------------------------------------------------

BASE = "/api/admin/bcp-config/versions"


@pytest.fixture
def admin(client):
    config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("administrator",))
    return client, user


def draft(client, *, signed=True):
    """A new draft; `signed`: its fixed approval steps already have a user (D71)."""
    response = client.post(BASE)
    assert response.status_code == 201, response.json
    return sign_fixed_steps(client, response.json) if signed else response.json


def save_part(client, version, part, value):
    return client.put(
        f"{BASE}/{version['code']}/parts/{part}",
        json={"revision": version["revision"], "value": value},
    )


def publish(client, version):
    version = sign_fixed_steps(client, version)
    url = f"{BASE}/{version['code']}"
    response = client.post(url + "/request-publish", json={"revision": version["revision"]})
    assert response.status_code == 200, response.json
    requested = response.json
    own = client.post(url + "/publish", json={"revision": requested["revision"]})
    assert own.status_code == 403
    sign_in(client, RINA, roles=("administrator",))
    result = client.post(url + "/publish", json={"revision": requested["revision"]})
    assert result.status_code == 200, result.json
    return result.json


def test_seed_is_idempotent(admin):
    first = config.seed()
    assert config.seed().id == first.id
    assert first.code == "V1" and first.payload == default_payload()


def test_requires_permissions_and_csrf(admin):
    client, _ = admin
    assert client.get(BASE).status_code == 200
    assert client.post(BASE, headers={"X-CSRF-Token": "bad"}).status_code == 403
    sign_in(client, RINA)
    assert client.get(BASE).status_code == 403
    assert client.post(BASE).status_code == 403


def test_single_draft_and_active_is_read_only(admin):
    client, _ = admin
    d = draft(client)
    assert d["code"] == "V2" and d["status"] == "draft"
    assert client.post(BASE).status_code == 409
    listing = client.get(BASE).json
    assert listing["can_start_draft"] is False
    r = client.put(
        f"{BASE}/V1/parts/document",
        json={
            "revision": 1,
            "value": {"review_period_months": 6, "test_period_months": 12, "template_label": "x"},
        },
    )
    assert r.status_code == 409


def test_save_part_round_trip_and_changes(admin):
    client, _ = admin
    d = draft(client)
    glossary = d["payload"]["glossary"]
    glossary[0]["definition"] = "Baru"
    r = save_part(client, d, "glossary", glossary)
    assert r.status_code == 200, r.json
    assert r.json["revision"] == d["revision"] + 1
    assert r.json["payload"]["glossary"][0]["definition"] == "Baru"
    assert any(
        c["path"][:3] == ["glossary", glossary[0]["code"], "definition"] for c in r.json["changes"]
    )


def test_meta_update(admin):
    client, _ = admin
    d = draft(client)
    r = client.patch(
        f"{BASE}/{d['code']}", json={"revision": d["revision"], "name": "Revisi", "notes": "x"}
    )
    assert r.status_code == 200 and r.json["name"] == "Revisi" and r.json["notes"] == "x"


def test_stale_revision_on_another_part_is_rejected(admin):
    client, _ = admin
    d = draft(client)
    assert save_part(client, d, "glossary", d["payload"]["glossary"]).status_code == 200
    stale = save_part(client, d, "contacts", d["payload"]["contacts"])
    assert stale.status_code == 409
    assert "Reload" in stale.json["message"]


def test_unicode_round_trip(admin):
    client, _ = admin
    d = draft(client)
    text_value = "Skenario 1 (A↓B↓) ≤ 4 jam – uji"
    workaround = d["payload"]["workaround"]
    workaround["conditions"][1]["columns"][1]["label"] = text_value
    saved = save_part(client, d, "workaround", workaround).json
    again = client.get(f"{BASE}/{saved['code']}").json
    assert again["payload"]["workaround"]["conditions"][1]["columns"][1]["label"] == text_value


def test_four_eyes_publish(admin):
    client, _ = admin
    published = publish(client, draft(client))
    versions = client.get(BASE).json["items"]
    assert {v["code"]: v["status"] for v in versions} == {"V1": "retired", "V2": "active"}
    assert config.load().code == "V2"
    assert published["can"]["publish"] is False and published["can"]["edit"] is False


def test_edit_withdraws_request_and_discard_needs_withdraw(admin):
    client, _ = admin
    d = draft(client)
    url = f"{BASE}/{d['code']}"
    requested = client.post(url + "/request-publish", json={"revision": d["revision"]}).json
    assert requested["requested_by_id"] is not None
    assert client.delete(url, json={"revision": requested["revision"]}).status_code == 409
    saved = save_part(client, requested, "glossary", requested["payload"]["glossary"]).json
    assert saved["requested_by_id"] is None
    assert client.delete(url, json={"revision": saved["revision"]}).status_code == 204
    assert client.get(url).status_code == 404


def test_withdraw_request(admin):
    client, _ = admin
    d = draft(client)
    url = f"{BASE}/{d['code']}"
    requested = client.post(url + "/request-publish", json={"revision": d["revision"]}).json
    withdrawn = client.post(url + "/withdraw-request", json={"revision": requested["revision"]})
    assert withdrawn.status_code == 200 and withdrawn.json["requested_by_id"] is None


def test_invalid_part_returns_field_errors(admin):
    client, _ = admin
    d = draft(client)
    r = save_part(
        client,
        d,
        "document",
        {"review_period_months": 99, "test_period_months": 12, "template_label": "x"},
    )
    assert r.status_code == 422 and r.json["details"]
    unknown = client.put(f"{BASE}/{d['code']}/parts/unknown", json={"revision": 1, "value": {}})
    assert unknown.status_code == 404


def test_load_falls_back_to_a_version_or_the_baseline(app):
    assert config.load().payload == default_payload()
    row = config.seed()
    db.session.commit()
    assert config.load(row.id).code == "V1"


def test_seed_command_creates_v1_and_keeps_edits(app):
    result = app.test_cli_runner().invoke(args=["bcp", "seed-config"])
    assert result.exit_code == 0, result.output
    assert "Active BCP configuration: V1." in result.output
    row = config.active_version()
    row.payload = {**row.payload, "document": {**row.payload["document"], "template_label": "x"}}
    db.session.commit()
    app.test_cli_runner().invoke(args=["bcp", "seed-config"])
    assert config.active_version().payload["document"]["template_label"] == "x"


# --- Problems: what blocks a publish beyond the schema ----------------------------------------


def test_trigger_category_must_exist_in_bia(admin):
    client, _ = admin
    d = draft(client)
    scope = d["payload"]["scope"]
    scope["chapter_categories"][0]["category"] = "Mission Critical"
    scope["required_categories"] = scope["workaround_categories"] = ["Mission Critical"]
    saved = save_part(client, d, "scope", scope).json
    assert saved["problems"] == [
        "Scope and triggers: Mission Critical is not a BIA category"
        " (Business Critical, Important, Others)."
    ]
    assert saved["can"]["request_publish"] is False
    url = f"{BASE}/{d['code']}/request-publish"
    assert client.post(url, json={"revision": saved["revision"]}).status_code == 422


def test_published_codes_are_locked(admin):
    client, _ = admin
    d = draft(client)
    workaround = d["payload"]["workaround"]
    workaround["conditions"][0]["active"] = False
    workaround["conditions"][1]["columns"][1]["active"] = False
    ok = save_part(client, d, "workaround", workaround).json
    assert ok["problems"] == []
    workaround["conditions"] = [c for c in workaround["conditions"] if c["code"] != "k5_cyber"]
    workaround["conditions"][1]["columns"].pop()
    bad = save_part(client, ok, "workaround", workaround).json
    assert (
        "Workaround conditions: scenario k5_endpoint uses condition k5_cyber, which this version"
        " doesn't have." in bad["problems"]
    )
    assert bad["problems"][:2] == [
        "Workaround conditions: condition k5_cyber was published in V1 and can't be removed."
        " Make it inactive instead.",
        "Workaround conditions: column k2_system_network.other_system was published in V1"
        " and can't be removed. Make it inactive instead.",
    ]
    lod = bad["payload"]["lod"]
    lod["levels"] = [x for x in lod["levels"] if x["code"] != "black"]
    for row in [*lod["criteria"], *lod["activation"]]:
        (row.get("descriptions") or row["by_level"]).pop("black")
    worse = save_part(client, bad, "lod", lod).json
    assert (
        "Level of disruption: level black was published in V1 and can't be removed."
        in worse["problems"]
    )


# --- Final review fixes ------------------------------------------------------------------------


def test_view_names_the_published_codes_only(admin):
    client, _ = admin
    d = draft(client)
    lod = d["payload"]["lod"]
    lod["levels"].append({"code": "purple", "label": "Purple", "color": "neutral"})
    for row in lod["criteria"]:
        row["descriptions"]["purple"] = ""
    for row in lod["activation"]:
        row["by_level"]["purple"] = ""
    saved = save_part(client, d, "lod", lod).json
    assert saved["locked"]["levels"] == ["amber", "black", "green", "red", "yellow"]
    assert "k5_cyber" in saved["locked"]["conditions"]
    assert saved["locked"]["columns"]["k2_system_network"] == ["core_banking", "other_system"]


def test_fixed_signer_needs_a_user_or_a_name_and_position(admin):
    client, _ = admin
    d = draft(client, signed=False)
    steps = d["payload"]["approval_steps"]
    steps[2]["name"] = ""
    assert save_part(client, d, "approval_steps", steps).status_code == 422
    # With a user, the profile gives the printed name.
    steps[2]["user_id"] = client.get("/api/me").json["id"]
    assert save_part(client, d, "approval_steps", steps).status_code == 200


def test_manager_without_publish_permission_cannot_publish(admin):
    client, _ = admin
    d = draft(client)
    url = f"{BASE}/{d['code']}"
    requested = client.post(url + "/request-publish", json={"revision": d["revision"]}).json
    role = Role(code="bcp_editor", name="BCP editor")
    role.permissions = list(
        db.session.scalars(
            db.select(Permission).where(
                Permission.code.in_(("bcp.config.view", "bcp.config.manage"))
            )
        )
    )
    db.session.add(role)
    db.session.commit()
    sign_in(client, RINA, roles=("bcp_editor",))
    view = client.get(url).json
    assert view["can"]["publish"] is False
    published = client.post(url + "/publish", json={"revision": requested["revision"]})
    assert published.status_code == 403


@pytest.mark.parametrize("code", ["procedure", "pic", "form", "activities"])
def test_reserved_column_codes_are_rejected(code):
    value = deepcopy(default_payload()["workaround"])
    value["conditions"][0]["columns"].append(
        {"code": code, "label": "Prosedur", "example": "", "active": True}
    )
    with pytest.raises(ValidationError):
        validate_part("workaround", value)


# --- Fixed signers are users (D71) ------------------------------------------------------------


def test_fixed_signer_needs_a_user_before_publish(admin):
    client, user = admin
    d = draft(client, signed=False)
    fixed = [s for s in d["payload"]["approval_steps"] if s["signer_mode"] == "fixed"]
    assert len(fixed) == 6
    assert (
        "Approval template: pick the user who signs Kaji ulang: Business Continuity Management"
        " Head." in d["problems"]
    )
    assert d["can"]["request_publish"] is False
    signed = sign_fixed_steps(client, d)
    assert not [p for p in signed["problems"] if p.startswith("Approval template")]
    step = next(s for s in signed["payload"]["approval_steps"] if s["code"] == "bcm_head")
    assert step["user_id"] == user.id and step["name"] == "Bernard Budidharma"
    assert signed["signers"][str(user.id)]["display_name"] == "Alan Alkalifa"


def test_fixed_signer_with_a_bcm_role_needs_the_assignment(admin):
    from app.models.bianca.bcm_role import BcmRoleAssignment

    client, user = admin
    d = draft(client)
    steps = deepcopy(d["payload"]["approval_steps"])
    next(s for s in steps if s["code"] == "bcm_head")["bcm_role"] = "bcm_head"
    saved = save_part(client, d, "approval_steps", steps).json
    assert (
        "Approval template: Kaji ulang: Business Continuity Management Head needs a user with an"
        " active BCM HEAD assignment." in saved["problems"]
    )
    db.session.add(BcmRoleAssignment(role="bcm_head", user_id=user.id, is_active=True))
    db.session.commit()
    assert not [p for p in client.get(f"{BASE}/{d['code']}").json["problems"] if "BCM HEAD" in p]


def test_only_a_fixed_step_has_a_set_user(admin):
    client, user = admin
    d = draft(client)
    steps = deepcopy(d["payload"]["approval_steps"])
    next(s for s in steps if s["code"] == "head_of")["user_id"] = user.id
    assert save_part(client, d, "approval_steps", steps).status_code == 422


def test_versions_count_the_bcps_made_on_them(admin):
    client, user = admin
    assert client.get(BASE).json["items"][0]["used_by"] == 0
    bia = make_final_bia(user)
    created = client.post("/api/bcp/plans", json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    v1 = next(item for item in client.get(BASE).json["items"] if item["code"] == "V1")
    assert v1["used_by"] == 1
    assert client.get(f"{BASE}/V1").json["used_by"] == 1
