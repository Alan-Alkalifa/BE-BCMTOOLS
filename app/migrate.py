"""Run Alembic migrations once, even when several app instances start together."""

from flask import current_app
from flask_migrate import upgrade
from sqlalchemy import text

from . import create_app
from .extensions import db
from .services.admin import rbac
from .services.auth import users

LOCK_NAME = "bcm_migrations"
LOCK_TIMEOUT_SECONDS = 300


def main() -> None:
    app = create_app()
    with app.app_context(), db.engine.connect() as conn:
        acquired = conn.execute(
            text("SELECT GET_LOCK(:name, :timeout)"),
            {"name": LOCK_NAME, "timeout": LOCK_TIMEOUT_SECONDS},
        ).scalar()
        if acquired != 1:
            raise RuntimeError("Timed out waiting for the migration lock")
        try:
            upgrade()
            rbac.sync()
            bootstrap()
        finally:
            conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})


def bootstrap() -> None:
    """Make BOOTSTRAP_ADMIN_EMAIL an Administrator. A new account's temporary password is
    printed once; it must be changed at the first sign-in."""
    email = current_app.config["BOOTSTRAP_ADMIN_EMAIL"]
    if not email:
        return
    user, password = users.bootstrap_admin(email, current_app.config["BOOTSTRAP_ADMIN_NAME"])
    if password:
        print(f"Administrator {user.username} created. Temporary password: {password}", flush=True)


if __name__ == "__main__":
    main()
