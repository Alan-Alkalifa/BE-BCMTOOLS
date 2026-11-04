from flask import abort


def test_unknown_route_returns_json(client):
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.json == {"error": "not_found"}


def test_wrong_method_returns_json(client):
    response = client.post("/api/health")
    assert response.status_code == 405
    assert response.json == {"error": "method_not_allowed"}


def test_abort_401_uses_api_error_code(app):
    @app.get("/api/token-expired")
    def token_expired():
        abort(401)

    response = app.test_client().get("/api/token-expired")
    assert response.status_code == 401
    assert response.json == {"error": "unauthenticated"}


def test_unhandled_exception_returns_json_500(app):
    @app.get("/api/boom")
    def boom():
        raise RuntimeError("boom")

    response = app.test_client().get("/api/boom")
    assert response.status_code == 500
    assert response.json == {"error": "internal_server_error"}


def test_security_headers(client):
    response = client.get("/api/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
