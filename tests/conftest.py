import os
import time
from datetime import date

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
from app.auth import session_stamp  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Role, User  # noqa: E402
from app.services.admin import mail, rbac  # noqa: E402
from app.services.auth import ratelimit, sealing  # noqa: E402
from tests.scca.scca_seed import seed_applications, seed_formula  # noqa: E402

CSRF = "test-csrf-token"
PASSWORD = "Sample-password-2026"

ALAN = {"email": "alan@example.co.id", "name": "Alan Alkalifa"}
RINA = {"email": "rina@example.co.id", "name": "Rina"}


def make_user(
    person: dict, roles=("bcm_user",), password: str | None = None, unit: bool = True, **profile
) -> User:
    """The user for `person` (email, name), created if needed, holding exactly `roles`.

    With a `directorate`, the person's unit is in the organization structure, as HR or LDAP
    would have it (`unit=False` leaves the structure as it is)."""
    from app.services.auth import users

    user = users.get_by_username(person["email"])
    if user is None:
        user = User(
            username=person["email"].lower(),
            email=person["email"].lower(),
            display_name=person["name"],
            must_change_password=False,
        )
        db.session.add(user)
        db.session.flush()
    for field, value in profile.items():
        setattr(user, field, value)
    if unit and profile.get("directorate"):
        from app.services.bianca import organization

        organization.ensure_units(organization.path_of(user))
    if password:
        users.set_password(user, password)
    if roles is not None:
        ids = list(db.session.scalars(db.select(Role.id).where(Role.code.in_(roles))))
        rbac.set_user_roles(user, ids, None)
    db.session.commit()
    return user


def assert_search_filters_filled(email_like: str) -> None:
    """Every user whose email is like `email_like` (some at least) has a value for each user
    search filter: the demo seeds fill them all."""
    from app.services.auth.users import SEARCH_FILTERS

    found = db.session.scalars(db.select(User).where(User.email.like(email_like))).all()
    assert found, email_like
    for user in found:
        for field in SEARCH_FILTERS:
            assert getattr(user, field), (user.email, field)


def sign_in(client, person: dict, roles=("bcm_user",)) -> User:
    """Put `person` in the test client's session, as POST /api/auth/login would."""
    user = make_user(person, roles)
    with client.session_transaction() as session:
        session.clear()
        session["user"] = {"id": user.id}
        session["csrf"] = CSRF
        session["permissions"] = rbac.permission_codes(user)
        session["pv"] = user.permissions_version
        session["auth"] = session_stamp(user)
        session["login_at"] = int(time.time())
    client.environ_base["HTTP_X_CSRF_TOKEN"] = CSRF
    return user


@pytest.fixture
def app():
    app = create_app(
        {
            "TESTING": True,
            # No scheduled read of DIBI, WHO, OpenAQ or BMKG's weather warnings in tests.
            "DIBI_SCHEDULED": False,
            "WHO_DON_SCHEDULED": False,
            "OPENAQ_SCHEDULED": False,
            "OPENAQ_API_KEY": "",
            "WEATHER_SCHEDULED": False,
            "GDELT_SCHEDULED": False,
            # No news page is ever read in tests: a test passes its own reader and limit.
            "GDELT_TITLE_BATCH": 0,
            "FIRMS_SCHEDULED": False,
            "FIRMS_MAP_KEY": "",
            "GDACS_SCHEDULED": False,
            "MEDIACLOUD_SCHEDULED": False,
            "MEDIACLOUD_API_KEY": "",
            "SITES_SYNC_KEY": "",
            "SITES_URL": "",
            "SITES_PULL_KEY": "",
            "SITES_EVENTS_SCHEDULED": False,
            "SITES_EMERGENCY_PLACES_SCHEDULED": False,
            "EMERGENCY_PLACES_SCHEDULED": False,
            "GEOAPIFY_API_KEY": "",
            "SESSION_TYPE": "cachelib",
            "SESSION_CACHELIB": SimpleCache(),
        }
    )
    with app.app_context():
        db.create_all()
        rbac.sync()
        ratelimit.reset()
        sealing.reset()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def signed_in(app, client):
    """A client signed in as Alan (BCM User), with the SCCA V4.2 formula seeded."""
    seed_formula()
    seed_applications()
    sign_in(client, ALAN)
    return client


@pytest.fixture
def outbox(monkeypatch):
    """Every email handed to SMTP, instead of sending it."""
    sent = []

    def fake_transport(settings, message):
        sent.append(message)

    monkeypatch.setattr(mail, "transport", fake_transport)
    provider = mail.save_provider(
        None,
        {
            "name": "Test SMTP",
            "kind": "custom",
            "host": "smtp.example.com",
            "port": 587,
            "security": "starttls",
            "username": "bcm@example.com",
            "from_address": "bcm@example.com",
            "from_name": "BCM Tools",
        },
        None,
        "app-password",
    )
    mail.activate(provider, None)
    db.session.commit()
    return sent


# The sample RAs are dated 2024 to 2027, so "today" of the RA services is the end of 2025.
RA_TEST_TODAY = date(2025, 12, 31)


@pytest.fixture(autouse=True)
def _ra_today(monkeypatch, request):
    """The RA assessment date range (1 January of this year to today) is checked only by the
    tests marked `date_rule`, each with its own fixed today: the others make RAs with sample
    dates of several years, which no single today puts in range."""
    from app.services.ra import assessments as ra_assessments
    from app.services.ra import signoff as ra_signoff

    monkeypatch.setattr(ra_assessments, "local_today", lambda: RA_TEST_TODAY)
    if "date_rule" not in request.keywords:
        monkeypatch.setattr(ra_signoff, "assessment_date_problem", lambda value, today=None: None)
