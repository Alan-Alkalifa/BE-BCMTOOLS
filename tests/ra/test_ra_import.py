"""Import from Excel: a building and its RA from the official workbook, filled in by hand.

The Griya CIMB Niaga 2 workbook BCM sent (tests/data/ra_ho_griya_niaga_2.xlsx) is the real case:
the ratings must match the sample taken from it (tests/data/ra_sample_griya_niaga_2.json).
Workbooks BCM Tools exports read back too (round trips for both kinds)."""

import io
import json
from pathlib import Path

import openpyxl
import pytest

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaLocation
from app.services.ra import reports
from app.services.ra.imports import LAYOUTS, read_workbook
from app.services.ra.reports.excel import MIME_TYPE as MIME
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import SAMPLE, sample_ratings_body, seed_ra_formula
from tests.ra.test_ra_api import (
    ASSESSMENTS,
    LICOM,
    PHONES,
    create,
    create_location,
    final_ra,
    user_id,
)
from tests.ra.test_ra_branch import BRANCH, branch_inputs, create_branch
from tests.ra.test_ra_signoff import as_user

DATA = Path(__file__).parent.parent / "data"
GRIYA = DATA / "ra_ho_griya_niaga_2.xlsx"
PREVIEW = "/api/ra/imports/preview"
IMPORT = "/api/ra/imports"
NEW_BUILDING = {"province": "Banten", "city": "Tangerang Selatan", "district": "Pondok Aren",
                "zip_code": "15224", "sub_directorate": "Ops Support",
                "org_group": "Building Management"}  # fmt: skip


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def upload(client, data: bytes, url=PREVIEW, filename="workbook.xlsx", options=None):
    form = {"file": (io.BytesIO(data), filename)}
    if options is not None:
        form["options"] = json.dumps(options)
    return client.post(url, data=form, content_type="multipart/form-data")


def plan(**changes):
    return {
        "period_year": 2025,
        "assessment_date": "2025-03-10",
        "licom_user_id": user_id(LICOM),
        **PHONES,
        **changes,
    }


def export(assessment_id: int) -> bytes:
    return reports.build_excel(db.session.get(RaAssessment, assessment_id))


# --- reading the workbook --------------------------------------------------------------------


def test_the_griya_workbook_reads_like_the_sample():
    workbook = read_workbook(GRIYA.read_bytes())
    assert workbook.kind == "head_office"
    assert (workbook.name, workbook.address) == (
        SAMPLE["location"]["name"],
        SAMPLE["location"]["address"],
    )
    assert (workbook.lic.name, workbook.lic.phone) == ("Legiran", "081312262739")
    assert (workbook.licom.name, workbook.licom.phone) == ("Crispina Arumardi", "081802331872")
    assert [signer.name for signer in workbook.signers] == [
        "Legiran", "Unit Critical Business Function", "Crispina Arumardi", "Bernard Budidharma",
    ]  # fmt: skip
    # Every hazard: ratings, mitigation and action plan as in the sample.
    for number, expected in enumerate(SAMPLE["ratings"], start=1):
        got = workbook.ratings[number]
        for key, value in expected.items():
            if key not in ("code", "expected"):
                assert (got.get(key) or None) == (value or None), (number, key)
    # Profile: five wardens and the hospital, police and fire brigade.
    kinds = [contact["kind"] for contact in workbook.contacts]
    assert kinds == ["floor_warden"] * 5 + ["hospital", "police", "fire_brigade"]
    assert workbook.contacts[0] == {
        "kind": "floor_warden", "name": "Satrio Pinandito", "phone": "081905056947",
        "group_name": "SCRG", "floor": "1",
    }  # fmt: skip
    assert len(workbook.occupants) == len(SAMPLE["occupants"]) == 39
    assert sum(unit["employee_count"] or 0 for unit in workbook.occupants) == 1725
    first = workbook.occupants[0]
    assert (first["unit_name"], first["mtd"], first["has_bcp"], first["alternate_site"]) == (
        "Application Access Management", "4 hours", True, True,
    )  # fmt: skip
    # The recovery team and call tree as in the sample: text counts, a blank division stays
    # blank; a blank role, name, caller or mobile is "-", with a warning to fill it in.
    team = ("team", "role", "name", "mobile")
    assert [tuple(m[k] for k in team) for m in workbook.recovery_team] == [
        tuple(m[k] for k in team) for m in SAMPLE["recovery_team"]
    ]
    tree = ("level", "caller", "contact_name", "division", "mobile")
    assert [tuple(e[k] for k in tree) for e in workbook.call_tree] == [
        tuple(e[k] for k in tree) for e in SAMPLE["call_tree"]
    ]
    # A caller written over two rows is one caller for the whole block.
    callers = {entry["caller"] for entry in workbook.call_tree if entry["level"] == 1}
    assert callers == {"Albert Suhandinata / Crispina Arumardi (Alt.)"}
    messages = [w.message for w in workbook.warnings]
    assert any('"Floor Warden 6 dst" says "Detail Lengkap Sesuai Lampiran"' in m for m in messages)
    assert any("DAMKAR has no name" in m for m in messages)
    assert 'Level 1: D-1 Level MAGDALENA has no mobile: imported with "-".' in messages
    # Text the workbook writes instead of a person or a number comes in as it is.
    imt = next(
        e for e in workbook.call_tree if e["division"] == "Ketua Inciden Management Team (IMT)"
    )
    assert (imt["contact_name"], imt["mobile"]) == (
        "Sesuai dokumen BCP masing-masing", "Sesuai dokumen BCP masing-masing",
    )  # fmt: skip
    internal = next(e for e in workbook.call_tree if e["contact_name"].startswith("Pihak Internal"))
    assert (internal["division"], internal["mobile"]) == ("(Jika ada)", "-")
    security = next(m for m in workbook.recovery_team if m["name"] == "(Sesuai Shift)")
    assert (security["role"], security["mobile"]) == ("Security", "-")
    wardens = [m for m in workbook.recovery_team if m["name"] == "Sesuai Tab LRP (front)"]
    assert [m["role"] for m in wardens][:2] == [
        "Floor Warden (lantai B1)", "Floor Warden (lantai GF)",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not a workbook", "Use the .xlsx workbook (an .xls file can't be read)."),
        (None, "This isn't an RA workbook"),
    ],
)
def test_other_files_are_refused(ra, data, message):
    if data is None:
        import openpyxl

        book = openpyxl.Workbook()
        out = io.BytesIO()
        book.save(out)
        data = out.getvalue()
    response = upload(ra, data)
    assert response.status_code == 422
    assert response.json["details"]["file"].startswith(message)
    assert upload(ra, b"").status_code == 422
    missing = ra.post(PREVIEW, data={}, content_type="multipart/form-data")
    assert missing.json["details"]["file"] == "Choose the workbook (.xlsx)."


# --- preview ---------------------------------------------------------------------------------


def test_preview_says_what_the_workbook_holds_and_lacks(ra):
    make_user({"email": "crispina@example.co.id", "name": "Crispina Arumardi"}, ("bcm_user",))
    response = upload(ra, GRIYA.read_bytes(), filename="Griya.xlsx")
    assert response.status_code == 200, response.json
    body = response.json
    assert (body["kind"], body["filename"], body["existing"]) == ("head_office", "Griya.xlsx", None)
    assert body["location"]["name"] == "Griya CIMB Niaga 2"
    assert body["licom"]["user"]["display_name"] == "Crispina Arumardi"
    assert body["lic"]["is_me"] is False  # Legiran is not a user here; Alan imports
    assert body["ratings"]["total"] == body["ratings"]["found"] == body["ratings"]["rated"] == 33
    assert body["ratings"]["counts"]["residual"] == {"Low": 10, "Medium": 5}
    assert (len(body["contacts"]), len(body["occupants"])) == (8, 39)
    assert body["period_year"] == 2026 or body["period_year"] >= 2025
    fields = [item["field"] for item in body["missing"]]
    assert fields[:2] == ["province", "period_year"] and "assessment_date" in fields
    assert "licom_user_id" in fields and "signers" in fields
    assert any(w["cell"] == "F41" for w in body["warnings"])
    assert any("The workbook's LIC is Legiran" in w["message"] for w in body["warnings"])
    # Nothing was saved.
    assert db.session.query(RaLocation).count() == 0

    # With the building already registered, the preview names it.
    location = create_location(ra)
    again = upload(ra, GRIYA.read_bytes()).json["existing"]
    assert again["id"] == location["id"] and again["occupants"] == 0
    assert again["open_assessment"] is None
    # An RA still in progress: the card offers no new one until it is final.
    draft = create(ra, location_id=location["id"])
    busy = upload(ra, GRIYA.read_bytes()).json["existing"]["open_assessment"]
    assert busy == {
        "id": draft["id"], "kind": "head_office", "ref_no": draft["ref_no"],
        "period_year": 2025, "status": "draft", "revision_state": None,
    }  # fmt: skip


def test_only_editors_of_the_workbooks_kind_import(ra):
    as_user(ra, RINA, ("ra_branch_user",))
    assert upload(ra, GRIYA.read_bytes()).status_code == 403
    as_user(ra, RINA, ("viewer",))
    assert upload(ra, GRIYA.read_bytes()).status_code == 403
    as_user(ra, RINA, ("ra_hq_user",))
    assert upload(ra, GRIYA.read_bytes()).status_code == 200


# --- import ----------------------------------------------------------------------------------


def test_import_creates_the_building_its_profile_and_a_draft_ra(ra):
    response = upload(
        ra, GRIYA.read_bytes(), IMPORT, "Griya.xlsx",
        {"location": NEW_BUILDING, "assessment": plan()},
    )  # fmt: skip
    assert response.status_code == 201, response.json
    body = response.json
    assert body["location"]["created"] is True and body["location"]["code"] == "HO-0001"
    assert body["saved"] == {"contacts": 8, "occupants": 39, "recovery_team": 25, "call_tree": 39}
    assert body["ratings"] == 33 and body["warnings"]

    location = ra.get(f"/api/ra/locations/{body['location']['id']}").json
    assert (location["name"], location["province"], location["zip_code"]) == (
        "Griya CIMB Niaga 2", "Banten", "15224",
    )  # fmt: skip
    assert location["approval"]["status"] == "pending"  # a new building waits for approval
    assert len(location["contacts"]) == 8 and len(location["call_tree"]) == 39

    assessment = ra.get(f"{ASSESSMENTS}/{body['assessment']['id']}").json
    assert assessment["status"] == "draft" and assessment["ref_no"] == "RA-2025-0001"
    assert assessment["reason"] == "new_building"
    assert assessment["lic_name"] == ALAN["name"]  # the importer is the LIC
    assert assessment["licom_name"] == LICOM["name"]
    saved = {row["code"]: row for row in assessment["ratings"]}
    expected = {row["code"]: row for row in sample_ratings_body()}
    for code, row in expected.items():
        for key, value in row.items():
            assert (saved[code].get(key) or None) == (value or None), (code, key)
    assert assessment["summary"]["highest_residual_level"] == "Medium"

    event = db.session.query(AuditEvent).filter_by(event="ra.workbook_imported").one()
    assert event.detail["filename"] == "Griya.xlsx" and event.detail["new_building"] is True
    assert event.detail["ref_no"] == "RA-2025-0001"


def test_import_into_an_existing_building_keeps_its_profile_unless_asked(ra):
    location = create_location(ra)
    url = f"/api/ra/locations/{location['id']}"
    ra.put(f"{url}/call-tree", json={"entries": [
        {"level": 1, "caller": "LICOM", "contact_name": "Budi", "division": "LIC",
         "mobile": "0812"},
    ]})  # fmt: skip
    first = upload(ra, GRIYA.read_bytes(), IMPORT, options={
        "location_id": location["id"], "assessment": plan(),
    })  # fmt: skip
    assert first.status_code == 201, first.json
    assert first.json["saved"] == {} and first.json["location"]["created"] is False
    assert len(ra.get(url).json["call_tree"]) == 1

    # The same period again: refused before anything is saved.
    clash = upload(ra, GRIYA.read_bytes(), IMPORT, options={
        "location_id": location["id"], "assessment": plan(),
    })  # fmt: skip
    assert clash.status_code == 422
    assert clash.json["details"]["assessment.period_year"] == (
        "This location already has an assessment for 2025."
    )

    # Only the profile, replaced with the workbook's.
    profile = upload(ra, GRIYA.read_bytes(), IMPORT, options={
        "location_id": location["id"], "replace_profile": True,
    })  # fmt: skip
    assert profile.status_code == 201 and profile.json["assessment"] is None
    assert len(ra.get(url).json["call_tree"]) == 39
    assert db.session.query(RaAssessment).count() == 1


def test_import_follows_the_reason_rules_like_sccas(ra):
    """An imported Annual review or Structural change follows the building's final RA while
    no other RA of it is open, as on New assessment (and SCCA)."""
    location = create_location(ra)
    final_ra(ra, location["id"])
    draft = create(ra, location_id=location["id"])  # 2025, open
    options = {"location_id": location["id"]}
    busy = upload(ra, GRIYA.read_bytes(), IMPORT, options={**options, "assessment": plan(
        period_year=2026, assessment_date="2026-03-10", reason="annual_review",
    )})  # fmt: skip
    assert busy.status_code == 422
    assert busy.json["details"] == {
        "location_id": f"{draft['ref_no']} is already open for {location['name']}."
    }
    db.session.delete(db.session.get(RaAssessment, draft["id"]))
    db.session.commit()
    made = upload(ra, GRIYA.read_bytes(), IMPORT, options={**options, "assessment": plan(
        period_year=2026, assessment_date="2026-03-10", reason="annual_review",
    )})  # fmt: skip
    assert made.status_code == 201, made.json


def test_an_imported_structural_change_picks_its_renewal_date(ra):
    """As on New assessment: a Structural change needs its renewal date, at most a year after
    the assessment date; every other reason renews one year after it."""
    location = create_location(ra)
    final_ra(ra, location["id"])
    options = {"location_id": location["id"]}

    def structural(**changes):
        return upload(ra, GRIYA.read_bytes(), IMPORT, options={**options, "assessment": plan(
            period_year=2026, assessment_date="2026-03-10", reason="structural_change", **changes,
        )})  # fmt: skip

    assert structural().json["details"] == {
        "due_date": "Required for a structural change. It can be sooner than one year."
    }
    assert structural(due_date="2027-04-01").json["details"] == {
        "due_date": "Cannot be later than one year after the assessment date."
    }
    made = structural(due_date="2026-09-30")
    assert made.status_code == 201, made.json
    stored = db.session.get(RaAssessment, made.json["assessment"]["id"])
    assert (stored.reason, stored.due_date.isoformat()) == ("structural_change", "2026-09-30")


def test_import_checks_before_saving(ra):
    data = GRIYA.read_bytes()
    nothing = upload(ra, data, IMPORT, options={"assessment": plan()})
    assert nothing.json["details"] == {
        "location": "Complete the building's details, or choose an existing one."
    }
    incomplete = upload(ra, data, IMPORT, options={"location": {"province": "Banten"}})
    assert incomplete.status_code == 422
    assert set(incomplete.json["details"]) >= {
        "location.city",
        "location.district",
        "location.zip_code",
    }
    stranger = upload(ra, data, IMPORT, options={
        "location": NEW_BUILDING, "assessment": plan(licom_user_id=9999),
    })  # fmt: skip
    assert stranger.json["details"] == {"assessment.licom_user_id": "Choose a BCM Tools user."}
    branch = create_branch(ra)
    wrong_kind = upload(ra, data, IMPORT, options={"location_id": branch["id"]})
    assert wrong_kind.json["details"]["location_id"].startswith(
        "This workbook is for a head office"
    )
    bad_json = upload(ra, data, IMPORT, options=None)
    assert bad_json.status_code == 422
    assert db.session.query(RaLocation).count() == 1  # only the branch made above


def test_a_missing_or_unreadable_input_stops_the_import_like_sccas(ra):
    """Required cells left empty, a rating that isn't N/A or 1 to 5, a contact without its
    phone and a count that isn't a number are errors with their sheet and cell: the preview
    says the workbook can't be imported, and the import refuses it. Unrated hazards are only
    warnings (rated later in the form)."""
    clean = upload(ra, GRIYA.read_bytes()).json
    assert (clean["errors"], clean["can_import"]) == (0, True)
    assert all(note["level"] == "warning" for note in clean["warnings"])

    book = openpyxl.load_workbook(GRIYA)
    front = book["LRP (front)"]
    front["F10"] = None  # building name
    front["M13"] = "Crispina Arumardi"  # LICOM without a phone
    front["F21"] = None  # floor warden 1's phone
    rating = book["LRP(rating)"]
    row = next(r for r in range(12, 90) if str(rating[f"C{r}"].value).strip() == "1")
    rating[f"G{row}"] = "tinggi"
    rating[f"O{row + 1}"] = None  # hazard 2 without its mitigation: not rated, a warning
    book["LCP-Profil Pengguna Gedung"]["E6"] = "banyak"
    buffer = io.BytesIO()
    book.save(buffer)
    data = buffer.getvalue()

    body = upload(ra, data).json
    errors = [
        (n["sheet"], n["cell"], n["message"]) for n in body["warnings"] if n["level"] == "error"
    ]
    assert ("LRP (front)", "F10", "Building name: required.") in errors
    assert ("LRP (front)", "M13", "LICOM phone: required.") in errors
    assert any(cell == "D21" and "has no phone: required." in text for _, cell, text in errors)
    assert (
        "LRP(rating)",
        f"G{row}",
        'Hazard 1: "tinggi" is not a rating. Use N/A or 1 to 5.',
    ) in errors
    assert any(sheet == "LCP-Profil Pengguna Gedung" and cell == "E6" for sheet, cell, _ in errors)
    assert (body["errors"], body["can_import"]) == (len(errors), False)

    refused = upload(ra, data, IMPORT, options={"location": NEW_BUILDING, "assessment": plan()})
    assert refused.status_code == 422
    message = refused.json["details"]["file"]
    assert message.startswith("Fix the workbook and upload it again: [LRP (front) F10] Building")
    assert db.session.query(RaLocation).count() == 0


def test_upload_excel_replaces_an_open_drafts_ratings_like_sccas(ra):
    """On a draft, Upload Excel takes the workbook's ratings, mitigation and action plans; a
    hazard with no row is emptied. The building, reason, dates and people stay, and the profile
    only with replace_profile. A workbook of the other kind, or with an error, is refused."""
    location = create_location(ra)
    draft = create(ra, location_id=location["id"])
    url = f"{ASSESSMENTS}/{draft['id']}"
    hand = ra.put(f"{url}/ratings", json={"ratings": [
        {"code": "H01", "historical": 1, "probability": 1, "mitigation": "Typed by hand"},
    ]})  # fmt: skip
    assert hand.status_code == 200, hand.json

    # Hazard 33's row taken out: it is emptied on the draft.
    book = openpyxl.load_workbook(GRIYA)
    rating = book["LRP(rating)"]
    last = next(r for r in range(12, 90) if str(rating[f"C{r}"].value).strip() == "33")
    rating[f"C{last}"] = None
    buffer = io.BytesIO()
    book.save(buffer)
    data = buffer.getvalue()

    preview = upload(ra, data, f"{url}/import/preview").json
    assert preview["draft"] == {"id": draft["id"], "ref_no": draft["ref_no"]}
    assert preview["can_import"] is True

    replaced = upload(ra, data, f"{url}/import")
    assert replaced.status_code == 200, replaced.json
    body = replaced.json
    rows = {row["code"]: row for row in body["ratings"]}
    sample = {row["code"]: row for row in SAMPLE["ratings"]}
    assert rows["H01"]["mitigation"] == sample["H01"]["mitigation"]
    assert rows["H33"]["probability"] is None and rows["H33"]["mitigation"] is None
    assert body["summary"]["rated"] == 32
    assert (body["licom_user"], body["period_year"]) == (draft["licom_user"], 2025)
    # The profile stays unless asked.
    building = f"/api/ra/locations/{location['id']}"
    assert ra.get(building).json["call_tree"] == []
    form = {"file": (io.BytesIO(data), "Griya.xlsx"), "replace_profile": "true"}
    with_profile = ra.post(f"{url}/import", data=form, content_type="multipart/form-data")
    assert with_profile.status_code == 200 and len(ra.get(building).json["call_tree"]) == 39
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.draft_replaced_from_workbook")
    ).all()[-1]
    assert event.detail["parts"]["call_tree"] == 39 and event.detail["ratings"] == 32

    # The Cabang workbook doesn't go into a head office RA.
    template = ra.get("/api/ra/imports/template?kind=branch").data
    wrong = upload(ra, template, f"{url}/import/preview")
    assert wrong.status_code == 422
    assert wrong.json["details"]["file"] == (
        "This is the Cabang workbook. This RA takes the HO one."
    )
    # A workbook with an error is refused, and nothing changes.
    book = openpyxl.load_workbook(io.BytesIO(data))
    book["LRP (front)"]["F10"] = None
    buffer = io.BytesIO()
    book.save(buffer)
    refused = upload(ra, buffer.getvalue(), f"{url}/import")
    assert refused.json["details"]["file"].startswith(
        "Fix the workbook and upload it again: [LRP (front) F10] Building name: required."
    )
    # Submitted: no longer a draft to replace.
    db.session.get(RaAssessment, draft["id"]).status = "in_signoff"
    db.session.commit()
    assert upload(ra, data, f"{url}/import").status_code in (403, 409, 422)


# --- round trips -----------------------------------------------------------------------------


def test_a_branch_workbook_exported_by_bcm_tools_reads_back(ra):
    branch = create_branch(ra)
    url = f"/api/ra/locations/{branch['id']}"
    contacts = [
        {"kind": "floor_warden", "name": f"Warden {n}", "phone": f"0812-{n}", "group_name": "OPS",
         "floor": str(n)} for n in range(1, 8)
    ] + [
        {"kind": "police", "name": "Polsek Bogor", "phone": "110", "address": "Jl. Pajajaran"}
    ]  # fmt: skip
    assert ra.put(f"{url}/contacts", json={"contacts": contacts}).status_code == 200
    assessment = create(ra, location_id=branch["id"])
    ratings = [{"code": "H01", **branch_inputs(3, 2, 2, 3, 1, 2), "mitigation": "Pompa air.",
                "action_plan": "Tanggul."}]  # fmt: skip
    ra.put(f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": ratings})
    data = export(assessment["id"])

    workbook = read_workbook(data)
    assert workbook.kind == "branch"
    assert (workbook.name, workbook.region) == (BRANCH["name"], "Region Jabar")
    assert workbook.ratings[1] | {"_row": 0} == {**branch_inputs(3, 2, 2, 3, 1, 2),
        "mitigation": "Pompa air.", "action_plan": "Tanggul.", "_row": 0}  # fmt: skip
    # Wardens 6 and 7 come back from the "Floor Warden 6 dst" list.
    assert [c["name"] for c in workbook.contacts if c["kind"] == "floor_warden"] == [
        f"Warden {n}" for n in range(1, 8)
    ]
    assert workbook.contacts[-1] == contacts[-1]

    imported = upload(ra, data, IMPORT, options={
        "location": {**NEW_BUILDING, "name": "KCP Bogor Baru"},
        "assessment": plan(),
    })  # fmt: skip
    assert imported.status_code == 201, imported.json
    assert imported.json["saved"] == {"contacts": 8}
    copy = ra.get(f"{ASSESSMENTS}/{imported.json['assessment']['id']}").json
    assert copy["ref_no"].startswith("RAB-2025-")
    h01 = next(row for row in copy["ratings"] if row["code"] == "H01")
    assert (h01["historical"], h01["residual_monetary"], h01["action_plan"]) == (3, 2, "Tanggul.")


def test_the_details_sheet_reads_back_reason_dates_and_building_id(ra):
    branch = create_branch(ra)
    assessment = create(ra, location_id=branch["id"])
    book = openpyxl.load_workbook(io.BytesIO(export(assessment["id"])))
    sheet = book["RA Branch Details"]
    sheet["C16"] = "Structural change"
    sheet["C17"] = "16/09/2026"
    sheet["C18"] = "not a date"
    out = io.BytesIO()
    book.save(out)
    workbook = read_workbook(out.getvalue())
    assert workbook.reason == "structural_change"
    assert str(workbook.assessment_date) == "2026-09-16"
    assert workbook.due_date is None
    assert workbook.building_code == branch["code"]
    assert any(
        (note.sheet, note.cell) == ("RA Branch Details", "C18") and "not a date" in note.message
        for note in workbook.warnings
    )


def test_preview_counts_a_hazard_without_its_mitigation_as_not_rated(ra):
    """As on the RA: a hazard needs its existing mitigation to count as rated."""
    book = openpyxl.load_workbook(GRIYA)
    rating = book["LRP(rating)"]
    row = next(r for r in range(12, 90) if str(rating[f"C{r}"].value).strip() == "1")
    # Rated 3 throughout: probability and impact of 2 or more need existing mitigation.
    for column in LAYOUTS["head_office"]["inputs"].values():
        rating[f"{column}{row}"] = 3
    rating[f"O{row}"] = None
    buffer = io.BytesIO()
    book.save(buffer)
    body = upload(ra, buffer.getvalue()).json
    assert (body["ratings"]["rated"], body["ratings"]["total"]) == (32, 33)
    first = next(item for item in body["ratings"]["items"] if item["no"] == 1)
    assert first["complete"] is False


def test_imported_values_are_sanitised():
    """Every cell is cleaned before use: control and invisible characters (zero-width,
    bidirectional overrides) go, odd spaces and line breaks are made plain. What was written
    stays, notes and text that starts like a formula included (exports keep it as text)."""
    book = openpyxl.load_workbook(GRIYA)
    book["LRP (front)"]["F10"] = "\ufeffGriya\u200b CIMB\u00a0Niaga 2\u202e"
    book["LRP (front)"]["M10"] = "Jl. Wahid Hasyim\r\nBlok B4\tNo.3"
    tree = book["LCP-Call Tree"]
    tree["C26"] = '=HYPERLINK("http://evil.example","Klik")'
    tree["C26"].data_type = "s"  # typed as text in Excel ('=...)
    tree["E26"] = "0813\u00a01226\u200b2739"
    buffer = io.BytesIO()
    book.save(buffer)

    workbook = read_workbook(buffer.getvalue())
    assert workbook.name == "Griya CIMB Niaga 2"
    assert workbook.address == "Jl. Wahid Hasyim\nBlok B4 No.3"
    first = workbook.call_tree[0]
    assert first["contact_name"] == '=HYPERLINK("http://evil.example","Klik")'
    assert first["mobile"] == "0813 12262739"


def test_an_exported_head_office_workbook_reads_back(ra):
    location = create_location(ra, name="Menara Sentraya")
    url = f"/api/ra/locations/{location['id']}"
    for part, key, rows in (
        ("occupants", "occupants", SAMPLE["occupants"]),
        ("recovery-team", "members", SAMPLE["recovery_team"]),
        ("call-tree", "entries", SAMPLE["call_tree"]),
    ):
        assert ra.put(f"{url}/{part}", json={key: rows}).status_code == 200, part
    assessment = create(ra, location_id=location["id"])
    ra.put(f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": sample_ratings_body()})
    workbook = read_workbook(export(assessment["id"]))
    stored = ra.get(url).json
    assert len(workbook.occupants) == len(stored["occupants"])
    assert [(m["team"], m["role"], m["name"]) for m in workbook.recovery_team] == [
        (m["team"], m["role"], m["name"]) for m in stored["recovery_team"]
    ]
    assert [(e["level"], e["caller"], e["contact_name"]) for e in workbook.call_tree] == [
        (e["level"], e["caller"], e["contact_name"]) for e in stored["call_tree"]
    ]
    assert workbook.lic.name == ALAN["name"] and workbook.licom.phone == PHONES["licom_phone"]
    # Only the "-" the sample has for missing numbers is reported.
    other = [
        w for w in workbook.warnings if w.sheet != "LRP (front)" and 'with "-"' not in w.message
    ]
    assert not other


def test_the_empty_cabang_template_reads_as_empty():
    """The master as BCM sends it: its prompts ("[Isikan Nama]", "[Nama BOSM]") are not data."""
    from app.services.ra.reports.excel import TEMPLATE_FILES, TEMPLATES

    workbook = read_workbook((TEMPLATES / TEMPLATE_FILES["branch"]).read_bytes())
    assert workbook.kind == "branch"
    assert (workbook.name, workbook.address, workbook.region, workbook.lic) == (None,) * 4
    assert workbook.contacts == []
    # As SCCA's empty template: its required cells are errors until they are filled in.
    assert [(note.level, note.cell, note.message) for note in workbook.warnings] == [
        ("error", "F10", "Building name: required."),
        ("error", "M10", "Address: required."),
        ("error", "F11", "Region: required."),
        ("error", "F12", "LIC name: required."),
        ("error", "M12", "LICOM name: required."),
        ("error", "M12", "LICOM phone: required."),
    ]
    assert [signer.name for signer in workbook.signers] == [None, None, None]
    assert len(workbook.ratings) == 33


def test_the_postal_code_comes_from_the_end_of_the_address(ra):
    from app.services.ra.imports import postal_code

    assert postal_code("Jl. Wahid Hasyim Blok B4 No.3 Bintaro Jaya Sektor 7 Tangerang 15224") == (
        "15224"
    )
    assert postal_code("Jl. Asia Afrika 12, Bandung 40111.") == "40111"
    assert postal_code("Jl. Sudirman Kav. 58") is None and postal_code(None) is None
    assert upload(ra, GRIYA.read_bytes()).json["location"]["zip_code"] == "15224"


def test_a_branch_import_takes_its_region_from_the_directory(ra):
    """The Cabang workbook's "Nama Region Cabang" is free text: it is kept as the region
    description, and the region (with its area) is the directory's."""
    from app.services.ra import regions
    from tests.ra.test_ra_regions import JABAR, JABAR_I

    branch = create_branch(ra, region="Region Jabar")
    assessment = create(ra, location_id=branch["id"])
    data = export(assessment["id"])
    new_branch = {**NEW_BUILDING, "name": "KCP Bogor Baru"}

    # Without a directory the workbook's region is the region too.
    first = upload(ra, data, IMPORT, options={"location": new_branch})
    assert first.status_code == 201, first.json
    made = ra.get(f"/api/ra/locations/{first.json['location']['id']}").json
    assert (made["region"], made["region_description"]) == ("Region Jabar", "Region Jabar")

    # With one, "Region Jabar" isn't a directory region: the review asks for it.
    regions.replace(regions.sample_rows())
    preview = upload(ra, data).json
    assert preview["location"]["region_match"] is None
    assert "region" in [item["field"] for item in preview["missing"]]
    refused = upload(ra, data, IMPORT, options={"location": {**new_branch, "name": "KCP B"}})
    assert refused.json["details"] == {"location.region": "Choose a region from the list."}
    picked = upload(ra, data, IMPORT, options={
        "location": {**new_branch, "name": "KCP B", "region": JABAR, "area": JABAR_I},
    })  # fmt: skip
    assert picked.status_code == 201, picked.json
    made = ra.get(f"/api/ra/locations/{picked.json['location']['id']}").json
    assert (made["region"], made["area"], made["region_description"]) == (
        JABAR, JABAR_I, "Region Jabar",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "filename"),
    [("head_office", "RA_Import-template_HO_"), ("branch", "RAB_Import-template_Cabang_")],
)
def test_the_template_to_download_is_the_official_workbook_with_nothing_filled_in(
    ra, kind, filename
):
    """Built like an export of an empty RA: the HO sample's building, people and ratings are
    gone, the sheets and hazards stay, and the import reads it back as empty."""
    response = ra.get(f"/api/ra/imports/template?kind={kind}")
    assert response.status_code == 200
    assert response.mimetype == MIME
    disposition = response.headers["Content-Disposition"]
    assert filename in disposition and ".xlsx" in disposition

    workbook = read_workbook(response.data)
    assert workbook.kind == kind
    assert (workbook.name, workbook.address, workbook.lic, workbook.licom) == (None,) * 4
    assert workbook.contacts == workbook.occupants == workbook.recovery_team == []
    assert workbook.call_tree == []
    assert all(signer.name is None for signer in workbook.signers)
    assert len(workbook.ratings) == 33
    assert all(
        value in (None, "")
        for rating in workbook.ratings.values()
        for name, value in rating.items()
        if name != "_row"
    )
    # Not a name or number of the Griya sample anywhere in the file.
    book = openpyxl.load_workbook(io.BytesIO(response.data))
    text = " ".join(
        str(cell.value)
        for sheet in book.worksheets
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    )
    for sample in ("Griya", "Legiran", "Crispina", "Satrio", "081312262739", "Bernard"):
        assert sample not in text, sample
    # The preview of the empty template says what is missing, as for any workbook.
    preview = ra.post(
        "/api/ra/imports/preview",
        data={"file": (io.BytesIO(response.data), "template.xlsx")},
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200


def test_the_template_needs_edit_rights_on_its_kind(ra):
    assert ra.get("/api/ra/imports/template?kind=shop").status_code == 422
    sign_in(ra, ALAN, roles=("bcm_management",))
    assert ra.get("/api/ra/imports/template?kind=head_office").status_code == 403


@pytest.mark.date_rule
def test_an_imported_assessment_is_dated_from_1_january_to_today(ra, monkeypatch):
    """As New assessment: this year up to today, yes; last year, no."""
    from datetime import date

    from app.services.ra import assessments as ra_assessments
    from app.services.ra import signoff as ra_signoff

    monkeypatch.setattr(ra_assessments, "local_today", lambda: date(2026, 11, 6))
    monkeypatch.setattr(ra_signoff, "local_today", lambda: date(2026, 11, 6))
    options = {"location": NEW_BUILDING}
    old = upload(ra, GRIYA.read_bytes(), IMPORT, options={**options, "assessment": plan(
        period_year=2025, assessment_date="2025-12-31",
    )})  # fmt: skip
    assert old.json["details"] == {
        "assessment.assessment_date": "Pick a date from 1 January 2026 to today."
    }
    made = upload(ra, GRIYA.read_bytes(), IMPORT, options={**options, "assessment": plan(
        period_year=2026, assessment_date="2026-01-05",
    )})  # fmt: skip
    assert made.status_code == 201, made.json
