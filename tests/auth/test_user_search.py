"""The user search behind the pickers: its six organization and place filters, the lists of
their values, the district from the HR file and the migration that added it."""

import importlib.util
import io
from pathlib import Path

import openpyxl
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.extensions import db
from app.models import Permission, Role, User
from app.services.auth import users
from tests.conftest import ALAN, RINA, make_user, sign_in

SEARCH = "/api/users"
OPTIONS = "/api/users/filter-options"
ACCESS = [
    "scca.access",
    "ra.access",
    "ra_branch.access",
    "bianca.access",
    "bianca.config.manage",
    "admin.users.manage",
]
FIELDS = ("directorate", "sub_directorate", "org_group", "province", "city", "district")

# name: directorate, sub-directorate, group, province, city, district, level, roles
PEOPLE = {
    "Andi": ("Operations", "IT", "IT Ops", "DKI Jakarta", "Jakarta Selatan", "Setiabudi", "D-2"),
    "Budi": ("Operations", "IT", "IT Dev", "DKI Jakarta", "Jakarta Pusat", "Menteng", "D-3"),
    "Citra": ("Operations", "Service", "Contact", "Jawa Barat", "Bandung", "Coblong", "D-3"),
    "Dedi": ("Finance", "Tax", "Tax Ops", "Jawa Barat", "Bogor", None, "D-2"),
    "Eka": ("Finance", "Treasury", "Dealing", "Banten", "Serang", "", "D-4"),
}


def person(name: str) -> dict:
    return {"email": f"{name.lower()}@example.co.id", "name": name}


@pytest.fixture
def staff(app, client):
    """Alan (BCM User, signed in, no organization) and five people; Andi, Budi and Dedi may use
    SCCA, Citra and Eka have no role. A sixth, inactive, is in a place of their own."""
    for name, (directorate, sub, group, province, city, district, level) in PEOPLE.items():
        make_user(
            person(name),
            roles=["bcm_user"] if name in ("Andi", "Budi", "Dedi") else [],
            directorate=directorate,
            sub_directorate=sub,
            org_group=group,
            province=province,
            city=city,
            district=district,
            org_level=level,
        )
    make_user(
        person("Zed"),
        directorate="Closed",
        sub_directorate="Gone",
        org_group="Left",
        province="Bali",
        city="Denpasar",
        district="Kuta",
        org_level="D-2",
        is_active=False,
    )
    sign_in(client, ALAN)
    return client


def found(client, **params) -> list[str]:
    response = client.get(SEARCH, query_string=params)
    assert response.status_code == 200
    names = [row["display_name"] for row in response.json["items"]]
    assert response.json["total"] == len(names)
    return names


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("directorate", "Operations", ["Andi", "Budi", "Citra"]),
        ("sub_directorate", "IT", ["Andi", "Budi"]),
        ("org_group", "IT Dev", ["Budi"]),
        ("province", "Jawa Barat", ["Citra", "Dedi"]),
        ("city", "Bogor", ["Dedi"]),
        ("district", "Menteng", ["Budi"]),
    ],
)
def test_each_filter_alone_keeps_the_users_with_that_value(staff, name, value, expected):
    assert found(staff, **{name: value}) == expected


def test_the_search_gives_each_users_office_numbers_for_the_bcp_people_fields(staff):
    make_user(person("Citra"), roles=[], business_phones=["021-2997-2400", "021-2997-2401"])
    rows = {row["display_name"]: row for row in staff.get(SEARCH).json["items"]}
    assert rows["Citra"]["business_phones"] == ["021-2997-2400", "021-2997-2401"]
    # No number in the directory: an empty list, never null, so the picker needs no check.
    assert rows["Andi"]["business_phones"] == []


def test_a_filter_matches_the_whole_value_only(staff):
    assert found(staff, directorate="Operation") == []
    assert found(staff, city="Jakarta") == []


def test_filters_combine_with_and(staff):
    assert found(staff, directorate="Operations", province="DKI Jakarta") == ["Andi", "Budi"]
    assert found(
        staff,
        directorate="Operations",
        sub_directorate="IT",
        org_group="IT Ops",
        province="DKI Jakarta",
        city="Jakarta Selatan",
        district="Setiabudi",
    ) == ["Andi"]
    assert found(staff, directorate="Finance", province="DKI Jakarta") == []


def test_filters_combine_with_the_term_permission_and_levels(staff):
    assert found(staff, directorate="Operations", q="ud") == ["Budi"]
    assert found(staff, directorate="Operations", permission="scca.access") == ["Andi", "Budi"]
    assert found(staff, directorate="Operations", levels="D-3") == ["Budi", "Citra"]
    assert found(
        staff, province="Jawa Barat", permission="scca.access", levels="D-2,D-3", q="ded"
    ) == ["Dedi"]


def test_the_no_level_value_also_keeps_the_users_with_no_level_recorded(staff):
    make_user(person("Fani"), roles=[], directorate="Operations", org_level=None)
    make_user(person("Gita"), roles=[], directorate="Operations", org_level="")
    assert found(staff, directorate="Operations", levels="D-2,none") == ["Andi", "Fani", "Gita"]
    assert found(staff, directorate="Operations", levels="D-2") == ["Andi"]


def test_empty_filters_are_ignored(staff):
    assert found(staff, directorate="", city="") == found(staff)


def test_each_item_has_its_organization_and_place(staff):
    row = staff.get(SEARCH, query_string={"q": "andi"}).json["items"][0]
    assert [row[field] for field in FIELDS] == list(PEOPLE["Andi"][:6])


def test_total_counts_every_match_beyond_the_limit(staff):
    for number in range(30):
        make_user(
            {"email": f"p{number}@example.co.id", "name": f"Person {number:02}"},
            roles=[],
            directorate="Retail",
        )
    response = staff.get(SEARCH, query_string={"directorate": "Retail"}).json
    assert (len(response["items"]), response["total"]) == (20, 30)
    response = staff.get(SEARCH, query_string={"directorate": "Retail", "q": "Person 0"}).json
    assert (len(response["items"]), response["total"]) == (10, 10)


def test_inactive_users_are_in_no_result_and_no_list(staff):
    assert "Zed" not in found(staff)
    assert found(staff, directorate="Closed") == []
    options = staff.get(OPTIONS).json
    gone = {"Closed", "Gone", "Left", "Bali", "Denpasar", "Kuta"}
    assert not gone & {value for values in options.values() for value in values}


def options_for(client, **params) -> dict:
    response = client.get(OPTIONS, query_string=params)
    assert response.status_code == 200
    return response.json


def test_the_lists_hold_distinct_sorted_values_without_empty_ones(staff):
    assert options_for(staff) == {
        "directorates": ["Finance", "Operations"],
        "sub_directorates": ["IT", "Service", "Tax", "Treasury"],
        "groups": ["Contact", "Dealing", "IT Dev", "IT Ops", "Tax Ops"],
        "provinces": ["Banten", "DKI Jakarta", "Jawa Barat"],
        "cities": ["Bandung", "Bogor", "Jakarta Pusat", "Jakarta Selatan", "Serang"],
        "districts": ["Coblong", "Menteng", "Setiabudi"],
    }


def test_a_directorate_narrows_the_later_lists_but_not_its_own(staff):
    options = options_for(staff, directorate="Finance")
    assert options["directorates"] == ["Finance", "Operations"]
    assert options["sub_directorates"] == ["Tax", "Treasury"]
    assert options["groups"] == ["Dealing", "Tax Ops"]
    assert options["provinces"] == ["Banten", "Jawa Barat"]


def test_a_province_narrows_the_cities(staff):
    options = options_for(staff, province="DKI Jakarta")
    assert options["cities"] == ["Jakarta Pusat", "Jakarta Selatan"]
    assert options["districts"] == ["Menteng", "Setiabudi"]
    assert options["provinces"] == ["Banten", "DKI Jakarta", "Jawa Barat"]


def test_a_later_pick_narrows_the_earlier_lists(staff):
    options = options_for(staff, org_group="Tax Ops")
    assert options["directorates"] == ["Finance"]
    assert options["sub_directorates"] == ["Tax"]
    assert options_for(staff, district="Coblong")["provinces"] == ["Jawa Barat"]


def test_each_list_follows_every_other_pick(staff):
    options = options_for(staff, directorate="Operations", province="Jawa Barat")
    assert options["directorates"] == ["Finance", "Operations"]  # those found in Jawa Barat
    assert options["provinces"] == ["DKI Jakarta", "Jawa Barat"]  # those of Operations
    assert options["sub_directorates"] == ["Service"]
    assert options["cities"] == ["Bandung"]


def test_the_lists_follow_the_permission_and_levels(staff):
    options = options_for(staff, permission="scca.access")
    assert options["sub_directorates"] == ["IT", "Tax"]
    options = options_for(staff, levels="D-4")
    assert (options["directorates"], options["districts"]) == (["Finance"], [])
    assert options_for(staff, permission="no.such.code") == options_for(staff)


def test_the_lists_take_one_query_each(app, staff):
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(db.engine, "before_cursor_execute", record)
    try:
        users.filter_options("scca.access", ["D-2"], {"directorate": "Finance"})
    finally:
        sa.event.remove(db.engine, "before_cursor_execute", record)
    assert len(statements) == len(FIELDS)


def role_with(code: str) -> str:
    """A role holding only `code`."""
    permission = db.session.scalars(db.select(Permission).filter_by(code=code)).one()
    role = Role(code=f"only_{code.replace('.', '_')}", name=f"Only {code}")
    role.permissions = [permission]
    db.session.add(role)
    db.session.commit()
    return role.code


@pytest.mark.parametrize("url", [SEARCH, OPTIONS])
@pytest.mark.parametrize("permission", ACCESS)
def test_any_one_access_permission_opens_the_search(app, client, permission, url):
    sign_in(client, RINA, roles=[role_with(permission)])
    assert client.get(url).status_code == 200


@pytest.mark.parametrize("url", [SEARCH, OPTIONS])
def test_without_an_access_permission_the_search_is_refused(app, client, url):
    assert client.get(url).status_code == 401
    sign_in(client, RINA, roles=[role_with("admin.roles.manage")])
    assert client.get(url).status_code == 403


# --- the district: the HR file, the admin form and the profile -------------------------------


def hr_file(headers: list[str], *rows: list) -> bytes:
    book = openpyxl.Workbook()
    book.active.append(["NIP", "Emp Name", "Email Address", *headers])
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def import_hr(client, data: bytes) -> dict:
    response = client.post(
        "/api/admin/users/import",
        data={"file": (io.BytesIO(data), "hr.xlsx")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    return response.json


def andi() -> User:
    db.session.expire_all()
    return users.get_by_username("andi@example.co.id")


@pytest.mark.parametrize("header", ["District", "Kecamatan", " KECAMATAN "])
def test_hr_import_reads_the_district(app, client, header):
    sign_in(client, RINA, roles=["administrator"])
    data = hr_file([header], [1, "Andi", "andi@example.co.id", "Setiabudi"])
    assert import_hr(client, data)["counts"]["create"] == 1
    assert andi().district == "Setiabudi"
    changed = hr_file([header], [1, "Andi", "andi@example.co.id", "Menteng"])
    assert import_hr(client, changed)["rows"][0]["changes"] == ["district"]
    assert andi().district == "Menteng"


def test_hr_import_takes_the_filled_one_of_district_and_kecamatan(app, client):
    sign_in(client, RINA, roles=["administrator"])
    data = hr_file(["District", "Kecamatan"], [1, "Andi", "andi@example.co.id", "Menteng", None])
    assert import_hr(client, data)["counts"]["create"] == 1
    assert andi().district == "Menteng"


@pytest.mark.parametrize(
    ("headers", "cells"), [(["Province"], ["DKI Jakarta"]), (["District"], [None])]
)
def test_hr_import_without_a_district_leaves_it_as_it_is(app, client, headers, cells):
    sign_in(client, RINA, roles=["administrator"])
    make_user(person("Andi"), roles=[], employee_id="1", district="Setiabudi")
    result = import_hr(client, hr_file(headers, [1, "Andi", "andi@example.co.id", *cells]))
    assert "district" not in result["rows"][0]["changes"]
    assert andi().district == "Setiabudi"


def test_an_admin_edits_the_district_and_the_user_sees_it_in_their_profile(app, client):
    user = make_user(person("Andi"), roles=[])
    sign_in(client, RINA, roles=["administrator"])
    response = client.put(f"/api/admin/users/{user.id}", json={"district": "Setiabudi"})
    assert response.status_code == 200 and response.json["district"] == "Setiabudi"
    assert client.get(f"/api/admin/users/{user.id}").json["district"] == "Setiabudi"
    sign_in(client, person("Andi"))
    assert client.get("/api/me/profile").json["district"] == "Setiabudi"


# --- the migration ---------------------------------------------------------------------------

MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "migrations" / "versions").glob("*_user_district.py")
)


def test_the_district_migration_goes_up_down_and_up_again():
    spec = importlib.util.spec_from_file_location("user_district_migration", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, city TEXT)"))
        connection.execute(sa.text("INSERT INTO users (id, city) VALUES (1, 'Bogor')"))

        def columns() -> list[str]:
            return [column["name"] for column in sa.inspect(connection).get_columns("users")]

        with Operations.context(MigrationContext.configure(connection)):
            for step, has in ((migration.upgrade, True), (migration.downgrade, False)) * 2:
                step()
                step()  # safe to run again
                assert ("district" in columns()) is has
        kept = connection.execute(sa.text("SELECT id, city FROM users")).all()
    assert [tuple(row) for row in kept] == [(1, "Bogor")]
    engine.dispose()
