"""The region directory (the DataRegion sheet, LDAP in production) and a branch's region and
area."""

import openpyxl
import pytest

from app.extensions import db
from app.models import RaLocation, RaNetworkUnit
from app.services.ra import regions
from tests.ra.ra_seed import ADDRESS, BRANCH_ADDRESS
from tests.ra.test_ra_api import ra  # noqa: F401  (fixture)

LOCATIONS = "/api/ra/locations"
JABAR = "Network - Jabar & Jateng Region"
JABAR_I = "Network - Jabar & Jateng Region - Jabar Area I"
JAKARTA_I = "Jakarta Region Area I"
BRANCH = {**BRANCH_ADDRESS, "kind": "branch", "name": "KC Bandung Asia Afrika"}


def data_region_workbook(path):
    """A DataRegion sheet as HR keeps it: a title row, merged (blank) Directorate and Sub
    Directorate cells, a dash for the region's own Group, and a second person in a unit."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "DataRegion"
    sheet.append(["Data region per 2026"])
    sheet.append(["Directorate", "Sub Directorate", "Group", "Organization Level", "Emp Name",
                  "Location", "Town or City"])  # fmt: skip
    sheet.append(["Network & Digital Banking", JABAR, "—", "D-1", "Region Head",
                  "KC - Bandung - Asia Afrika - BAA", "BANDUNG"])  # fmt: skip
    sheet.append([None, None, JABAR_I, "D-2", "Area Head", "KC - Bandung - Asia Afrika - BAA",
                  "BANDUNG"])  # fmt: skip
    sheet.append([None, None, None, None, "Another Person", "KC - Bandung - Dago - DGO",
                  "BANDUNG"])  # fmt: skip
    sheet.append([None, "Network - Jakarta Region", "—", "D-1", "Jakarta Head",
                  "KC - Tangerang - Alam Sutera Icon - CAS", "TANGERANG SELATAN"])  # fmt: skip
    sheet.append([None, None, JAKARTA_I, "D-2", "Jakarta Area Head",
                  "KC - Jakarta - Graha CIMB Niaga - NAA", "JAKARTA SELATAN"])  # fmt: skip
    book.save(path)
    return path


def test_the_data_region_sheet_is_imported(app, tmp_path):
    rows = regions.rows_from_workbook(data_region_workbook(tmp_path / "DataRegion.xlsx"))
    assert [(row["sub_directorate"], row["group_name"], row["head_name"]) for row in rows] == [
        (JABAR, None, "Region Head"),
        (JABAR, JABAR_I, "Area Head"),
        ("Network - Jakarta Region", None, "Jakarta Head"),
        ("Network - Jakarta Region", JAKARTA_I, "Jakarta Area Head"),
    ]
    assert {row["directorate"] for row in rows} == {"Network & Digital Banking"}
    regions.replace(rows)
    tree = regions.tree()
    assert [(item["region"], item["head"], item["city"]) for item in tree] == [
        (JABAR, "Region Head", "BANDUNG"),
        ("Network - Jakarta Region", "Jakarta Head", "TANGERANG SELATAN"),
    ]
    assert tree[0]["areas"] == [
        {"area": regions.GROUP_HEAD, "level": "D-1", "head": "Region Head",
         "office": "KC - Bandung - Asia Afrika - BAA", "city": "BANDUNG"},
        {"area": JABAR_I, "level": "D-2", "head": "Area Head",
         "office": "KC - Bandung - Asia Afrika - BAA", "city": "BANDUNG"},
    ]  # fmt: skip
    # Importing again replaces the directory.
    regions.replace(regions.sample_rows())
    assert db.session.scalar(db.select(db.func.count()).select_from(RaNetworkUnit)) == len(
        regions.SAMPLE
    )


def test_the_import_command(app, tmp_path):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["ra", "import-regions", str(data_region_workbook(tmp_path / "d.xlsx"))]
    )
    assert result.exit_code == 0, result.output
    assert "2 regions and 2 areas" in result.output
    assert runner.invoke(args=["ra", "import-regions", "--sample"]).exit_code == 0
    assert runner.invoke(args=["ra", "import-regions"]).exit_code != 0
    empty = tmp_path / "empty.xlsx"
    openpyxl.Workbook().save(empty)
    assert "Sub Directorate" in runner.invoke(args=["ra", "import-regions", str(empty)]).output


def test_a_branch_takes_its_region_and_area_from_the_directory(ra):  # noqa: F811
    assert ra.get("/api/ra/regions").json == {"items": []}
    # Nothing imported (no LDAP yet): the region is free text and nothing is asked.
    free = ra.post(LOCATIONS, json={**BRANCH, "region": "Region Jabar"})
    assert free.status_code == 201 and free.json["region"] == "Region Jabar"

    regions.replace(regions.sample_rows())
    items = ra.get("/api/ra/regions").json["items"]
    assert JABAR in [item["region"] for item in items]
    jabar = next(item for item in items if item["region"] == JABAR)
    assert "city" not in jabar
    assert "head" not in jabar
    assert "Group Head" in [area["area"] for area in jabar["areas"]]
    body = {**BRANCH, "name": "KC Bandung Dago"}
    assert ra.post(LOCATIONS, json=body).json["details"] == {
        "region": "Choose a region from the list."
    }
    assert ra.post(LOCATIONS, json={**body, "region": JABAR}).json["details"] == {
        "area": "Choose the area."
    }
    wrong = ra.post(LOCATIONS, json={**body, "region": JABAR, "area": JAKARTA_I})
    assert wrong.json["details"] == {"area": "Choose an area of this region."}
    made = ra.post(LOCATIONS, json={**body, "region": JABAR, "area": JABAR_I})
    assert made.status_code == 201
    assert (made.json["directorate"], made.json["region"], made.json["area"]) == (
        "Network & Digital Banking",
        JABAR,
        JABAR_I,
    )
    url = f"{LOCATIONS}/{made.json['id']}"
    # Moving it to another region needs an area of that region.
    moved = ra.put(url, json={"region": "Network - Jakarta Region", "area": JAKARTA_I})
    assert moved.json["area"] == JAKARTA_I
    # Other fields save without touching the region; head office buildings have none.
    assert ra.put(url, json={"name": "KC Jakarta Sudirman"}).status_code == 200
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara A"})
    assert building.status_code == 201 and building.json["region"] is None
    # The branch that kept its old free-text region still saves its other fields.
    old = db.session.get(RaLocation, free.json["id"])
    assert ra.put(f"{LOCATIONS}/{old.id}", json={"name": "KC Bandung AA"}).status_code == 200


@pytest.mark.parametrize("path", ["/api/ra/regions"])
def test_regions_need_sign_in(client, path):
    assert client.get(path).status_code == 401


def test_a_branch_keeps_its_own_region_description(ra):  # noqa: F811
    made = ra.post(LOCATIONS, json={**BRANCH, "region_description": "Region Jabar (Bandung Raya)"})
    assert made.status_code == 201
    assert made.json["region_description"] == "Region Jabar (Bandung Raya)"
    url = f"{LOCATIONS}/{made.json['id']}"
    changed = ra.put(url, json={"region_description": "Bandung Raya"})
    assert changed.json["region_description"] == "Bandung Raya"
    assert ra.put(url, json={"region_description": None}).json["region_description"] is None
    too_long = ra.put(url, json={"region_description": "x" * 256})
    assert too_long.status_code == 422
