"""flask scca seed-demo: demo applications and SCCAs for every case."""

import pytest

from app.extensions import db
from app.models import Application, SccaAssessment
from app.services.scca import demo
from tests.conftest import ALAN, sign_in


def test_seed_makes_every_case_and_reset_removes_it(signed_in, app):
    result = demo.seed(ALAN["email"], "Demo-Check-2026-x")
    assert result["applications"] == 12
    assert set(result["sccas"]) == {f"F{n}" for n in range(1, 7)} | {
        "A1", "A2", "A3", "A4", "M1", "M2", "M3"
    }  # fmt: skip

    sign_in(signed_in, ALAN)
    renewals = signed_in.get("/api/scca/monitoring/renewals").json
    inbox = signed_in.get("/api/scca/approvals/inbox").json
    upcoming = signed_in.get("/api/scca/approvals/upcoming").json
    mine = signed_in.get("/api/scca/assessments?mine=1&status=draft").json
    history = signed_in.get("/api/scca/approvals/history").json
    # Alan is a BCM User here: Monitoring shows the SCCAs he signs or edits.
    assert renewals["counts"]["due_30"] >= 0
    assert inbox["total"] == 2 and {row["level"] for row in inbox["items"]} == {"ok", "escalated"}
    assert upcoming["total"] == 1
    assert mine["total"] == 3
    kinds = {row["kind"] for row in history["items"]}
    assert {"approved", "approved_on_behalf", "reassigned"} <= kinds

    sign_in(signed_in, ALAN, roles=["bcm_admin"])
    counts = signed_in.get("/api/scca/monitoring/renewals").json["counts"]
    assert counts == {"overdue": 1, "due_30": 1, "due_90": 1}
    board = signed_in.get("/api/scca/approvals/board").json["items"]
    assert sorted(row["level"] for row in board) == ["escalated", "ok", "ok", "reminder"]
    steps = signed_in.get("/api/scca/monitoring/bottlenecks").json["step_averages"]
    slowest = max(steps, key=lambda row: row["average_working_days"] or 0)
    assert slowest["step"] == "enterprise_architecture"

    with pytest.raises(demo.DemoError):
        demo.seed(ALAN["email"])
    removed = demo.reset()
    assert removed == {"sccas": 13, "applications": 12}
    assert not db.session.scalars(
        db.select(SccaAssessment).where(SccaAssessment.application_code.like("DEMO-%"))
    ).first()
    assert not db.session.scalars(
        db.select(Application).where(Application.application_code.like("DEMO-%"))
    ).first()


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
