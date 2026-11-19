import re

import yaml

from app import create_app
from app.docs import SPEC_PATH


def test_docs_page_and_assets(client):
    page = client.get("/api/docs/")
    assert page.status_code == 200
    assert b'id="swagger-ui"' in page.data
    assert client.get("/api/docs/static/swagger-ui-bundle.js").status_code == 200
    assert b"/api/docs/openapi.yaml" in client.get("/api/docs/swagger-initializer.js").data


def test_spec_is_valid_yaml(client):
    response = client.get("/api/docs/openapi.yaml")
    assert response.status_code == 200
    assert yaml.safe_load(response.data)["openapi"].startswith("3.")


def test_spec_documents_every_route(app):
    documented = {
        (path, method.upper())
        for path, operations in yaml.safe_load(SPEC_PATH.read_text())["paths"].items()
        for method in operations
    }
    routes = {
        # <int:id> and <int(signed=True):uid> both read as {id} / {uid}.
        (re.sub(r"<(?:\w+(?:\([^)]*\))?:)?(\w+)>", r"{\1}", rule.rule), method)
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith(("/api/", "/auth/")) and not rule.rule.startswith("/api/docs")
        for method in rule.methods - {"HEAD", "OPTIONS"}
    }
    assert routes - documented == set(), "Add these routes to app/docs/openapi.yaml"


def test_docs_disabled_in_prod(monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", "x" * 32)
    client = create_app().test_client()
    assert client.get("/api/docs/").status_code == 404
