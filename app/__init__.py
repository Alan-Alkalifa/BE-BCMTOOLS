import logging

import sentry_sdk
from flask import Flask, Response
from sentry_sdk.integrations.logging import LoggingIntegration
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import load_config
from .errors import register_error_handlers
from .extensions import db, migrate, server_session
from .log import configure_logging


def _init_sentry(config: dict) -> None:
    """Initialise Sentry if SENTRY_DSN is configured."""
    dsn = config.get("SENTRY_DSN", "")
    if not dsn:
        return
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=config.get("SENTRY_TRACES_SAMPLE_RATE", 1.0),
        profile_session_sample_rate=config.get("SENTRY_PROFILES_SAMPLE_RATE", 1.0),
        profile_lifecycle="trace",
        integrations=[
            # Forward WARNING+ Python log records to Sentry as breadcrumbs / events.
            LoggingIntegration(level=logging.WARNING, event_level=logging.ERROR),
        ],
        environment=config.get("APP_ENV", "local"),
        release=config.get("APP_VERSION"),
        # sentry-sdk 3 sends every local variable of every frame by default, unfiltered: a
        # failed sign-in would carry the plaintext password (`authenticate(password=...)`, the
        # unsealed LoginIn) to Sentry. Request bodies (IDs, profile data) stay here too.
        data_collection={"stack_frame_variables": False, "http_bodies": []},
    )


def create_app(overrides: dict | None = None) -> Flask:
    config = load_config()
    configure_logging(config["LOG_LEVEL"])
    _init_sentry(config)

    app = Flask(__name__)
    app.config.update(config)
    if overrides:
        app.config.update(overrides)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=app.config["TRUSTED_PROXY_HOPS"], x_proto=1)

    db.init_app(app)
    migrate.init_app(app, db)
    server_session.init_app(app)

    from . import models  # noqa: F401
    from .api import api_bp
    from .cli import register_commands

    app.register_blueprint(api_bp, url_prefix="/api")
    register_commands(app)

    if app.config["API_DOCS_ENABLED"]:
        from .docs import docs_bp

        app.register_blueprint(docs_bp, url_prefix="/api/docs")

    register_error_handlers(app)
    app.after_request(_security_headers)

    return app


def _security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Cache-Control", "no-store")
    return response
