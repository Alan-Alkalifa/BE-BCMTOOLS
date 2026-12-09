"""BIANCA audit trail: audit_events recording, filtering by assessment_id, Excel & PDF reports."""

from io import BytesIO

from openpyxl import load_workbook

from app.extensions import db
from app.models import AuditEvent
from tests.bianca import test_import as workbook
from tests.bianca.periods import made_last_year
from tests.bianca.test_approval import BH, GH, HO, submitted
from tests.conftest import ALAN, RINA, sign_in

client_a = workbook.client_a


def test_bianca_audit_trail_scoping_and_excel_pdf_reports(client_a):
    # Create two distinct BIAs: BIA #1 submitted + edited + exported; BIA #2 draft only
    bia1 = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    update_res = client_a.put(
        f"/api/bianca/assessments/{bia1['id']}",
        json={"group_description": "Updated description for audit diff"},
    )
    assert update_res.status_code == 200
    assert client_a.get(f"/api/bianca/assessments/{bia1['id']}/export").status_code == 200
    assert client_a.get(f"/api/bianca/assessments/{bia1['id']}/report.pdf").status_code == 200

    # BIA #2 (different ref_no & lifecycle), next period's (one BIA a Group a period)
    made_last_year(bia1["id"])
    bia2 = submitted(client_a)
    sign_in(client_a, GH)
    approve_res = client_a.post(
        f"/api/bianca/assessments/{bia2['id']}/approve", json={"note": "OK"}
    )
    assert approve_res.status_code == 200

    # Regular bcm_user cannot access admin audit trail or reports
    assert client_a.get("/api/admin/audit/events?kind=bianca").status_code == 403
    assert client_a.get("/api/admin/audit/events.xlsx?kind=bianca").status_code == 403
    assert client_a.get("/api/admin/audit/events.pdf?kind=bianca").status_code == 403

    # Sign in as Administrator (has admin.audit.view)
    sign_in(client_a, RINA, roles=("administrator",))

    # Default Sign-in/Admin view must exclude bianca.* events
    admin_events = client_a.get("/api/admin/audit/events").json["items"]
    assert all(not row["event"].startswith("bianca.") for row in admin_events)

    # Unscoped BIANCA activity sees both BIAs
    all_bianca = client_a.get("/api/admin/audit/events?kind=bianca&per_page=100").json
    all_target_ids = {row["target_id"] for row in all_bianca["items"]}
    assert {bia1["id"], bia2["id"]}.issubset(all_target_ids)
    assert any(row["event"] == "bianca.updated" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.workbook_exported" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.report_downloaded" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.approved" for row in all_bianca["items"])

    # Scoped by assessment_id (bia1): must ONLY contain bia1 events (no bia2)
    scoped_res = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={bia1['id']}&per_page=100"
    )
    assert scoped_res.status_code == 200
    scoped_items = scoped_res.json["items"]
    assert scoped_items
    assert all(row["target_id"] == bia1["id"] for row in scoped_items)

    # Excel report scoped by assessment_id contains ONLY bia1 rows
    xlsx_res = client_a.get(f"/api/admin/audit/events.xlsx?kind=bianca&assessment_id={bia1['id']}")
    assert xlsx_res.status_code == 200
    assert (
        xlsx_res.headers["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb = load_workbook(BytesIO(xlsx_res.data))
    assert wb.sheetnames == ["Summary", "Audit Trail"]
    ws_sum = wb["Summary"]
    sum_values = [
        cell.value for row in ws_sum.iter_rows() for cell in row if cell.value is not None
    ]
    assert "Breakdown by Action" in sum_values
    assert "Event Code" not in sum_values
    assert any("CIMB Niaga" in str(v) for v in sum_values)
    ws_log = wb["Audit Trail"]
    log_headers = [ws_log.cell(4, c).value for c in range(1, ws_log.max_column + 1)]
    assert "Action" in log_headers
    assert "Event Code" not in log_headers
    exported_refs = {ws_log.cell(row_idx, 3).value for row_idx in range(5, ws_log.max_row + 1)}
    assert exported_refs == {bia1["ref_no"]}
    assert bia2["ref_no"] not in exported_refs
    # Audit Trail Excel sheet is ordered chronologically (earliest event on top)
    actions = [ws_log.cell(row_idx, 6).value for row_idx in range(5, ws_log.max_row + 1)]
    assert actions[0] == "Uploaded Excel workbook"
    assert actions[-1] == "Downloaded BIA PDF report"

    # PDF report scoped by assessment_id produces valid PDF scoped to bia1
    pdf_res = client_a.get(f"/api/admin/audit/events.pdf?kind=bianca&assessment_id={bia1['id']}")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["Content-Type"] == "application/pdf"
    assert pdf_res.data.startswith(b"%PDF")
    assert bia1["ref_no"] in pdf_res.headers["Content-Disposition"]

    # Deleting BIA #1 records bianca.deleted and remains queryable by assessment_id
    sign_in(client_a, ALAN)
    assert client_a.delete(f"/api/bianca/assessments/{bia1['id']}").status_code == 204
    deleted_event = db.session.scalar(
        db.select(AuditEvent).where(
            AuditEvent.event == "bianca.deleted", AuditEvent.target_id == bia1["id"]
        )
    )
    assert deleted_event is not None

    # Group filter + HO unused import clean check
    sign_in(client_a, RINA, roles=("administrator",))
    signoff_only = client_a.get("/api/admin/audit/events?kind=bianca&group=signoff").json["items"]
    assert signoff_only and all(row["target_id"] == bia2["id"] for row in signoff_only)
    assert HO["email"]


def test_bianca_audit_format_detail_overdue_and_email_export():
    from app.services.bianca import audit_report as bianca_audit

    overdue_row = AuditEvent(
        event="bianca.renewal_notice",
        detail={
            "ref_no": "BIA-2026-0009",
            "kind": "overdue",
            "days_left": -12,
            "renewal_date": "2026-05-01",
        },
    )
    formatted = bianca_audit.format_detail(overdue_row)
    assert "12 days overdue" in formatted
    assert "due 2026-05-01" in formatted
    assert "-12" not in formatted

    via_email_row = AuditEvent(
        event="bianca.workbook_exported",
        detail={"ref_no": "BIA-2026-0009", "via": "email"},
    )
    assert "via email" in bianca_audit.format_detail(via_email_row)

    status_row = AuditEvent(
        event="bianca.submitted",
        detail={"ref_no": "BIA-2026-0009", "status_from": "draft", "status_to": "in_approval"},
    )
    assert "Status Draft → In approval" in bianca_audit.format_detail(status_row)


def test_bianca_status_changes_recorded_and_filterable(client_a):
    from app.services.bianca import audit_report as bianca_audit

    # 1. Create -> Draft; Submit -> In approval; Reject -> Draft (Returned); Approve -> Final.
    bia = submitted(client_a)
    bia_id = bia["id"]

    sign_in(client_a, GH)
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia_id}/reject",
            json={"note": "Need clearer MTD"},
        ).status_code
        == 200
    )

    sign_in(client_a, ALAN)
    assert client_a.post(f"/api/bianca/assessments/{bia_id}/submit").status_code == 200

    for person in (GH, HO, BH):
        sign_in(client_a, person)
        assert (
            client_a.post(
                f"/api/bianca/assessments/{bia_id}/approve",
                json={"note": "Approved"},
            ).status_code
            == 200
        )

    # Also add a legacy row without explicit status/status_to to verify fallback matching.
    db.session.add(
        AuditEvent(
            event="bianca.updated",
            username="alan@example.co.id",
            target_type="bianca_assessments",
            target_id=bia_id,
            detail={"ref_no": bia["ref_no"], "sections": ["ra"]},
        )
    )
    db.session.commit()

    sign_in(client_a, RINA, roles=("administrator",))

    def events_for(status_param: str) -> list[str]:
        res = client_a.get(
            f"/api/bianca/monitoring/assessments/{bia_id}/activity"
            f"?status={status_param}&per_page=100"
        )
        assert res.status_code == 200
        return [row["event"] for row in res.json["items"]]

    changed = events_for("changed")
    assert {"bianca.uploaded", "bianca.submitted", "bianca.rejected", "bianca.finalised"}.issubset(
        changed
    )
    assert "bianca.updated" not in changed

    returned = events_for("returned")
    assert returned == ["bianca.rejected"]

    draft = events_for("draft")
    assert "bianca.uploaded" in draft
    assert "bianca.rejected" in draft
    assert "bianca.updated" in draft
    assert "bianca.finalised" not in draft

    in_app = events_for("in_approval")
    assert "bianca.submitted" in in_app
    assert "bianca.approved" in in_app
    assert "bianca.finalised" not in in_app

    final_events = events_for("final")
    assert final_events == ["bianca.finalised"]

    # Check recorded transition payload & description
    sub_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.target_id == bia_id, AuditEvent.event == "bianca.submitted")
        .order_by(AuditEvent.id.desc())
    )
    assert sub_row is not None and sub_row.detail
    assert sub_row.detail["status_from"] == "draft"
    assert sub_row.detail["status_to"] == "in_approval"
    assert "Status Draft → In approval" in bianca_audit.format_detail(sub_row)

    # Admin global endpoint accepts ?status= too
    admin_final = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={bia_id}&status=final"
    )
    assert admin_final.status_code == 200
    assert [row["event"] for row in admin_final.json["items"]] == ["bianca.finalised"]
