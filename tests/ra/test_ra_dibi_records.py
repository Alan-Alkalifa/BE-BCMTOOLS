"""RA configuration > Past disasters: the stored DIBI records by area (values exactly as
stored), counted under the search and filters, with each area's buildings and records, sorted,
paged and downloaded."""

from datetime import datetime
from io import BytesIO

import openpyxl
import pytest

from app.extensions import db
from app.models import Permission, RaLocation, RaPastDisaster, Role
from app.services.ra import admin_config, dibi, dibi_records
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula

RECORDS = "/api/admin/ra-config/dibi/records"
AREA = f"{RECORDS}/area"
JAKARTA = "Kota Adm. Jakarta Selatan, DKI Jakarta"


_CODES = {"head_office": "HO-", "branch": "BR-"}


def create_location(name="Griya CIMB Niaga 2", kind="head_office", **fields) -> dict:
    """A building as the sync from the building register leaves it: approved and active unless
    `fields` say otherwise."""
    values = {**ADDRESS, "is_active": True, "approval_status": "approved", **fields}
    row = RaLocation(kind=kind, name=name, **values)
    db.session.add(row)
    db.session.flush()
    row.code = row.code or f"{_CODES[kind]}{row.id:04d}"
    db.session.commit()
    return {"id": row.id, "name": name, "kind": kind, "code": row.code}


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def add(id_, when, category, kind, regency="Kota Adm. Jakarta Selatan", province="DKI Jakarta"):
    """A record as the import keeps it."""
    row = dibi.to_row(
        {
            "id": id_,
            "dt": when,
            "provinsi": province,
            "kabupaten": regency,
            "jenis_bencana": kind,
            "kategori_bencana": category,
        },
        datetime(2026, 11, 20),
    )
    db.session.add(row)
    db.session.commit()
    return row


@pytest.fixture
def records(ra):
    add("a1", "2026-03-01", "Banjir", "Banjir")
    add("a2", "2026-04-01", "Banjir", "Banjir")
    add("a3", "2025-01-01", "Banjir", "Banjir")
    add("a4", "2026-05-01", "Cuaca ekstrem", "Puting Beliung")
    add("b1", "2025-06-02", "Cuaca ekstrem", "Puting Beliung", "Bogor", "Jawa Barat")
    add("b2", "2025-06-03", "Cuaca ekstrem", "Angin Kencang", "Bogor", "Jawa Barat")
    # Stored with a trailing space, in a category mapped to no hazard.
    add("c1", "2024-01-03", "Kekeringan", "Kekeringan ", "Cianjur", "Jawa Barat")
    # Nothing stored but the date.
    add("d1", "2023-05-04", None, None, None, None)
    return ra


@pytest.fixture
def buildings(records):
    """ "Jakarta Selatan" is DIBI's "Kota Adm. Jakarta Selatan"; only buildings in service."""
    city = "Jakarta Selatan"
    made = {
        "griya": create_location(name="Griya", city=city),
        "branch": create_location(name="KC Fatmawati", kind="branch", city=city),
        "leaving": create_location(
            name="KC Tebet",
            kind="branch",
            city="Kota Jakarta Selatan",
            approval_status="pending",
            approval_action="deactivate",
        ),
        "inactive": create_location(name="Old", city=city, is_active=False),
        "pending": create_location(
            name="New", city=city, approval_status="pending", approval_action="register"
        ),
        "rejected": create_location(name="No", city=city, approval_status="rejected"),
        "deleted": create_location(name="Gone", city=city, deleted_at=datetime(2026, 1, 1)),
        "bogor": create_location(name="KC Bogor", kind="branch", city="Kabupaten Bogor"),
        "elsewhere": create_location(name="KC Medan", kind="branch", city="Medan"),
        "nowhere": create_location(name="No city", city=None),
    }
    return {key: row["id"] for key, row in made.items()}


def listing(client, **query):
    answer = client.get(RECORDS, query_string=query)
    assert answer.status_code == 200, answer.json
    return answer.json


def counted(client, **query):
    return [(row["area"], row["times"]) for row in listing(client, **query)["items"]]


def test_one_row_per_area_most_times_first(records, buildings):
    data = listing(records)
    assert [(r["area"], r["times"], r["affected_buildings"]) for r in data["items"]] == [
        (JAKARTA, 4, 3),
        ("Bogor, Jawa Barat", 2, 1),
        # Equal times: by Area, the empty one first.
        ("", 1, 0),
        ("Cianjur, Jawa Barat", 1, 0),
    ]
    assert (data["total_areas"], data["total_events"], data["pages"]) == (4, 8, 1)
    assert len({row["area_key"] for row in data["items"]}) == 4


def test_a_fraction_bnpb_counts_is_one_record(ra):
    """BNPB splits one disaster over regencies as 0.5 each: each regency's record is one time."""
    for number, (regency, share) in enumerate(
        (("Bogor", 0.5), ("Bogor", 0.25), ("Depok", 0.25), ("Depok", 3))
    ):
        row = dibi.to_row(
            {
                "id": str(number),
                "dt": "2026-01-01",
                "kabupaten": regency,
                "jumlah_kejadian": share,
            },
            datetime(2026, 11, 20),
        )
        db.session.add(row)
    db.session.commit()
    assert counted(ra) == [("Bogor", 2), ("Depok", 2)]


def test_the_counts_follow_the_search_and_each_filter(records, buildings):
    assert counted(records, hazard_type="Banjir") == [(JAKARTA, 3)]
    assert counted(records, hazard="Puting Beliung") == [("Bogor, Jawa Barat", 1), (JAKARTA, 1)]
    assert counted(records, hazard="Kekeringan ") == [("Cianjur, Jawa Barat", 1)]
    assert counted(records, hazard="Kekeringan") == []
    assert counted(records, year="2026") == [(JAKARTA, 3)]
    assert counted(records, year="2024-2025") == [
        ("Bogor, Jawa Barat", 2),
        ("Cianjur, Jawa Barat", 1),
        (JAKARTA, 1),
    ]
    assert counted(records, event_type="disaster") == [(JAKARTA, 4), ("Bogor, Jawa Barat", 2)]
    assert counted(records, event_type="incident") == []
    # The search: the Area (all its records), a name of hazard, a type of hazard.
    assert counted(records, q="jakarta") == [(JAKARTA, 4)]
    assert counted(records, q="Bogor, Jawa") == [("Bogor, Jawa Barat", 2)]
    assert counted(records, q="angin") == [("Bogor, Jawa Barat", 1)]
    assert counted(records, q="cuaca") == [("Bogor, Jawa Barat", 2), (JAKARTA, 1)]
    assert counted(records, q="%") == [] and counted(records, q="_") == []
    data = listing(records, q="cuaca", year="2025")
    assert (data["total_areas"], data["total_events"]) == (1, 2)
    # The buildings don't change with the filters.
    assert listing(records, hazard_type="Banjir")["items"][0]["affected_buildings"] == 3
    nothing = listing(records, q="nothing")
    assert (nothing["items"], nothing["total_areas"], nothing["total_events"]) == ([], 0, 0)


def test_the_type_of_event_follows_the_disaster_or_incident_setting(records):
    records.put("/api/admin/sites-config/hazard-types", json={"types": {"H06": "incident"}})
    assert counted(records, event_type="incident") == [("Bogor, Jawa Barat", 2), (JAKARTA, 1)]
    assert counted(records, event_type="disaster") == [(JAKARTA, 3)]


def test_areas_with_and_without_affected_buildings(records, buildings):
    assert counted(records, affected="with") == [(JAKARTA, 4), ("Bogor, Jawa Barat", 2)]
    assert counted(records, affected="without") == [("", 1), ("Cianjur, Jawa Barat", 1)]
    data = listing(records, affected="without")
    assert (data["total_areas"], data["total_events"]) == (2, 2)


def test_without_any_building_every_area_has_none(records):
    assert counted(records, affected="with") == []
    assert len(counted(records, affected="without")) == 4
    assert len(counted(records, sort="affected_buildings")) == 4


def test_sorting_and_paging(records, buildings):
    def areas(**query):
        return [row["area"] for row in listing(records, **query)["items"]]

    cianjur, bogor = "Cianjur, Jawa Barat", "Bogor, Jawa Barat"
    assert areas(sort="area") == ["", bogor, cianjur, JAKARTA]
    assert areas(sort="area", order="desc") == [JAKARTA, cianjur, bogor, ""]
    assert areas(sort="times", order="asc") == ["", cianjur, bogor, JAKARTA]
    assert areas(sort="affected_buildings") == [JAKARTA, bogor, "", cianjur]
    assert areas(sort="affected_buildings", order="asc") == ["", cianjur, bogor, JAKARTA]
    second = listing(records, page=2, page_size=3)
    assert [row["area"] for row in second["items"]] == [cianjur]
    assert (second["total_areas"], second["total_events"], second["pages"]) == (4, 8, 2)
    assert listing(records, page=9)["items"] == []


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({"event_type": "flood"}, "event_type"),
        ({"year": "last"}, "year"),
        ({"year": "2026-2020"}, "year"),
        ({"affected": "yes"}, "affected"),
        ({"sort": "year"}, "sort"),
        ({"order": "up"}, "order"),
        ({"page": "0"}, "page"),
        ({"page_size": "1000"}, "page_size"),
    ],
)
def test_a_value_that_cant_be_is_refused(records, query, field):
    refused = records.get(RECORDS, query_string=query)
    assert refused.status_code == 422 and list(refused.json["details"]) == [field]


def key_of(client, name):
    return next(r["area_key"] for r in listing(client)["items"] if r["area"] == name)


def test_one_areas_records_are_grouped_and_its_buildings_listed(records, buildings):
    data = records.get(AREA, query_string={"area_key": key_of(records, JAKARTA)}).json
    assert (data["area"], data["times"]) == (JAKARTA, 4)
    # Two months of 2026 are two rows: the newest year, then the newest month, first.
    assert data["records"] == [
        {
            "event_type": "disaster",
            "hazard_type": "Cuaca ekstrem",
            "hazard": "Puting Beliung",
            "year": 2026,
            "month": 5,
            "times": 1,
        },
        {
            "event_type": "disaster",
            "hazard_type": "Banjir",
            "hazard": "Banjir",
            "year": 2026,
            "month": 4,
            "times": 1,
        },
        {
            "event_type": "disaster",
            "hazard_type": "Banjir",
            "hazard": "Banjir",
            "year": 2026,
            "month": 3,
            "times": 1,
        },
        {
            "event_type": "disaster",
            "hazard_type": "Banjir",
            "hazard": "Banjir",
            "year": 2025,
            "month": 1,
            "times": 1,
        },
    ]
    # Head office buildings first, then branches, by name.
    assert [(row["id"], row["name"], row["kind"]) for row in data["buildings"]] == [
        (buildings["griya"], "Griya", "head_office"),
        (buildings["branch"], "KC Fatmawati", "branch"),
        (buildings["leaving"], "KC Tebet", "branch"),
    ]
    assert all(row["code"] for row in data["buildings"])
    # Each with its city as stored (what matched the area).
    assert [row["city"] for row in data["buildings"]] == [
        "Jakarta Selatan",
        "Jakarta Selatan",
        "Kota Jakarta Selatan",
    ]
    filtered = records.get(
        AREA, query_string={"area_key": key_of(records, JAKARTA), "year": "2025"}
    ).json
    assert (filtered["times"], len(filtered["records"])) == (1, 1)
    # The search and the other filters narrow the months too; the area's total is unchanged.
    banjir = records.get(
        AREA, query_string={"area_key": key_of(records, JAKARTA), "hazard": "Banjir"}
    ).json
    assert banjir["times"] == 3
    assert [(row["year"], row["month"]) for row in banjir["records"]] == [
        (2026, 4),
        (2026, 3),
        (2025, 1),
    ]


def test_an_area_keeps_values_as_stored(records):
    cianjur = records.get(AREA, query_string={"area_key": key_of(records, "Cianjur, Jawa Barat")})
    assert cianjur.json["records"] == [
        {
            "event_type": "",
            "hazard_type": "Kekeringan",
            "hazard": "Kekeringan ",
            "year": 2024,
            "month": 1,
            "times": 1,
        }
    ]
    empty = records.get(AREA, query_string={"area_key": key_of(records, "")}).json
    assert (empty["area"], empty["buildings"]) == ("", [])
    assert empty["records"] == [
        {
            "event_type": "",
            "hazard_type": "",
            "hazard": "",
            "year": 2023,
            "month": 5,
            "times": 1,
        }
    ]


@pytest.mark.parametrize("key", [None, "", "nonsense", "W10", "eyJhIjoxfQ", "WzEsMiwzXQ"])
def test_a_key_that_is_no_area_is_refused(records, key):
    answer = records.get(AREA, query_string={} if key is None else {"area_key": key})
    assert answer.status_code == 422 and list(answer.json["details"]) == ["area_key"]


def test_a_kepulauan_seribu_building_is_counted_in_its_dibi_area(ra):
    """The region list names it "Kabupaten Kepulauan Seribu"; DIBI writes "Kab. Adm. Kepulauan
    Seribu"."""
    add("s1", "2026-02-01", "Banjir", "Banjir", "Kab. Adm. Kepulauan Seribu", "DKI Jakarta")
    create_location(name="KC Pulau Pramuka", kind="branch", city="Kabupaten Kepulauan Seribu")
    item = listing(ra)["items"][0]
    assert (item["area"], item["times"], item["affected_buildings"]) == (
        "Kab. Adm. Kepulauan Seribu, DKI Jakarta",
        1,
        1,
    )


def test_one_matcher_for_the_suggestion_and_the_table(records, buildings):
    from app.models import RaLocation

    for location in db.session.scalars(db.select(RaLocation)):
        held = set(db.session.scalars(db.select(RaPastDisaster.regency_key)))
        assert dibi.match(location) == dibi.regency_of(location.city, held)


def test_the_filters_offer_the_stored_values(records):
    assert records.get(f"{RECORDS}/filters").json == {
        "event_types": ["disaster", "incident"],
        "hazard_types": ["Banjir", "Cuaca ekstrem", "Kekeringan"],
        "hazards": ["Angin Kencang", "Banjir", "Kekeringan ", "Puting Beliung"],
        "years": [2026, 2025, 2024, 2023],
    }


def sheets(response):
    book = openpyxl.load_workbook(BytesIO(response.data))
    return {sheet.title: list(sheet.iter_rows()) for sheet in book.worksheets}


def values(rows):
    return [[cell.value for cell in row] for row in rows]


def test_the_download_has_every_area_and_its_records(records, buildings):
    add("e1", "2022-01-01", "Banjir", "=1+1", "Bogor", "Jawa Barat")
    answer = records.get(f"{RECORDS}/export", query_string={"page": 2, "page_size": 1})
    assert answer.status_code == 200
    assert answer.mimetype == dibi_records.XLSX_MIMETYPE
    assert "attachment; filename=dibi-records-" in answer.headers["Content-Disposition"]
    book = sheets(answer)
    assert list(book) == ["Areas", "Records"]
    assert values(book["Areas"]) == [
        ["Area", "Times happened", "Affected buildings"],
        [JAKARTA, 4, 3],
        ["Bogor, Jawa Barat", 3, 1],
        [None, 1, None],
        ["Cianjur, Jawa Barat", 1, None],
    ]
    assert values(book["Records"]) == [
        ["Area", "Type of event", "Type of hazard", "Name of hazard", "Year", "Month", "Times"],
        [JAKARTA, "Disaster", "Cuaca ekstrem", "Puting Beliung", 2026, "May", 1],
        [JAKARTA, "Disaster", "Banjir", "Banjir", 2026, "April", 1],
        [JAKARTA, "Disaster", "Banjir", "Banjir", 2026, "March", 1],
        [JAKARTA, "Disaster", "Banjir", "Banjir", 2025, "January", 1],
        ["Bogor, Jawa Barat", "Disaster", "Cuaca ekstrem", "Angin Kencang", 2025, "June", 1],
        ["Bogor, Jawa Barat", "Disaster", "Cuaca ekstrem", "Puting Beliung", 2025, "June", 1],
        ["Bogor, Jawa Barat", "Disaster", "Banjir", "=1+1", 2022, "January", 1],
        [None, None, None, None, 2023, "May", 1],
        ["Cianjur, Jawa Barat", None, "Kekeringan", "Kekeringan ", 2024, "January", 1],
    ]
    # Text that starts like a formula stays text.
    assert book["Records"][7][3].data_type == "s"

    some = sheets(records.get(f"{RECORDS}/export", query_string={"q": "cuaca", "affected": "with"}))
    assert values(some["Areas"])[1:] == [["Bogor, Jawa Barat", 2, 1], [JAKARTA, 1, 3]]
    assert len(some["Records"]) == 4  # the heading, Bogor's two and Jakarta's May
    none = sheets(records.get(f"{RECORDS}/export", query_string={"q": "nothing"}))
    assert (len(none["Areas"]), len(none["Records"])) == (1, 1)


def test_a_download_too_large_says_so(records, monkeypatch):
    monkeypatch.setattr(dibi_records, "EXPORT_LIMIT", 6)
    refused = records.get(f"{RECORDS}/export")
    assert refused.status_code == 422
    assert refused.json["details"]["export"].startswith(
        "The Records sheet would have 8 rows, and one download holds at most 6."
    )
    assert records.get(f"{RECORDS}/export", query_string={"year": "2025"}).status_code == 200


def test_the_mapping_changes_show_at_once(records):
    settings = admin_config.settings()
    settings.dibi_hazards = {"banjir": "H01"}
    db.session.commit()
    assert counted(records, event_type="disaster") == [(JAKARTA, 3)]


def test_reading_needs_ra_config_view(records):
    held = db.session.scalars(
        db.select(Permission).where(
            Permission.code.in_(("sites.access", "sites.config.view", "admin.audit.view"))
        )
    )
    db.session.add(Role(code="other", name="other", description="other", permissions=list(held)))
    db.session.commit()
    area = f"{AREA}?area_key={key_of(records, JAKARTA)}"
    paths = (RECORDS, f"{RECORDS}/filters", f"{RECORDS}/export", area)
    sign_in(records, RINA, roles=("other",))
    for path in paths:
        assert records.get(path).status_code == 403
    # Management reads RA configuration without changing it.
    sign_in(records, RINA, roles=("bcm_management",))
    for path in paths:
        assert records.get(path).status_code == 200
