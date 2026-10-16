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


@pytest.fixture
def app():
    return create_app(
        {
            "TESTING": True,
            "SESSION_TYPE": "cachelib",
            "SESSION_CACHELIB": SimpleCache(),
        }
    )


@pytest.fixture
def client(app):
    return app.test_client()
