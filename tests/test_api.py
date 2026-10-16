from flask import jsonify

from app.auth import require_role

USER = {"id": "user-1", "name": "Test User", "email": "test@example.com", "roles": []}


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json == {"status": "ok", "version": "dev"}


def test_ready_checks_database(client):
    assert client.get("/api/health/ready").status_code == 200


def test_me_requires_login(client):
    response = client.get("/api/me")
    assert response.status_code == 401


def test_me_returns_signed_in_user(client):
    with client.session_transaction() as session:
        session["user"] = USER
    response = client.get("/api/me")
    assert response.status_code == 200
    assert response.json == USER


def test_logout_clears_app_session_only(client):
    with client.session_transaction() as session:
        session["user"] = USER
        session["token_cache"] = "{}"
    response = client.get("/auth/logout")
    assert response.status_code == 302
    assert response.headers["Location"] == "/login?signed_out=1"
    with client.session_transaction() as session:
        assert "user" not in session
        assert "token_cache" not in session
    assert client.get("/api/me").status_code == 401


def test_require_role(app):
    @app.get("/api/admin-only")
    @require_role("BCM.Admin")
    def admin_only():
        return jsonify(ok=True)

    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = USER
    assert client.get("/api/admin-only").status_code == 403

    with client.session_transaction() as session:
        session["user"] = {**USER, "roles": ["BCM.Admin"]}
    assert client.get("/api/admin-only").status_code == 200
