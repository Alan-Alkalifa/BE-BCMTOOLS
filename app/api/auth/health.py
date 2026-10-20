from flask import current_app, jsonify
from sqlalchemy import text

from ...extensions import db
from .. import api_bp


@api_bp.get("/health")
def health():
    return jsonify(status="ok", version=current_app.config["APP_VERSION"])


@api_bp.get("/health/ready")
def ready():
    db.session.execute(text("SELECT 1"))
    return jsonify(status="ready")
