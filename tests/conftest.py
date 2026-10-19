import os

import pytest
from cachelib import SimpleCache

os.environ.update(
    {
        "APP_ENV": "local",
        "SECRET_KEY": "test-secret",
        "PUBLIC_BASE_URL": "http://localhost:3000",
        "DATABASE_URL": "sqlite://",
        "REDIS_URL": "redis://localhost:6379/0",
    }
)

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.services import users  # noqa: E402
from tests.scca_seed import seed_formula  # noqa: E402

ALAN = {"oid": "oid-1", "name": "Alan Alkalifa", "preferred_username": "alan@example.co.id"}
RINA = {"oid": "oid-2", "name": "Rina", "preferred_username": "rina@example.co.id"}


def sign_in(client, claims, roles=()):
    """Store the user and put them in the test client's session, as /auth/callback would."""
    users.upsert_from_sign_in({**claims, "roles": list(roles)}, {})
    with client.session_transaction() as session:
        session["user"] = {
            "id": claims["oid"],
            "name": claims["name"],
            "email": claims["preferred_username"],
            "roles": list(roles),
        }


@pytest.fixture
def app():
    app = create_app(
        {
            "TESTING": True,
            "SESSION_TYPE": "cachelib",
            "SESSION_CACHELIB": SimpleCache(),
        }
    )
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def signed_in(app, client):
    """A client signed in as Alan, with the SCCA V4.2 formula seeded."""
    seed_formula()
    sign_in(client, ALAN)
    return client
