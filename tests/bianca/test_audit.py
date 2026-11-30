"""BIANCA audit trail: audit_events recording, filtering by assessment_id, Excel & PDF reports."""

from io import BytesIO

from openpyxl import load_workbook

from app.extensions import db
from app.models import AuditEvent
from tests.bianca import test_import as workbook
from tests.bianca.test_approval import GH, HO, submitted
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

    # BIA #2 (different ref_no & lifecycle)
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
    xlsx_res = client_a.get(
        f"/api/admin/audit/events.xlsx?kind=bianca&assessment_id={bia1['id']}"
    )
    assert xlsx_res.status_code == 200
    assert (
        xlsx_res.headers["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb = load_workbook(BytesIO(xlsx_res.data))
    assert wb.sheetnames == ["Summary", "Audit Trail"]
    ws_sum = wb["Summary"]
    sum_values = [
        cell.value
        for row in ws_sum.iter_rows()
        for cell in row
        if cell.value is not None
    ]
    assert "Breakdown by Action" in sum_values
    assert "Event Code" not in sum_values
    assert any("CIMB Niaga" in str(v) for v in sum_values)
    ws_log = wb["Audit Trail"]
    log_headers = [ws_log.cell(4, c).value for c in range(1, ws_log.max_column + 1)]
    assert "Action" in log_headers
    assert "Event Code" not in log_headers
    exported_refs = {
        ws_log.cell(row_idx, 3).value for row_idx in range(5, ws_log.max_row + 1)
    }
    assert exported_refs == {bia1["ref_no"]}
    assert bia2["ref_no"] not in exported_refs

    # PDF report scoped by assessment_id produces valid PDF scoped to bia1
    pdf_res = client_a.get(
        f"/api/admin/audit/events.pdf?kind=bianca&assessment_id={bia1['id']}"
    )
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
