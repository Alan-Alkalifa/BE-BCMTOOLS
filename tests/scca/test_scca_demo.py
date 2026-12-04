"""flask scca seed-demo: demo applications and SCCAs for every case."""

import pytest

from app.extensions import db
from app.models import (
    Application,
    SccaAccessRule,
    SccaAssessment,
    SccaAssessmentWindow,
    SccaWindowException,
    User,
)
from app.services.scca import config as scca_config
from app.services.scca import demo
from app.services.scca.formula import active_version
from app.services.scca.workdays import now_utc
from tests.conftest import ALAN, assert_search_filters_filled, sign_in


def demo_user(key: str) -> dict:
    return {"email": f"demo.{key}@example.com", "name": key}


def test_seed_makes_every_case_and_reset_removes_it(signed_in, app):
    result = demo.seed(ALAN["email"], "Demo-Check-2026-x")
    assert result["applications"] == 20
    assert result["sccas"]["M2"] == "SCCA-2026-0009"  # CBS's early annual review
    assert result["signer_profile"].endswith("D-2")
    assert {f"F{n}" for n in range(1, 7)} | {"A1", "A2", "A3", "A4", "M1", "M2", "M3"} | {
        "G1", "G2", "KYC", "PL", "SAV", "CC", "MRT"
    } <= set(result["sccas"])  # fmt: skip
    alan = db.session.scalars(db.select(User).filter_by(email=ALAN["email"])).one()
    assert (alan.directorate, alan.org_level) == (demo.OTAAI, "D-2")
    assert alan.supervisor.email == "demo.d1_ot@example.com"
    staff = db.session.scalars(db.select(User).filter_by(email="demo.assessor@example.com")).one()
    assert staff.supervisor.supervisor.org_level == "D-1"  # staff → D-2 → D-1

    sign_in(signed_in, ALAN)
    inbox = signed_in.get("/api/scca/approvals/inbox").json
    upcoming = signed_in.get("/api/scca/approvals/upcoming").json
    history = signed_in.get("/api/scca/approvals/history").json
    assert inbox["total"] == 2 and {row["level"] for row in inbox["items"]} == {"ok", "escalated"}
    assert upcoming["total"] == 1
    kinds = {row["kind"] for row in history["items"]}
    assert {"approved", "approved_on_behalf", "reassigned"} <= kinds
    # Sign-off rows carry the Job Name and the Sub Directorate.
    a1 = db.session.scalars(db.select(SccaAssessment).filter_by(ref_no=result["sccas"]["A1"])).one()
    owner_step = next(row for row in a1.signoffs if row.role == "app_owner_d2")
    assert (owner_step.designation, owner_step.sub_dir) == (
        "Head of Retail Banking",
        "Consumer Banking",
    )

    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    renewals = signed_in.get("/api/scca/monitoring/renewals?per_page=100").json
    assert renewals["counts"] == {"overdue": 2, "due_30": 3, "due_90": 3}
    for directorate in (demo.OTAAI, demo.CEBB):
        buckets = {row["bucket"] for row in renewals["items"] if row["directorate"] == directorate}
        assert buckets == {"overdue", "due_30", "due_90"}
    board = signed_in.get("/api/scca/approvals/board").json["items"]
    assert sorted(row["level"] for row in board) == ["escalated", "ok", "ok", "reminder"]
    steps = signed_in.get("/api/scca/monitoring/bottlenecks").json["step_averages"]
    slowest = max(steps, key=lambda row: row["average_working_days"] or 0)
    assert slowest["step"] == "enterprise_architecture"

    # D-2 of OTAAI: its directorate's renewals, Generate, the System change picker.
    sign_in(signed_in, demo_user("d2_ot"), roles=None)
    rows = signed_in.get("/api/scca/monitoring/renewals").json["items"]
    assert {row["directorate"] for row in rows} == {demo.OTAAI}
    assert {row["application_code"] for row in rows if row["can_generate"]} == {
        "DEMO-ATM",
        "DEMO-LOS",
    }
    change = signed_in.get("/api/scca/applications?reason=system_change").json["items"]
    free = {row["application_code"] for row in change if row["available"]}
    assert free == {"DEMO-KYC", "DEMO-LOS"}  # ATM is overdue: Annual review only
    mine = {row["ref_no"]: row["my_role"] for row in signed_in.get(
        "/api/scca/assessments?mine=1").json["items"]}  # fmt: skip
    assert mine[result["sccas"]["G1"]] == "assessor"
    assert mine[result["sccas"]["G2"]] == "contributor"  # from the other directorate
    # D-1 of OTAAI sees G1 read-only; the D-3 rule opens LOS for an Annual review only.
    sign_in(signed_in, demo_user("d1_ot"), roles=None)
    mine = {row["ref_no"]: row["my_role"] for row in signed_in.get(
        "/api/scca/assessments?mine=1").json["items"]}  # fmt: skip
    assert mine[result["sccas"]["G1"]] == "directorate"
    sign_in(signed_in, demo_user("d3_ot"), roles=None)
    annual = signed_in.get("/api/scca/applications?reason=annual_review").json["items"]
    assert [row["application_code"] for row in annual if row["available"]] == ["DEMO-LOS"]
    assert signed_in.get("/api/scca/applications?reason=system_change").json["scope_message"]

    # Assessment windows: Annual review open now, New application closed (next one later).
    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    current = {row["code"]: row for row in signed_in.get("/api/scca/windows/current").json[
        "reasons"]}  # fmt: skip
    assert current["annual_review"]["open"] and current["annual_review"]["window"]
    assert not current["new_application"]["open"] and current["new_application"]["next_window"]
    assert current["system_change"]["availability"] == "all_year"

    def window_of(case):
        ref = result["sccas"][case]
        row = db.session.scalars(db.select(SccaAssessment).filter_by(ref_no=ref)).one()
        return signed_in.get(f"/api/scca/assessments/{row.id}").json

    assert window_of("M1")["window"]["phase"] == "grace"  # last window closed 3 days ago
    w1 = window_of("W1")
    assert w1["window"]["phase"] == "closed" and not w1["permissions"]["can_edit"]
    assert window_of("W2")["window"]["phase"] == "open"
    for case in ("W3", "W4", "W5"):
        assert window_of(case)["window"]["exception"], case
    assert window_of("A3")["window"]["window"]  # submitted in the last window
    exceptions = signed_in.get("/api/scca/window-exceptions?status=all").json["items"]
    states = sorted(
        "revoked" if row["revoked_at"] else "active" if row["active"] else "ended"
        for row in exceptions
    )
    assert states == ["active", "active", "active", "ended", "revoked"]

    # Nothing is dated in the future.
    now = now_utc()
    for row in db.session.scalars(db.select(SccaAssessment)):
        stamps = (row.created_at, row.updated_at, row.submitted_at, row.finalised_at)
        assert all(stamp is None or stamp <= now for stamp in stamps), row.ref_no

    with pytest.raises(demo.DemoError):
        demo.seed(ALAN["email"])
    removed = demo.reset()
    assert removed == {"sccas": len(result["sccas"]), "applications": 20}
    assert not db.session.scalars(
        db.select(SccaAssessment).where(SccaAssessment.application_code.like("DEMO-%"))
    ).first()
    assert not db.session.scalars(
        db.select(Application).where(Application.application_code.like("DEMO-%"))
    ).first()
    assert not db.session.scalars(db.select(SccaAccessRule).filter_by(name=demo.D3_RULE)).first()
    # The windows, the exceptions and Windows only are gone again.
    assert not db.session.scalars(db.select(SccaAssessmentWindow)).first()
    assert not db.session.scalars(db.select(SccaWindowException)).first()
    cfg = scca_config.for_version(active_version())
    assert not {
        item.code for item in cfg.items("assessment_reason") if item.attrs.get("availability")
        == "windows"
    }  # fmt: skip


def test_seed_without_windows_leaves_the_configuration(signed_in, app):
    result = demo.seed(ALAN["email"], "Demo-Check-2026-x", with_windows=False)
    assert result["applications"] == 17 and result["windows"] == []
    assert not {"W1", "W2", "FX"} & set(result["sccas"])
    assert not db.session.scalars(db.select(SccaAssessmentWindow)).first()


def test_seed_keeps_fixed_signers(signed_in, app):
    """Steps BCM fixed (here the two BCM steps) keep their signer; without one the seed stops."""
    from tests.conftest import RINA, make_user
    from tests.scca.test_scca_config import configure_v43

    fixed = {"signer_mode": "fixed", "signer_roles": ["bcm_admin"]}
    configure_v43(signed_in, bcm_reviewer=fixed, bcm_acknowledgement=fixed)
    with pytest.raises(demo.DemoError, match="Reviewed by BCM Reviewer"):
        demo.seed(ALAN["email"], "Demo-Check-2026-x")

    head = make_user({"email": "head@example.co.id", "name": "BCM Head"}, roles=("bcm_admin",))
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    for step in ("bcm_reviewer", "bcm_acknowledgement"):
        response = signed_in.put(
            f"/api/admin/settings/scca/signers/{step}", json={"user_id": head.id}
        )
        assert response.status_code == 200, response.json

    result = demo.seed(ALAN["email"], "Demo-Check-2026-x")
    assert result["fixed_steps"] == ["Acknowledged by BCM", "Reviewed by BCM Reviewer"]
    finals = db.session.scalars(
        db.select(SccaAssessment).where(SccaAssessment.status == "final")
    ).all()
    assert finals
    for row in finals:
        signed = {item.role: item.user_id for item in row.signoffs}
        assert signed["bcm_reviewer"] == head.id == signed["bcm_acknowledgement"]


def test_wipe_all_and_dummy_profiles(signed_in, app):
    """--wipe-all deletes every SCCA (not only the demo ones); --fill-users gives every user
    dummy HR fields and a supervisor; the cases follow owner = assessor, IT support =
    contributor, and every rating has its justification."""
    from tests.conftest import RINA, make_user
    from tests.scca.test_scca_approval import create

    own = create(signed_in)  # a non-demo SCCA
    rina = make_user(RINA, roles=["bcm_user"])
    assert rina.employee_id is None
    budi = {"email": "budi@example.co.id", "name": "Budi"}
    budi_id = make_user(budi, city="Bandung").id

    removed = demo.reset(all_sccas=True)
    assert removed["sccas"] == 1 and db.session.get(SccaAssessment, own["id"]) is None

    result = demo.seed(ALAN["email"], "Demo-Check-2026-x", fill_users=True)
    assert result["users_filled"] >= 2
    rina = db.session.get(User, rina.id)
    for field in ("employee_id", "mobile_phone", "job_title", "department", "directorate",
                  "sub_directorate", "org_group", "division", "org_level", "city", "province",
                  "district", "supervisor_nip", "supervisor_name", "supervisor_email",
                  ):  # fmt: skip
        assert getattr(rina, field), field
    assert_search_filters_filled("demo.%@example.com")
    # Someone of another city gets no head office district.
    budi_now = db.session.get(User, budi_id)
    assert (budi_now.city, budi_now.district) == ("Bandung", None)
    assert rina.supervisor.email == "demo.d2_ot@example.com"

    for row in db.session.scalars(db.select(SccaAssessment)):
        assert row.application_owner_user_id == row.created_by_id, row.ref_no
        if row.contributor_id:
            assert row.it_support and row.contributor.display_name in row.it_support
        if row.status != "draft":
            assert row.contributor_id and row.country and row.vendor_name
            assert all((answer.justification or "").strip() for answer in row.answers)
    cebb = db.session.scalars(db.select(Application).filter_by(application_code="DEMO-SAV")).one()
    assert cebb.directorate == demo.CEBB  # assessed by the CEBB owner
