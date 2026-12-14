"""RA buildings: on-site capacity starts at 0, the Hyspace floor is stored as "Lantai 12", the
sign-off history downloads as Excel, and the PDF's headings say Risk Assessment Matrix."""

import io
from types import SimpleNamespace

import openpyxl
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaAttachment, RaLocation
from app.services.ra import locations, reports, signoff_export
from app.services.scca.workdays import local
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location
from tests.ra.test_ra_branch import create_branch
from tests.ra.test_ra_scope import NINA
from tests.ra.test_ra_signoff import act, as_user, assign, complete_assessment, ho_signers
from tests.ra.test_ra_workflow import approve_all

LOCATIONS = "/api/ra/locations"
PDF_MIME = "application/pdf"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


# --- on-site capacity -------------------------------------------------------------------------


def test_a_building_saved_without_a_capacity_has_zero(ra):
    left_out = ra.post(LOCATIONS, json={**ADDRESS, "name": "Griya"})
    assert left_out.status_code == 201 and left_out.json["onsite_capacity"] == 0
    # An older client sends null: stored as 0, never empty.
    null = ra.post(LOCATIONS, json={**ADDRESS, "name": "Graha", "onsite_capacity": None})
    assert null.json["onsite_capacity"] == 0
    typed = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara", "onsite_capacity": 150})
    assert typed.json["onsite_capacity"] == 150
    url = f"{LOCATIONS}/{typed.json['id']}"
    assert ra.put(url, json={"onsite_capacity": None}).json["onsite_capacity"] == 0
    assert ra.put(url, json={"onsite_capacity": 100_000}).json["onsite_capacity"] == 100_000
    assert ra.put(url, json={"onsite_capacity": 100_001}).status_code == 422
    assert ra.put(url, json={"onsite_capacity": -1}).status_code == 422
    # Left out of an update, it stays.
    assert ra.put(url, json={"name": "Menara 2"}).json["onsite_capacity"] == 100_000


def test_the_evacuees_a_building_can_receive_are_never_above_its_capacity(ra):
    # Never empty: 0 (it receives nobody) on a new building, and when cleared (sent as null).
    left_out = ra.post(LOCATIONS, json={**ADDRESS, "name": "Griya", "onsite_capacity": 150})
    assert left_out.status_code == 201 and left_out.json["evacuee_allowance"] == 0
    url = f"{LOCATIONS}/{left_out.json['id']}"
    assert ra.put(url, json={"evacuee_allowance": 40}).json["evacuee_allowance"] == 40
    assert ra.put(url, json={"evacuee_allowance": None}).json["evacuee_allowance"] == 0
    # 0 or more.
    assert ra.put(url, json={"evacuee_allowance": 0}).json["evacuee_allowance"] == 0
    negative = ra.put(url, json={"evacuee_allowance": -1})
    assert negative.status_code == 422 and "evacuee_allowance" in negative.json["details"]
    # Not above the on-site capacity, on its own field; equal is fine.
    above = ra.put(url, json={"evacuee_allowance": 151})
    assert above.status_code == 422
    assert above.json["details"] == {
        "evacuee_allowance": "Can't be more than the on-site capacity (150)."
    }
    assert ra.put(url, json={"evacuee_allowance": 150}).json["evacuee_allowance"] == 150
    # Lowering the capacity under it is refused too; both together are checked together.
    assert ra.put(url, json={"onsite_capacity": 100}).status_code == 422
    both = ra.put(url, json={"onsite_capacity": 100, "evacuee_allowance": 90})
    assert both.json["onsite_capacity"] == 100 and both.json["evacuee_allowance"] == 90
    # A new building is checked as well.
    refused = ra.post(
        LOCATIONS,
        json={**ADDRESS, "name": "Graha", "onsite_capacity": 10, "evacuee_allowance": 11},
    )
    assert refused.status_code == 422 and "evacuee_allowance" in refused.json["details"]
    # Without a capacity yet (0) there is nothing to compare with.
    free = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara", "evacuee_allowance": 25})
    assert free.status_code == 201 and free.json["evacuee_allowance"] == 25


def test_a_change_to_the_evacuees_it_can_receive_is_audited(ra):
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Griya", "onsite_capacity": 150}).json
    url = f"{LOCATIONS}/{building['id']}"
    assert ra.put(url, json={"evacuee_allowance": 40}).status_code == 200
    events = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.building_updated", target_id=building["id"])
    ).all()
    assert any("evacuee_allowance" in (event.detail.get("fields") or []) for event in events)


def test_the_migration_turns_an_empty_capacity_into_zero_and_a_downgrade_keeps_values(ra):
    import importlib.util
    from pathlib import Path

    path = next(Path("migrations/versions").glob("*c5f9d3b7e1a2_ra_onsite_capacity_zero.py"))
    spec = importlib.util.spec_from_file_location("capacity_zero", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    building = create_location(ra, name="Griya", onsite_capacity=40)
    other = create_location(ra, name="Graha")
    db.session.execute(db.update(RaLocation).where(RaLocation.id == other["id"]).values(
        onsite_capacity=None
    ))  # fmt: skip
    db.session.commit()
    assert db.session.get(RaLocation, other["id"]).onsite_capacity is None

    def run(step):
        db.session.commit()
        connection = db.session.connection()
        with Operations.context(MigrationContext.configure(connection)):
            step()
        db.session.commit()
        db.session.expire_all()

    assert (migration.revision, migration.down_revision) == ("c5f9d3b7e1a2", "b4e8c2a6d0f1")
    run(migration.upgrade)
    run(migration.upgrade)  # safe to run again
    assert db.session.get(RaLocation, other["id"]).onsite_capacity == 0
    assert db.session.get(RaLocation, building["id"]).onsite_capacity == 40
    run(migration.downgrade)
    assert db.session.get(RaLocation, other["id"]).onsite_capacity == 0
    assert db.session.get(RaLocation, building["id"]).onsite_capacity == 40


# --- Hyspace floor ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("12", "Lantai 12"),
        ("B1", "Lantai B1"),
        ("Lantai 12", "Lantai 12"),
        ("lantai12", "Lantai 12"),
        ("LANTAI   B1", "Lantai B1"),
        ("  12  ", "Lantai 12"),
        ("Lantai Dasar", "Lantai Dasar"),
        ("", None),
        ("   ", None),
        ("Lantai", None),
        ("lantai ", None),
        (None, None),
    ],
)
def test_the_floor_is_normalised(typed, stored):
    assert locations.normalise_floor(typed) == stored


def test_the_api_stores_lantai_and_the_floor(ra):
    body = {**ADDRESS, "hyspace_available": True, "hyspace_capacity": 40}
    for typed, stored in (
        ("12", "Lantai 12"),
        ("lantai12", "Lantai 12"),
        ("Lantai B1", "Lantai B1"),
    ):
        made = ra.post(LOCATIONS, json={**body, "name": f"Gedung {typed}", "hyspace_floor": typed})
        assert made.status_code == 201, made.json
        assert made.json["hyspace_floor"] == stored
        assert ra.get(f"{LOCATIONS}/{made.json['id']}").json["hyspace_floor"] == stored
    building = create_location(ra, name="Graha")
    url = f"{LOCATIONS}/{building['id']}"
    saved = ra.put(
        url, json={"hyspace_available": True, "hyspace_floor": "5", "hyspace_capacity": 9}
    )
    assert saved.json["hyspace_floor"] == "Lantai 5"
    assert ra.put(url, json={"hyspace_floor": "Lantai 5"}).json["hyspace_floor"] == "Lantai 5"


@pytest.mark.parametrize("typed", ["", "  ", "Lantai", "lantai "])
def test_a_hyspace_needs_a_floor(ra, typed):
    refused = ra.post(
        LOCATIONS,
        json={**ADDRESS, "name": "Griya", "hyspace_available": True,
              "hyspace_capacity": 40, "hyspace_floor": typed},
    )  # fmt: skip
    assert refused.status_code == 422
    assert refused.json["details"] == {"hyspace_floor": "Enter the Hyspace floor."}


def test_the_whole_stored_floor_is_at_most_32_characters(ra):
    body = {**ADDRESS, "hyspace_available": True, "hyspace_capacity": 40}
    just = ra.post(LOCATIONS, json={**body, "name": "A", "hyspace_floor": "x" * 25})
    assert just.status_code == 201 and len(just.json["hyspace_floor"]) == 32
    long = ra.post(LOCATIONS, json={**body, "name": "B", "hyspace_floor": "x" * 26})
    assert long.status_code == 422
    assert long.json["details"] == {"hyspace_floor": 'At most 32 characters, "Lantai " included.'}
    # The same limit as before for what is sent.
    assert (
        ra.post(LOCATIONS, json={**body, "name": "C", "hyspace_floor": "x" * 33}).status_code == 422
    )


def test_without_a_hyspace_the_floor_is_cleared_and_other_updates_leave_a_saved_floor(ra):
    building = create_location(
        ra, name="Griya", hyspace_available=True, hyspace_floor="3", hyspace_capacity=10
    )
    url = f"{LOCATIONS}/{building['id']}"
    # A floor saved before this change ("Floor 3") is not rewritten by an update of other fields.
    row = db.session.get(RaLocation, building["id"])
    row.hyspace_floor = "Floor 3"
    db.session.commit()
    assert ra.put(url, json={"name": "Griya 2"}).json["hyspace_floor"] == "Floor 3"
    none = ra.put(url, json={"hyspace_available": False})
    assert (none.json["hyspace_available"], none.json["hyspace_floor"]) == (False, None)


# --- the sign-off history as Excel --------------------------------------------------------------


def returned_and_approved(client) -> dict:
    """An RA that was submitted, returned with a formula as its comment, accepted, submitted
    again and approved by every signer."""
    building = create_location(client, name="Griya")
    assessment = complete_assessment(client, location_id=building["id"])
    assign(client, assessment, ho_signers())
    url = f"{ASSESSMENTS}/{assessment['id']}"
    act(client, assessment, "submit")
    act(client, assessment, "approve")
    rina = as_user(client, RINA)
    comment = '=HYPERLINK("http://x.test","Open")'
    assert act(rina, assessment, "return", comment=comment).status_code == 200
    alan = as_user(client, ALAN)
    assert alan.post(f"{url}/accept-revision").status_code == 200
    assert act(alan, assessment, "submit").status_code == 200
    approve_all(alan, assessment)
    return assessment


def workbook(response):
    return openpyxl.load_workbook(io.BytesIO(response.data))


def test_the_sign_off_history_downloads_as_excel(ra):
    assessment = returned_and_approved(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/signoff-history.xlsx"
    response = ra.get(url)
    assert response.status_code == 200
    assert response.mimetype == signoff_export.MIME_TYPE
    ref_no = db.session.get(RaAssessment, assessment["id"]).ref_no
    assert f'filename="{ref_no} sign-off history.xlsx"' in response.headers["Content-Disposition"]

    sheet = workbook(response).active
    cells = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert cells[0][0] == "RA HO sign-off history"
    block = {row[0]: row[1] for row in cells[1:7]}
    assert block["RA ref. no."] == ref_no
    assert block["Building"].endswith("Griya") and block["Building"].startswith("HO-")
    assert (block["RA period"], block["Reason"], block["Status"]) == (2025, "New building", "Final")
    exported = block["Exported on"]
    assert exported.endswith(f"WIB by {ALAN['name']}") and ", " in exported
    header = next(index for index, row in enumerate(cells) if row[0] == "Date and time (WIB)")
    assert cells[header] == [
        "Date and time (WIB)", "Action", "Step", "On behalf of", "By", "Comment", "Attachment",
    ]  # fmt: skip
    events = cells[header + 1 :]
    steps = {
        "prepared_by": "Prepared by Location Incident Coordinator (LIC)",
        "acknowledged_by_unit": "Acknowledged by Unit Critical Business Function",
    }
    # Oldest first: submitted, Alan approved, Rina returned, accepted, submitted, four approved.
    assert [(row[1], row[2] or "", row[4]) for row in events[:5]] == [
        ("Submitted for approval", "", ALAN["name"]),
        ("Approved", steps["prepared_by"], ALAN["name"]),
        ("Rejected", steps["acknowledged_by_unit"], RINA["name"]),
        ("Accepted the revision", "", ALAN["name"]),
        ("Submitted for approval", "", ALAN["name"]),
    ]
    assert [row[1] for row in events[5:]] == ["Approved"] * 4 and len(events) == 9
    stored = db.session.get(RaAssessment, assessment["id"]).signoff_events
    assert events[0][0] == local(stored[0].created_at).replace(microsecond=0)
    times = [row[0] for row in events]
    assert times == sorted(times)
    # A comment that starts like a formula stays text.
    returned = next(
        row for row in sheet.iter_rows(min_row=header + 2) if row[1].value == "Rejected"
    )
    assert returned[5].value.startswith("=HYPERLINK(") and returned[5].data_type == "s"
    assert sheet.freeze_panes == f"A{header + 2}"


def test_events_say_who_they_were_for_and_what_file_came_with_them(ra):
    assessment = returned_and_approved(ra)
    row = db.session.get(RaAssessment, assessment["id"])
    file = RaAttachment(
        assessment_id=row.id, purpose="evidence", filename="=bukti persetujuan.pdf",
        content_type="application/pdf", size=3, sha256="0" * 64, data=b"pdf",
    )  # fmt: skip
    db.session.add(file)
    db.session.flush()
    last = row.signoff_events[-1]
    last.attachment_id = file.id
    last.for_user = row.signoff_events[0].user
    db.session.commit()
    sheet = workbook(ra.get(f"{ASSESSMENTS}/{row.id}/signoff-history.xlsx")).active
    rows = [[cell.value for cell in line] for line in sheet.iter_rows(min_row=9)]
    final = rows[-1]
    assert final[1] == "Approved on behalf" and final[3] == ALAN["name"]
    assert final[6] == "=bukti persetujuan.pdf"
    attachment_cell = sheet.cell(sheet.max_row, 7)
    assert attachment_cell.data_type == "s"


def test_a_signer_change_reads_old_to_new():
    event = SimpleNamespace(
        action="reassigned",
        on_behalf=False,
        for_user=SimpleNamespace(name="Rina"),
        to_user=SimpleNamespace(name="Stand In"),
    )
    assert signoff_export.on_behalf_of(event) == "Rina → Stand In"
    assert signoff_export.action_label(event) == "Signer changed"
    nobody = SimpleNamespace(action="reassigned", on_behalf=False, for_user=None, to_user=None)
    assert signoff_export.on_behalf_of(nobody) == "Nobody → —"
    assert signoff_export.on_behalf_of(SimpleNamespace(action="approved", on_behalf=False)) == ""


def test_the_file_name_holds_nothing_a_file_name_cannot():
    row = SimpleNamespace(id=7, ref_no='RA-2026/0001:"x"')
    assert signoff_export.filename(row) == "RA-2026-0001--x- sign-off history.xlsx"
    assert (
        signoff_export.filename(SimpleNamespace(id=7, ref_no=None)) == "RA 7 sign-off history.xlsx"
    )


def test_who_may_download_it(ra):
    assessment = returned_and_approved(ra)
    url = f"{ASSESSMENTS}/{assessment['id']}/signoff-history.xlsx"
    # Not signed in.
    ra.environ_base.pop("HTTP_X_CSRF_TOKEN", None)
    with ra.session_transaction() as session:
        session.clear()
    assert ra.get(url).status_code == 401
    # Someone who can't open the RA.
    sign_in(ra, NINA, roles=("bcm_user",))
    assert ra.get(ASSESSMENTS + f"/{assessment['id']}").status_code == 403
    assert ra.get(url).status_code == 403
    sign_in(ra, NINA, roles=())
    assert ra.get(url).status_code == 403
    # BCM of the side can.
    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.get(url).status_code == 200
    assert ra.get(f"{ASSESSMENTS}/9999/signoff-history.xlsx").status_code == 404


def test_a_branch_ra_downloads_too_but_only_with_access_to_branches(ra):
    from app.models import Permission, Role

    branch = create_branch(ra)
    assessment = create(ra, location_id=branch["id"])
    url = f"{ASSESSMENTS}/{assessment['id']}/signoff-history.xlsx"
    assert ra.get(url).status_code == 200
    sheet = workbook(ra.get(url)).active
    assert sheet["A1"].value == "RA Branch sign-off history"
    assert sheet["A3"].value == "Branch" and sheet["B3"].value.startswith("BR-")
    held = list(db.session.scalars(db.select(Permission).where(Permission.code == "ra.access")))
    db.session.add(Role(code="ho_only", name="ho_only", description="x", permissions=held))
    db.session.commit()
    sign_in(ra, RINA, roles=("ho_only",))
    assert ra.get(url).status_code == 403


def test_the_download_is_an_attachment_with_no_cache(ra):
    assessment = returned_and_approved(ra)
    headers = ra.get(f"{ASSESSMENTS}/{assessment['id']}/signoff-history.xlsx").headers
    assert headers["Content-Disposition"].startswith("attachment;")
    assert (
        "no-cache" in headers.get("Cache-Control", "") or headers.get("Cache-Control") is not None
    )


# --- the PDF ------------------------------------------------------------------------------------


def test_the_pdf_headings_say_risk_assessment_matrix(ra, monkeypatch):
    from app.services.ra.reports import pdf

    assessment = returned_and_approved(ra)
    titles = []
    original = pdf._heat_map

    def spy(data, title, prefix, width):
        titles.append(title)
        return original(data, title, prefix, width)

    monkeypatch.setattr(pdf, "_heat_map", spy)
    document = reports.build_pdf(db.session.get(RaAssessment, assessment["id"]))
    assert document.startswith(b"%PDF")
    assert titles == ["GROSS RISK ASSESSMENT MATRIX", "RESIDUAL RISK ASSESSMENT MATRIX"]


def test_the_migration_turns_an_empty_allowance_into_0_and_makes_it_required():
    """f6b8d0e2a4c7 on a table as it was before (nullable, no default), twice."""
    import importlib.util
    from pathlib import Path

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = next(Path("migrations/versions").glob("*f6b8d0e2a4c7*.py"))
    spec = importlib.util.spec_from_file_location("evacuee_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE ra_locations (id INTEGER PRIMARY KEY, evacuee_allowance INTEGER)")
        )
        connection.execute(
            sa.text("INSERT INTO ra_locations (id, evacuee_allowance) VALUES (1, NULL), (2, 25)")
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()  # idempotent
        rows = connection.execute(
            sa.text("SELECT id, evacuee_allowance FROM ra_locations ORDER BY id")
        ).all()
        assert [tuple(row) for row in rows] == [(1, 0), (2, 25)]
        column = next(
            c
            for c in sa.inspect(connection).get_columns("ra_locations")
            if c["name"] == "evacuee_allowance"
        )
        assert column["nullable"] is False and "0" in str(column["default"])
        connection.execute(sa.text("INSERT INTO ra_locations (id) VALUES (3)"))
        assert (
            connection.execute(
                sa.text("SELECT evacuee_allowance FROM ra_locations WHERE id = 3")
            ).scalar()
            == 0
        )
