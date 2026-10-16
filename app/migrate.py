"""Run Alembic migrations once, even when several app instances start together."""

from flask_migrate import upgrade
from sqlalchemy import text

from . import create_app
from .extensions import db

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
        finally:
            conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})


if __name__ == "__main__":
    main()
