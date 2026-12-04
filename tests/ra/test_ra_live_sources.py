"""RA configuration > Past disasters and Emergency places: the live settings moved here from Sites
configuration. They are served at /api/admin/ra-config/* with ra.config.*; the old
/api/admin/sites-config/* paths stay as deprecated aliases that accept either permission set."""

import pytest

from app.extensions import db
from app.models import AuditEvent, Permission, Role
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula

NEW = "/api/admin/ra-config"
OLD = "/api/admin/sites-config"

# (method, path after the base, a change). Every route that moved.
ROUTES = [
    ("GET", "dibi", False), ("PUT", "dibi", True), ("POST", "dibi/import", True),
    ("POST", "dibi/read", True),
    ("GET", "outbreaks", False), ("PUT", "outbreaks", True), ("POST", "outbreaks/read", True),
    ("GET", "air-quality", False), ("PUT", "air-quality", True), ("POST", "air-quality/read", True),
    ("GET", "weather", False), ("PUT", "weather", True), ("POST", "weather/read", True),
    ("GET", "waqi", False), ("PUT", "waqi", True),
    ("GET", "gdelt", False), ("PUT", "gdelt", True), ("POST", "gdelt/read", True),
    ("GET", "mediacloud", False), ("PUT", "mediacloud", True),
    ("GET", "mediacloud/collections", False), ("POST", "mediacloud/read", True),
    ("GET", "firms", False), ("PUT", "firms", True), ("POST", "firms/read", True),
    ("GET", "gdacs", False), ("PUT", "gdacs", True), ("POST", "gdacs/read", True),
    ("GET", "nearby-emergency", False), ("PUT", "nearby-emergency", True),
]  # fmt: skip
READS = [route for route in ROUTES if not route[2]]


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def role(code: str, *permissions: str) -> None:
    held = list(db.session.scalars(db.select(Permission).where(Permission.code.in_(permissions))))
    assert len(held) == len(permissions)
    db.session.add(Role(code=code, name=code, description=code, permissions=held))
    db.session.commit()


def as_role(client, code: str, *permissions: str) -> None:
    role(code, *permissions)
    sign_in(client, RINA, roles=(code,))


def send(client, method: str, url: str, **kwargs):
    return client.open(url, method=method, json={} if method != "GET" else None, **kwargs)


def test_every_moved_route_is_served_at_both_paths(app):
    rules = {(rule.rule, method) for rule in app.url_map.iter_rules() for method in rule.methods}
    for method, suffix, _change in ROUTES:
        assert (f"{NEW}/{suffix}", method) in rules, (method, suffix)
        assert (f"{OLD}/{suffix}", method) in rules, (method, suffix)


@pytest.mark.parametrize(("method", "suffix"), [(m, s) for m, s, _ in READS])
def test_the_new_paths_are_read_with_ra_config_view(ra, method, suffix):
    as_role(ra, "ra_viewer", "ra.config.view")
    answer = send(ra, method, f"{NEW}/{suffix}")
    # Mediacloud's collection search asks for a term and a key; every other read answers.
    assert answer.status_code == (422 if suffix.endswith("collections") else 200), answer.json


@pytest.mark.parametrize(("method", "suffix", "change"), ROUTES)
def test_the_new_paths_refuse_the_sites_configuration_permissions(ra, method, suffix, change):
    as_role(ra, "sites_only", "sites.config.view", "sites.config.manage")
    assert send(ra, method, f"{NEW}/{suffix}").status_code == 403


@pytest.mark.parametrize(("method", "suffix"), [(m, s) for m, s, c in ROUTES if c])
def test_a_change_needs_ra_config_manage_on_both_paths(ra, method, suffix):
    as_role(ra, "ra_viewer", "ra.config.view")
    assert send(ra, method, f"{NEW}/{suffix}").status_code == 403
    assert send(ra, method, f"{OLD}/{suffix}").status_code == 403
    sign_in(ra, RINA, roles=("bcm_management",))  # holds sites.config.view and ra.config.view
    assert send(ra, method, f"{NEW}/{suffix}").status_code == 403
    assert send(ra, method, f"{OLD}/{suffix}").status_code == 403


@pytest.mark.parametrize(("method", "suffix"), [(m, s) for m, s, _ in READS])
def test_the_old_paths_answer_with_either_permission_set(ra, method, suffix):
    expected = 422 if suffix.endswith("collections") else 200
    as_role(ra, "sites_view", "sites.config.view")
    assert send(ra, method, f"{OLD}/{suffix}").status_code == expected
    as_role(ra, "ra_view", "ra.config.view")
    assert send(ra, method, f"{OLD}/{suffix}").status_code == expected
    as_role(ra, "nobody", "ra.access")
    assert send(ra, method, f"{OLD}/{suffix}").status_code == 403


def test_a_saved_change_works_at_both_paths_with_either_permission_and_is_audited(ra):
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(f"{NEW}/waqi", json={"radius_km": 2, "threshold": 90}).status_code == 403
    as_role(ra, "sites_manage", "sites.config.view", "sites.config.manage")
    assert ra.put(f"{NEW}/waqi", json={"radius_km": 2, "threshold": 90}).status_code == 403
    assert ra.put(f"{OLD}/waqi", json={"radius_km": 2, "threshold": 90}).json["radius_km"] == 2
    as_role(ra, "ra_manage", "ra.config.view", "ra.config.manage")
    assert ra.put(f"{OLD}/waqi", json={"radius_km": 3, "threshold": 90}).json["radius_km"] == 3
    assert ra.put(f"{NEW}/waqi", json={"radius_km": 4, "threshold": 90}).json["radius_km"] == 4
    assert ra.put(
        f"{NEW}/nearby-emergency", json={"enabled": True, "radius_km": 4, "per_kind": 2}
    ).status_code == 200  # fmt: skip
    events = db.session.scalars(
        db.select(AuditEvent.event).where(AuditEvent.event.like("ra.%_settings_updated"))
    ).all()
    assert events.count("ra.waqi_settings_updated") == 3
    assert events.count("ra.nearby_emergency_settings_updated") == 1


@pytest.mark.parametrize("base", [NEW, OLD])
def test_a_change_without_the_csrf_token_is_refused_at_both_paths(ra, base):
    forged = {"headers": {"X-CSRF-Token": "forged"}}
    answer = ra.put(f"{base}/waqi", json={"radius_km": 2, "threshold": 90}, **forged)
    assert (answer.status_code, answer.json["error"]) == (403, "csrf_failed")
    assert ra.get(f"{base}/waqi").json["radius_km"] == 5.0


def test_only_the_old_paths_say_they_are_deprecated(ra):
    old = ra.get(f"{OLD}/gdacs")
    assert old.headers["Deprecation"] == "true"
    assert old.headers["Link"] == f'<{NEW}/gdacs>; rel="successor-version"'
    new = ra.get(f"{NEW}/gdacs")
    assert "Deprecation" not in new.headers and "Link" not in new.headers
    # A refusal carries no hint of the new path.
    sign_in(ra, RINA, roles=("bcm_user",))
    assert "Deprecation" not in ra.get(f"{OLD}/gdacs").headers


def test_sites_configuration_keeps_only_earthquakes_and_the_hazard_types(app):
    paths = sorted(
        {rule.rule for rule in app.url_map.iter_rules() if rule.rule.startswith(OLD)}
        - {f"{OLD}/{suffix}" for _method, suffix, _change in ROUTES}
    )
    assert paths == [f"{OLD}/bmkg", f"{OLD}/hazard-types"]


def test_the_activity_of_these_settings_is_in_the_ra_configuration_group(ra):
    ra.put(f"{NEW}/nearby-emergency", json={"enabled": True, "radius_km": 3, "per_kind": 2})
    ra.put(f"{NEW}/waqi", json={"radius_km": 2, "threshold": 90})
    ra.put(f"{OLD}/bmkg", json={"enabled": True, "min_magnitude": 5.5})
    sign_in(ra, ALAN, roles=("administrator",))
    rows = ra.get("/api/admin/audit/events?kind=ra&group=configuration").json["items"]
    assert {row["event"] for row in rows} >= {
        "ra.nearby_emergency_settings_updated",
        "ra.waqi_settings_updated",
        "ra.bmkg_settings_updated",
    }


def test_the_permission_catalogue_names_where_the_settings_are():
    from app.services.admin.rbac import PERMISSIONS

    assert "past disasters" not in PERMISSIONS["sites.config.view"][1]
    assert "past disasters" not in PERMISSIONS["sites.config.manage"][1]
    assert "past disasters" in PERMISSIONS["ra.config.view"][1]
    assert "emergency places" in PERMISSIONS["ra.config.manage"][1]
