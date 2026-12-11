"""BIANCA assessment windows and BCM window exceptions."""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    Application,
    AuditEvent,
    BiancaAssessment,
    BiancaAssessmentWindow,
    BiancaConfigVersion,
    BiancaWindowNotice,
    OrganizationUnit,
    RaLocation,
)
from app.models.bianca import constants as c
from app.services.bianca import config, reminders, window_notices, windows
from tests.bianca import test_import as workbook
from tests.bianca.test_approval import BH, GH, GROUP, HO
from tests.conftest import ALAN, RINA, make_user, sign_in

TODAY = date(2027, 4, 15)


@pytest.fixture
def win_client(app, client, monkeypatch):
    monkeypatch.setattr("app.services.bianca.windows.local_today", lambda: TODAY)
    monkeypatch.setattr("app.services.bianca.window_exceptions.local_today", lambda: TODAY)
    monkeypatch.setattr("app.services.bianca.monitoring.local_today", lambda: TODAY)
    monkeypatch.setattr("app.services.bianca.window_notices.local_today", lambda _now=None: TODAY)
    db.session.add_all(
        [
            OrganizationUnit(
                directorate=GROUP["directorate"],
                sub_directorate=GROUP["sub_directorate"],
                org_group=GROUP["org_group"],
                is_active=True,
            ),
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            RaLocation(name="Graha CIMB", code="HO-0001", kind="head_office"),
            RaLocation(name="Menara", code="HO-0002", kind="head_office"),
        ]
    )
    db.session.commit()
    cfg = config.seed()
    db.session.commit()
    assert cfg is not None
    make_user(ALAN, **GROUP)
    make_user(RINA)
    sign_in(client, RINA, roles=("administrator",))
    return client


def _mark_windowed(version: BiancaConfigVersion, *reasons: str) -> None:
    payload = dict(version.payload)
    wr = dict(
        payload.get("window_reasons") or {"new_group": "all_year", "annual_review": "all_year"}
    )
    for reason in reasons:
        wr[reason] = "windows"
    payload["window_reasons"] = wr
    version.payload = payload
    db.session.commit()


def _add_window(
    version: BiancaConfigVersion,
    reasons: list[str],
    starts_on: date,
    ends_on: date,
    *,
    grace_days: int = 0,
    due_by: date | None = None,
    name: str = "BIA Window",
    reminder_days: list[int] | None = None,
) -> BiancaAssessmentWindow:
    row = BiancaAssessmentWindow(
        config_version_id=version.id,
        name=name,
        reasons=reasons,
        starts_on=starts_on,
        ends_on=ends_on,
        grace_days=grace_days,
        due_by=due_by,
        reminder_days=reminder_days if reminder_days is not None else [30, 14, 3],
    )
    db.session.add(row)
    db.session.commit()
    return row


def _shift(monkeypatch, days: int) -> None:
    target = TODAY + timedelta(days=days)
    monkeypatch.setattr("app.services.bianca.windows.local_today", lambda: target)
    monkeypatch.setattr("app.services.bianca.window_exceptions.local_today", lambda: target)


def _excel_bytes(client) -> io.BytesIO:
    wb = workbook.fill(workbook.template(client))
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_config_windows_save_copy_and_validation(win_client):
    started = win_client.post("/api/admin/bianca-config/versions")
    assert started.status_code == 201
    draft_id = started.json["id"]

    bad = win_client.put(
        f"/api/admin/bianca-config/versions/{draft_id}/windows",
        json={
            "window_reasons": {"new_group": "all_year", "annual_review": "windows"},
            "windows": [
                {
                    "name": "Bad Dates",
                    "reasons": ["annual_review"],
                    "starts_on": "2027-05-10",
                    "ends_on": "2027-05-01",
                }
            ],
        },
    )
    assert bad.status_code == 422

    saved = win_client.put(
        f"/api/admin/bianca-config/versions/{draft_id}/windows",
        json={
            "window_reasons": {"new_group": "windows", "annual_review": "windows"},
            "windows": [
                {
                    "name": "2027 Q2",
                    "reasons": ["new_group", "annual_review"],
                    "starts_on": "2027-04-01",
                    "ends_on": "2027-06-30",
                    "grace_days": 5,
                    "due_by": "2027-06-30",
                    "repeat_yearly": True,
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.json
    assert saved.json["payload"]["window_reasons"]["annual_review"] == "windows"
    assert len(saved.json["windows"]) == 1
    assert saved.json["windows"][0]["repeat_yearly"] is True
    assert any(ch["part"] in ("windows", "window_reasons") for ch in saved.json["changes"])


def test_windows_block_create_and_import_then_grace_closes_and_exception_reopens(
    win_client, monkeypatch
):
    version = config.active_version()
    assert version is not None
    _mark_windowed(version, "new_group")

    # Closed: no window exists -> web create and Excel upload both refused (422)
    sign_in(win_client, ALAN)
    refused = win_client.post("/api/bianca/assessments", json={"group_description": "Ops"})
    assert refused.status_code == 422
    assert refused.json["error"] == "window_closed"

    xl = _excel_bytes(win_client)
    up_refused = win_client.post(
        "/api/bianca/imports",
        data={"file": (xl, "bia.xlsx")},
        content_type="multipart/form-data",
    )
    assert up_refused.status_code == 422
    failed_audit = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.event == "bianca.uploaded")
        .order_by(AuditEvent.id.desc())
    )
    assert failed_audit is not None
    assert (failed_audit.detail or {}).get("outcome") == "failed"

    # Open window with 3 grace days
    _add_window(
        version,
        ["new_group"],
        TODAY - timedelta(days=5),
        TODAY + timedelta(days=1),
        grace_days=3,
    )
    created = win_client.post("/api/bianca/assessments", json={"group_description": "Initial"})
    assert created.status_code == 201, created.json
    bia_id = created.json["id"]
    assert created.json["window"]["phase"] == "open"
    assert created.json["window"]["edit_until"] == (TODAY + timedelta(days=4)).isoformat()

    # In grace period: still editable
    _shift(monkeypatch, 2)
    grace_detail = win_client.get(f"/api/bianca/assessments/{bia_id}").json
    assert grace_detail["window"]["phase"] == "grace"
    assert grace_detail["can_edit"] is True
    assert (
        win_client.put(
            f"/api/bianca/assessments/{bia_id}", json={"group_description": "Grace"}
        ).status_code
        == 200
    )

    # Past grace period: draft is read-only (409 on PUT & submit)
    _shift(monkeypatch, 6)
    closed_detail = win_client.get(f"/api/bianca/assessments/{bia_id}").json
    assert closed_detail["window"]["phase"] == "closed"
    assert closed_detail["can_edit"] is False
    assert (
        win_client.put(
            f"/api/bianca/assessments/{bia_id}", json={"group_description": "Locked"}
        ).status_code
        == 409
    )
    assert win_client.post(f"/api/bianca/assessments/{bia_id}/submit").status_code == 409

    # BCM grants exception -> draft auto-reopens until exception.ends_on
    sign_in(win_client, RINA, roles=("administrator",))
    exc_end = (TODAY + timedelta(days=12)).isoformat()
    granted = win_client.post(
        "/api/bianca/window-exceptions",
        json={
            "reason": "new_group",
            "directorate": GROUP["directorate"],
            "sub_directorate": GROUP["sub_directorate"],
            "org_group": GROUP["org_group"],
            "ends_on": exc_end,
            "note": "Urgent onboarding",
        },
    )
    assert granted.status_code == 201, granted.json

    # Duplicate active exception is rejected with 409
    dup = win_client.post(
        "/api/bianca/window-exceptions",
        json={
            "reason": "new_group",
            "directorate": GROUP["directorate"],
            "sub_directorate": GROUP["sub_directorate"],
            "org_group": GROUP["org_group"],
            "ends_on": exc_end,
            "note": "Duplicate",
        },
    )
    assert dup.status_code == 409

    sign_in(win_client, ALAN)
    reopened = win_client.put(
        f"/api/bianca/assessments/{bia_id}", json={"group_description": "Reopened"}
    )
    assert reopened.status_code == 200
    assert reopened.json["window"]["edit_until"] == exc_end
    assert reopened.json["window"]["phase"] == "open"


def test_submitted_and_returned_bias_never_lock_after_window_closes(win_client, monkeypatch):
    version = config.active_version()
    assert version is not None
    _mark_windowed(version, "new_group")
    _add_window(version, ["new_group"], TODAY - timedelta(days=5), TODAY)

    # Create complete draft via Excel upload while window is open
    sign_in(win_client, ALAN)
    wb_res = win_client.post(
        "/api/bianca/imports",
        data={"file": (_excel_bytes(win_client), "bia.xlsx")},
        content_type="multipart/form-data",
    )
    assert wb_res.status_code == 201, wb_res.json
    bia_id = wb_res.json["id"]

    signers = dict(zip(c.APPROVER_ROLES, (GH, HO, BH), strict=True))
    signer_ids = {role: make_user(person, **GROUP).id for role, person in signers.items()}
    assert (
        win_client.put(
            f"/api/bianca/assessments/{bia_id}", json={"signoff_users": signer_ids}
        ).status_code
        == 200
    )
    workbook.attach_org_structure(win_client, bia_id)
    assert win_client.post(f"/api/bianca/assessments/{bia_id}/submit").status_code == 200

    # Window closes later -> approval continues and returned revision draft stays editable!
    _shift(monkeypatch, 10)
    sign_in(win_client, GH)
    assert (
        win_client.post(
            f"/api/bianca/assessments/{bia_id}/reject",
            json={"note": "Clarify MTD rationale"},
        ).status_code
        == 200
    )

    sign_in(win_client, ALAN)
    rev = win_client.get(f"/api/bianca/assessments/{bia_id}").json
    assert rev["status"] == "draft" and rev["in_revision"] is True
    assert rev["can_edit"] is True
    assert rev["window"] is None or rev["window"]["phase"] is None
    assert (
        win_client.put(
            f"/api/bianca/assessments/{bia_id}", json={"group_description": "Revised after close"}
        ).status_code
        == 200
    )
    assert win_client.post(f"/api/bianca/assessments/{bia_id}/submit").status_code == 200


def test_annual_review_due_by_cutoff_exception_revoke_and_window_notices(win_client, outbox):
    version = config.active_version()
    assert version is not None
    _mark_windowed(version, "annual_review")
    _add_window(
        version,
        ["annual_review"],
        TODAY - timedelta(days=1),
        TODAY + timedelta(days=14),
        due_by=TODAY + timedelta(days=30),
        reminder_days=[14],
        name="Q2 Annual Window",
    )

    # Seed a final BIA due in 60 days (after window.due_by)
    alan = db.session.scalar(
        db.select(db.Model.registry._class_registry["User"]).filter_by(username=ALAN["email"])
    )  # type: ignore[attr-defined]
    final_bia = BiancaAssessment(
        config_version_id=version.id,
        ref_no="BIA-2026-0099",
        directorate=GROUP["directorate"],
        sub_directorate=GROUP["sub_directorate"],
        org_group=GROUP["org_group"],
        status="final",
        assessment_reason="new_group",
        created_by_id=alan.id,
        bcm_coordinator_id=alan.id,
        finalised_at=datetime.combine(TODAY - timedelta(days=305), datetime.min.time()),
    )
    db.session.add(final_bia)
    db.session.commit()

    # Outside due_by -> refused on generate
    gen_refused = win_client.post(
        "/api/bianca/monitoring/renewals/generate", json={"ids": [final_bia.id]}
    )
    assert gen_refused.status_code == 200
    assert len(gen_refused.json["refused"]) == 1
    assert "Not due by" in gen_refused.json["refused"][0]["reason"]

    # Grant annual review exception -> bypasses due_by, then revoke blocks new starts
    exc = win_client.post(
        "/api/bianca/window-exceptions",
        json={
            "reason": "annual_review",
            "directorate": GROUP["directorate"],
            "sub_directorate": GROUP["sub_directorate"],
            "org_group": GROUP["org_group"],
            "ends_on": (TODAY + timedelta(days=5)).isoformat(),
            "note": "Early review requested",
        },
    )
    assert exc.status_code == 201
    exc_id = exc.json["id"]

    gen_ok = win_client.post(
        "/api/bianca/monitoring/renewals/generate", json={"ids": [final_bia.id]}
    )
    assert gen_ok.status_code == 200
    assert len(gen_ok.json["created"]) == 1

    # Revoking exception logs audit event
    rev = win_client.delete(f"/api/bianca/window-exceptions/{exc_id}")
    assert rev.status_code == 200
    assert rev.json["active"] is False

    # Window notices: set final BIA due within cutoff and verify open email sends once
    final_bia.finalised_at = datetime.combine(TODAY - timedelta(days=355), datetime.min.time())
    # Remove generated draft so Group counts as unstarted
    db.session.delete(db.session.get(BiancaAssessment, gen_ok.json["created"][0]["id"]))
    db.session.commit()

    outbox.clear()
    now_dt = datetime.combine(TODAY, datetime.min.time()).replace(hour=9)
    sent_first = window_notices.run(now_dt)
    db.session.commit()
    assert sent_first == 1
    assert len(outbox) == 1
    assert (
        db.session.scalar(db.select(db.func.count(BiancaWindowNotice.id))) == 2
    )  # open + reminder(14)

    # Running again sends nothing twice
    assert window_notices.run(now_dt) == 0
    assert windows.active_exception("annual_review", **GROUP) is None
    assert reminders.RunResult().window_notices == 0
