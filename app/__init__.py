from flask import Flask, Response
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import load_config
from .errors import register_error_handlers
from .extensions import db, migrate, server_session
from .log import configure_logging


def create_app(overrides: dict | None = None) -> Flask:
    config = load_config()
    configure_logging(config["LOG_LEVEL"])

    app = Flask(__name__)
    app.config.update(config)
    if overrides:
        app.config.update(overrides)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    db.init_app(app)
    migrate.init_app(app, db)
    server_session.init_app(app)

    from . import models  # noqa: F401
    from .api import api_bp
    from .auth import auth_bp

    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(api_bp, url_prefix="/api")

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
