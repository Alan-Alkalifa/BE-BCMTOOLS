"""A head office building's Region and Group with the Directorate that follows them, the user
picked as a recovery team or call tree name, and the migration that adds these columns."""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.extensions import db
from app.models import OrganizationUnit, RaCallTreeEntry, RaRecoveryTeamMember, User
from app.services.ra import regions
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import ADDRESS
from tests.ra.test_ra_api import (
    create_location,
    ra,  # noqa: F401 (the fixture)
)
from tests.ra.test_ra_branch import BRANCH
from tests.ra.test_ra_import import GRIYA, IMPORT, NEW_BUILDING, plan, upload
from tests.ra.test_ra_import import ra as ra_import  # noqa: F401 (the fixture)

LOCATIONS = "/api/ra/locations"
OPTIONS = "/api/ra/org-options"
JABAR = "Network - Jabar & Jateng Region"


def structure(*paths: tuple[str, str, str]) -> None:
    for directorate, sub_directorate, group in paths:
        db.session.add(
            OrganizationUnit(
                directorate=directorate, sub_directorate=sub_directorate, org_group=group
            )
        )
    db.session.commit()


def building(client, name: str, **fields) -> dict:
    body = {key: value for key, value in ADDRESS.items() if key != "directorate"}
    response = client.post(LOCATIONS, json={**body, "name": name, **fields})
    assert response.status_code == 201, response.json
    return response.json


def test_the_options_narrow_from_the_directorate_to_the_group(ra):  # noqa: F811
    structure(
        ("Operations", "Shared Services", "Cash"),
        ("Operations", "Shared Services", "Clearing"),
        ("Technology", "Shared Services", "Platform"),
        ("Technology", "Digital", "Apps"),
    )
    # A user's HR fields count too, as in the organization structure's other lists.
    make_user(RINA, directorate="Risk", sub_directorate="Credit Risk", org_group="Models")
    everything = ra.get(OPTIONS).json
    assert {"Shared Services", "Digital", "Credit Risk"} <= set(everything["sub_directorates"])
    assert {"Operations", "Technology", "Risk"} <= set(everything["directorates"])
    assert everything["groups"] == []
    # Picked in order: the Directorate narrows the Sub Directorates, then those its Groups.
    tech = ra.get(OPTIONS, query_string={"directorate": "Technology"}).json
    assert tech["sub_directorates"] == ["Digital", "Shared Services"]
    assert tech["groups"] == []
    picked = {"directorate": "Technology", "sub_directorate": "Shared Services"}
    assert ra.get(OPTIONS, query_string=picked).json["groups"] == ["Platform"]
    # Only a Sub Directorate (the import, an older screen): the Directorates it is in.
    one = ra.get(OPTIONS, query_string={"sub_directorate": "Digital"}).json
    assert (one["directorates"], one["groups"]) == (["Technology"], ["Apps"])
    shared = ra.get(OPTIONS, query_string={"sub_directorate": "Shared Services"}).json
    assert shared["directorates"] == ["Operations", "Technology"]
    assert shared["groups"] == ["Cash", "Clearing", "Platform"]
    hr = ra.get(OPTIONS, query_string={"sub_directorate": "Credit Risk"}).json
    assert (hr["directorates"], hr["groups"]) == (["Risk"], ["Models"])
    sign_in(ra, RINA, roles=("scca_user",))
    assert ra.get(OPTIONS).status_code == 403


def test_a_head_office_building_saves_its_region_and_group(ra):  # noqa: F811
    structure(("Technology", "Digital", "Apps"), ("Technology", "Data", "Platform"))
    saved = building(
        ra, "Tower A", sub_directorate="Digital", org_group="Apps",
        region_description="The digital floors",
    )  # fmt: skip
    # The Directorate follows the Sub Directorate; the branch's region and area stay empty.
    assert (
        saved["region_description"], saved["sub_directorate"], saved["org_group"],
        saved["directorate"], saved["region"], saved["area"],
    ) == ("The digital floors", "Digital", "Apps", "Technology", None, None)  # fmt: skip
    url = f"{LOCATIONS}/{saved['id']}"
    structure(("Operations", "Branch Support", "Cash"))
    moved = ra.put(url, json={"sub_directorate": "Branch Support", "org_group": "Cash"}).json
    assert (moved["sub_directorate"], moved["directorate"]) == ("Branch Support", "Operations")
    assert moved["region_description"] == "The digital floors"


def test_a_directorate_sent_is_kept_and_an_ambiguous_one_is_not_guessed(ra):  # noqa: F811
    structure(("Operations", "Shared Services", "Cash"), ("Technology", "Shared Services", "Web"))
    picked = building(ra, "Picked", sub_directorate="Shared Services", directorate="Technology")
    assert picked["directorate"] == "Technology"
    # In two Directorates: not guessed, so the save asks which.
    body = {key: value for key, value in ADDRESS.items() if key != "directorate"}
    unsure = ra.post(
        LOCATIONS, json={**body, "name": "Unsure", "sub_directorate": "Shared Services"}
    )
    assert unsure.json["details"] == {"directorate": "Choose the directorate."}
    # A value no longer in the structure is saved as it is.
    old = building(ra, "Old", sub_directorate="Closed Unit", org_group="Gone", directorate="OPS")
    assert (old["sub_directorate"], old["org_group"], old["directorate"]) == (
        "Closed Unit", "Gone", "OPS",
    )  # fmt: skip
    kept = ra.put(f"{LOCATIONS}/{old['id']}", json={"sub_directorate": "Closed Unit"}).json
    assert kept["directorate"] == "OPS"


def test_a_branch_still_takes_all_three_from_the_region_directory(ra):  # noqa: F811
    structure(("Technology", JABAR, "Wrong group"))
    regions.replace(regions.sample_rows())
    area = f"{JABAR} - Jabar Area I"
    sign_in(ra, ALAN, roles=("bcm_admin",))
    saved = ra.post(LOCATIONS, json={**BRANCH, "region": JABAR, "area": area})
    assert saved.status_code == 201, saved.json
    assert (saved.json["sub_directorate"], saved.json["org_group"], saved.json["directorate"]) == (
        JABAR, area, regions.DIRECTORATE,
    )  # fmt: skip


# --- the recovery team and call tree names -----------------------------------------------------


def member(name: str, **extra) -> dict:
    return {"team": "location_recovery_team", "role": "LIC", "name": name, "mobile": "0812",
            **extra}  # fmt: skip


def entry(name: str, **extra) -> dict:
    return {"level": 1, "caller": "LICOM", "contact_name": name, "mobile": "0813", **extra}


def test_a_picked_user_is_saved_with_the_name_text(ra):  # noqa: F811
    budi = make_user({"email": "budi@example.co.id", "name": "Budi"})
    url = f"{LOCATIONS}/{create_location(ra)['id']}"
    team = ra.put(
        f"{url}/recovery-team",
        json={"members": [member("Budi (shift 1)", user_id=budi.id), member("(Sesuai Shift)")]},
    )
    assert team.status_code == 200, team.json
    assert [(row["name"], row["user_id"]) for row in team.json["recovery_team"]] == [
        ("Budi (shift 1)", budi.id), ("(Sesuai Shift)", None),
    ]  # fmt: skip
    tree = ra.put(f"{url}/call-tree", json={"entries": [entry("Budi", user_id=budi.id)]})
    assert tree.status_code == 200, tree.json
    saved = ra.get(url).json
    assert saved["call_tree"][0]["user_id"] == budi.id
    assert saved["recovery_team"][0]["user_id"] == budi.id


def test_a_user_that_does_not_exist_is_refused_on_its_row(ra):  # noqa: F811
    url = f"{LOCATIONS}/{create_location(ra)['id']}"
    team = ra.put(f"{url}/recovery-team", json={"members": [member("A"), member("B", user_id=987)]})
    assert team.status_code == 422 and list(team.json["details"]) == ["members.1.user_id"]
    tree = ra.put(f"{url}/call-tree", json={"entries": [entry("A", user_id=987)]})
    assert tree.status_code == 422 and list(tree.json["details"]) == ["entries.0.user_id"]
    assert ra.get(url).json["recovery_team"] == []


def test_deleting_the_user_keeps_the_row_and_its_name(ra):  # noqa: F811
    budi = make_user({"email": "budi@example.co.id", "name": "Budi"}, roles=None)
    url = f"{LOCATIONS}/{create_location(ra)['id']}"
    ra.put(f"{url}/recovery-team", json={"members": [member("Budi", user_id=budi.id)]})
    ra.put(f"{url}/call-tree", json={"entries": [entry("Budi", user_id=budi.id)]})
    db.session.commit()
    # SQLite only follows ON DELETE rules when asked to; MySQL always does.
    db.session.execute(sa.text("PRAGMA foreign_keys=ON"))
    try:
        db.session.execute(sa.delete(User).where(User.id == budi.id))
        db.session.commit()
        db.session.expire_all()
        for model, name in ((RaRecoveryTeamMember, "name"), (RaCallTreeEntry, "contact_name")):
            row = db.session.scalars(db.select(model)).one()
            assert (getattr(row, name), row.user_id) == ("Budi", None)
    finally:
        db.session.rollback()
        db.session.execute(sa.text("PRAGMA foreign_keys=OFF"))


def test_the_import_leaves_the_user_empty(ra_import):  # noqa: F811
    response = upload(
        ra_import, GRIYA.read_bytes(), IMPORT, "Griya.xlsx",
        {"location": NEW_BUILDING, "assessment": plan()},
    )  # fmt: skip
    assert response.status_code == 201, response.json
    saved = ra_import.get(f"{LOCATIONS}/{response.json['location']['id']}").json
    assert saved["recovery_team"] and saved["call_tree"]
    assert {row["user_id"] for row in saved["recovery_team"] + saved["call_tree"]} == {None}


# --- the migration ---------------------------------------------------------------------------

MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "migrations" / "versions").glob(
        "*_ra_building_lookups.py"
    )
)
TABLES = (
    "ra_locations",
    "ra_location_contacts",
    "ra_location_recovery_team",
    "ra_location_call_tree",
    "ra_settings",
)
ADDED = {
    "ra_locations": {"province_code", "regency_code", "district_code"},
    "ra_location_contacts": {"osm_ref"},
    "ra_location_recovery_team": {"user_id"},
    "ra_location_call_tree": {"user_id"},
    "ra_settings": {"nearby_enabled", "nearby_radius_km", "nearby_per_kind"},
}
CACHES = {"ra_wilayah_cache", "ra_nearby_cache", "ra_nearby_usage"}


def test_the_building_lookups_migration_goes_up_down_and_up_again():
    spec = importlib.util.spec_from_file_location("ra_building_lookups_migration", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        for table in TABLES:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            connection.execute(sa.insert(sa.table(table, sa.column("id"))).values(id=1))

        def state() -> tuple[set[str], dict[str, set[str]]]:
            inspector = sa.inspect(connection)
            columns = {
                table: {column["name"] for column in inspector.get_columns(table)} - {"id"}
                for table in TABLES
            }
            return set(inspector.get_table_names()) & CACHES, columns

        with Operations.context(MigrationContext.configure(connection)):
            for step, up in ((migration.upgrade, True), (migration.downgrade, False)) * 2:
                step()
                step()  # safe to run again
                caches, columns = state()
                assert caches == (CACHES if up else set())
                assert columns == (ADDED if up else {table: set() for table in TABLES})
            migration.upgrade()
        # Rows from before get the settings' defaults.
        settings = connection.execute(
            sa.text("SELECT nearby_enabled, nearby_radius_km, nearby_per_kind FROM ra_settings")
        ).one()
        assert tuple(settings) == (1, 5, 3)
    engine.dispose()


# --- the longer contact references -------------------------------------------------------------

NEARBY_MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "migrations" / "versions").glob(
        "*_ra_nearby_geoapify.py"
    )
)


def test_the_geoapify_migration_goes_up_down_and_up_again():
    spec = importlib.util.spec_from_file_location("ra_nearby_geoapify_migration", NEARBY_MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE ra_location_contacts (id INTEGER PRIMARY KEY, osm_ref VARCHAR(32))"
            )
        )
        connection.execute(sa.text("CREATE TABLE ra_nearby_cache (position VARCHAR(48))"))
        connection.execute(
            sa.text("INSERT INTO ra_location_contacts (id, osm_ref) VALUES (1, 'node/1')")
        )

        def state() -> tuple[int, bool]:
            inspector = sa.inspect(connection)
            reference = next(
                column
                for column in inspector.get_columns("ra_location_contacts")
                if column["name"] == "osm_ref"
            )
            cache = {column["name"] for column in inspector.get_columns("ra_nearby_cache")}
            return reference["type"].length, "source" in cache

        long = "geoapify:" + "a" * 100
        with Operations.context(MigrationContext.configure(connection)):
            for step, expected in ((migration.upgrade, (255, True)),
                                   (migration.downgrade, (32, False))) * 2:  # fmt: skip
                step()
                step()  # safe to run again
                assert state() == expected
                if expected[1]:
                    connection.execute(
                        sa.text("INSERT INTO ra_location_contacts (id, osm_ref) VALUES (2, :ref)"),
                        {"ref": long},
                    )
                else:
                    # A reference too long to keep is removed, the others stay.
                    rows = connection.execute(
                        sa.text("SELECT id, osm_ref FROM ra_location_contacts ORDER BY id")
                    ).all()
                    assert [tuple(row) for row in rows] == [(1, "node/1"), (2, None)]
                    connection.execute(sa.text("DELETE FROM ra_location_contacts WHERE id = 2"))
    engine.dispose()
